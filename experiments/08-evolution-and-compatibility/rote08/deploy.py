"""Published variants, the operator's inventory, and the derived discovery index.

A *variant* (EVOLVE-2) is an immutable root descriptor for one unit: the exact
context it was produced for (key scheme, toolchain, key), the schema of each
facet and linked annotation, their object identities, required extensions,
declared coverage, producer and release. Its id digests all of that, so a new
release, schema or hash algorithm is always a new variant.

The *inventory* is the operator's authoritative state: objects, variants,
lifecycle state (active, superseded, retired, withdrawn:<reason class>),
package withdrawals and the release clock. It changes only through transitions,
and it enforces the support policy itself:
  * a variant using a schema or algorithm the policy does not support is refused;
  * retirement before a schema's or algorithm's declared window ends is refused
    (FRESH-2: a new schema alone cannot supersede the last compatible variant);
  * a withdrawn package is never re-published, whatever its schema (late replay;
    EVOLVE-3: compatibility retention never overrides a withdrawal).

The *discovery index* (context -> listed variants with state, and the set of
served objects) is derived. It is maintained incrementally and compared with a
clean rebuild from the inventory after every transition, as in experiment 04.
"""

from dataclasses import dataclass, field
from compression import zstd

from .model import DESCRIPTOR, digest, verify_identity

LISTED = ("active", "retired")   # superseded variants are not listed; withdrawn ones are
                                 # listed as status records without objects


@dataclass(frozen=True)
class Variant:
    package: str
    unit: str
    context: tuple            # ((scheme, toolchain, key), ...)
    schemas: tuple            # ((facet, spec name), ...)
    facets: tuple             # ((facet, object id), ...)
    annotations: tuple = ()   # ((spec name, object id), ...)
    extensions: tuple = ()    # ((extension id, (op, ...)), ...)
    coverage: tuple = ()      # (("omitted_kinds", (kind, ...)), ...)
    producer: str = "producer"
    release: int = 0
    descriptor: str = DESCRIPTOR

    @property
    def vid(self):
        return "v:" + digest([self.descriptor, self.package, self.unit, self.context,
                              self.schemas, self.facets, self.annotations, self.extensions,
                              self.coverage, self.producer, self.release])[:24]

    def facet(self, name):
        return dict(self.facets).get(name)

    def schema(self, name):
        return dict(self.schemas).get(name)

    def annotation(self, spec):
        return dict(self.annotations).get(spec)

    def object_ids(self):
        return [oid for _, oid in self.facets] + [oid for _, oid in self.annotations]


class Store:
    """Content-addressed bytes, kept zstd-compressed in memory (sizes are placeholder bytes)."""

    def __init__(self, level=3):
        self.level = level
        self.blobs = {}
        self.raw_bytes = {}

    def put(self, oid, data):
        if oid not in self.blobs:
            self.blobs[oid] = zstd.compress(data, self.level)
            self.raw_bytes[oid] = len(data)

    def get(self, oid):
        blob = self.blobs.get(oid)
        return None if blob is None else zstd.decompress(blob)

    def __contains__(self, oid):
        return oid in self.blobs

    def stored_bytes(self, oids):
        return sum(len(self.blobs[o]) for o in oids), sum(self.raw_bytes[o] for o in oids)


@dataclass
class Transition:
    id: str
    ops: list
    label: str = ""


@dataclass
class Delta:
    status: str                                   # applied | duplicate
    touched: set = field(default_factory=set)     # contexts whose listing may have changed
    changed: set = field(default_factory=set)     # vids whose state changed
    refused: list = field(default_factory=list)   # (op, subject, reason)


class Inventory:
    def __init__(self, policy, store=None):
        self.policy = policy      # see support.Policy
        self.store = store or Store()
        self.variants = {}
        self.state = {}
        self.withdrawn = {}       # package -> reason class
        self.release = 0
        self.applied = set()
        self.revision = 0

    # -------------------------------------------------------------- transitions

    def apply(self, tr):
        if tr.id in self.applied:
            return Delta("duplicate")
        delta = Delta("applied")
        for op in tr.ops:
            getattr(self, "_" + op[0].replace("-", "_"))(delta, *op[1:])
        self.applied.add(tr.id)
        self.revision += 1
        return delta

    def _set(self, delta, vid, state):
        if self.state.get(vid) != state:
            self.state[vid] = state
            delta.changed.add(vid)
            delta.touched.update(self.variants[vid].context)

    def _release(self, delta, n):
        if n < self.release:
            delta.refused.append(("release", n, "clock-regression"))
            return
        self.release = n

    def _publish(self, delta, variant, objects, supersede=None):
        reason = None
        if variant.package in self.withdrawn:
            reason = "withdrawn"
        elif variant.vid in self.variants:
            reason = None if self.state[variant.vid] == "active" else "not-reactivatable"
            if reason is None:
                return
        else:
            reason = self.policy.publish_problem(variant, self.release)
        if reason is None:
            for oid in variant.object_ids():
                data = objects.get(oid)
                if data is None:
                    if oid in self.store:
                        continue
                    reason = "missing-object"
                    break
                if verify_identity(oid, data) is not True:
                    reason = "identity-mismatch"
                    break
        if reason:
            delta.refused.append(("publish", variant.unit, reason))
            return
        for oid in variant.object_ids():
            if oid in objects:
                self.store.put(oid, objects[oid])
        self.variants[variant.vid] = variant
        self._set(delta, variant.vid, "active")
        if supersede is not None and self.state.get(supersede) == "active":
            self._set(delta, supersede, "superseded")

    def _retire(self, delta, what):
        """Retire every active variant using a schema (`spec:<name>`) or algorithm (`alg:<a>`)."""
        kind, _, name = what.partition(":")
        not_before = self.policy.retire_not_before(kind, name)
        if not_before is None or self.release < not_before:
            delta.refused.append(("retire", what, "support-window"))
            return
        for vid, v in self.variants.items():
            if self.state[vid] != "active":
                continue
            uses = (name in dict(v.schemas).values() or name in dict(v.annotations)) \
                if kind == "spec" else any(o.startswith(name + ":") for o in v.object_ids())
            if uses:
                self._set(delta, vid, "retired")

    def _withdraw_package(self, delta, package, reason):
        self.withdrawn[package] = reason
        for vid, v in self.variants.items():
            if v.package == package and not self.state[vid].startswith("withdrawn"):
                self._set(delta, vid, f"withdrawn:{reason}")

    def _withdraw_variant(self, delta, vid, reason):
        if vid in self.variants and not self.state[vid].startswith("withdrawn"):
            self._set(delta, vid, f"withdrawn:{reason}")

    # -------------------------------------------------------------- derived state

    def listing(self, vid):
        s = self.state[vid]
        return s in LISTED or s.startswith("withdrawn")

    def clean_index(self):
        index, served = {}, set()
        for vid, v in self.variants.items():
            if not self.listing(vid):
                continue
            for ctx in v.context:
                index.setdefault(ctx, set()).add((vid, self.state[vid]))
            if self.state[vid] == "active":
                served.update(v.object_ids())
        return {k: frozenset(s) for k, s in index.items()}, served


class Discovery:
    """Incrementally maintained index; `compare` checks it against a clean rebuild."""

    def __init__(self, inv):
        self.inv = inv
        self.index, served = inv.clean_index()
        self.refs = {}
        for vid, v in inv.variants.items():
            if inv.state[vid] == "active":
                for oid in v.object_ids():
                    self.refs[oid] = self.refs.get(oid, 0) + 1
        self.active = {vid for vid, s in inv.state.items() if s == "active"}
        self.revision = inv.revision

    def update(self, delta):
        inv = self.inv
        if delta.status != "applied":
            return 0
        for vid in delta.changed:
            v = inv.variants[vid]
            now_active = inv.state[vid] == "active"
            if now_active and vid not in self.active:
                self.active.add(vid)
                for oid in v.object_ids():
                    self.refs[oid] = self.refs.get(oid, 0) + 1
            elif not now_active and vid in self.active:
                self.active.discard(vid)
                for oid in v.object_ids():
                    self.refs[oid] -= 1
                    if not self.refs[oid]:
                        del self.refs[oid]
        for ctx in delta.touched:
            entries = set(self.index.get(ctx, ()))
            entries = {(vid, s) for vid, s in entries if vid not in delta.changed}
            for vid in delta.changed:
                if ctx in inv.variants[vid].context and inv.listing(vid):
                    entries.add((vid, inv.state[vid]))
            if entries:
                self.index[ctx] = frozenset(entries)
            else:
                self.index.pop(ctx, None)
        self.revision = inv.revision
        return len(delta.touched)

    def compare(self):
        """Mismatches between this index and a clean rebuild (0 means converged)."""
        index, served = self.inv.clean_index()
        keys = set(index) | set(self.index)
        mismatches = sum(1 for k in keys if index.get(k) != self.index.get(k))
        mismatches += len(served ^ set(self.refs))
        return mismatches

    # -------------------------------------------------------------- client view

    def lookup(self, ctx):
        return [(self.inv.variants[vid], state) for vid, state in sorted(self.index.get(ctx, ()))]

    def fetch(self, oid):
        """Bytes of a served object; withdrawn or retired-only objects are not served."""
        if oid not in self.refs:
            return None
        return self.inv.store.get(oid)
