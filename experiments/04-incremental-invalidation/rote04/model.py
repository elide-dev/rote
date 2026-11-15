"""Units, change sets and the authoritative inventory (CHANGE-1..3, CHANGE-7).

A *unit* is one documented exact-context unit, as in experiment 00. Its key
names immutable canonical facts (CHANGE-2): the same key never gets different
facts. A unit's references name their targets by the target's exact-context
key (`<self_key>|<url>`); resolving those names against the inventory is what
the derived layers in `derive.py` maintain.

The *inventory* is the authoritative serving state that every strategy must
agree with. It is changed only by change sets that name their exact
predecessor revision (CHANGE-3). It re-checks withdrawal, purge, recipe and
identity conditions on every operation (BACKFILL-10, CHANGE-7), so a late or
duplicated completion can never restore withdrawn or purged content.
`apply` returns a Delta that describes what changed. The Delta is the only
notification an incremental strategy receives. A strategy that missed one
must notice the revision gap and reconcile from the inventory (CHANGE-8).
"""

import hashlib
import json
import re
from dataclasses import dataclass, field

RESOLVER_UNIT = "resolve-unit-v1"   # binds a reference to its target unit only
RESOLVER_DECL = "resolve-decl-v2"   # also binds it to a declaration of that unit
RESOLVERS = (RESOLVER_UNIT, RESOLVER_DECL)
REFS_RECIPE = "refs-v1"             # the producer recipe for the references facet
BASE_FACETS = frozenset({"declarations", "exports"})
REFS = "references"

KEY = re.compile(r"[0-9a-f]{64}")

# rustdoc JSON item kinds -> the kind prefix of rustdoc's HTML page names.
# 00's local links name pages with the JSON kind (`function.f.html`), while
# rustdoc's cross-crate links use the page kind (`fn.f.html`). A declaration
# resolver must accept both spellings.
PAGE_KIND = {"function": "fn", "type_alias": "type", "proc_derive": "derive",
             "proc_attribute": "attr", "trait_alias": "traitalias"}


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def decl_urls(path, kind):
    """Every documentation URL that names declaration `path` of `kind`."""
    parts = path.split("::")
    if kind == "module":
        return sorted({"/".join(parts) + "/index.html", "/".join(parts[:-1]) + f"/module.{parts[-1]}.html"})
    base = "/".join(parts[:-1])
    names = {f"{base}/{kind}.{parts[-1]}.html", f"{base}/{PAGE_KIND.get(kind, kind)}.{parts[-1]}.html"}
    return sorted(names)


def segment(export_key):
    """Final path segment of an export key `crate::a::Name|kind`."""
    return export_key.partition("|")[0].rsplit("::", 1)[-1]


class Unit:
    """One immutable documented unit. Never mutated after construction."""

    __slots__ = ("key", "self_key", "package", "pkg", "crate", "decls", "exports", "refs",
                 "cpu", "facts_digest", "url_index", "groups", "wanted", "occurrences",
                 "segments")

    def __init__(self, key, self_key, package, crate, decls, exports, refs, cpu=None,
                 facts_digest=None):
        self.key = key
        self.self_key = self_key
        self.package = package
        self.pkg = f"{package['name']}@{package['version']}#{package['checksum'][:16]}"
        self.crate = crate
        self.decls = decls          # "path|kind" -> (decl digest, (urls...))
        self.exports = exports      # "path|kind" -> target string
        self.refs = refs            # target string -> (occurrence count, coordinates digest); None = not producible
        self.cpu = cpu or {}
        self.facts_digest = facts_digest or digest([sorted(decls.items()), sorted(exports.items()),
                                                   None if refs is None else sorted(refs.items())])
        self.segments = frozenset(segment(ek) for ek in exports)
        self.url_index = {}
        for dk in sorted(decls):
            for url in decls[dk][1]:
                self.url_index.setdefault(url, dk)
        if refs is None:
            self.groups, self.wanted, self.occurrences = None, frozenset(), 0
        else:
            groups = []
            for target in sorted(refs):
                head, _, rest = target.partition("|")
                if KEY.fullmatch(head):
                    groups.append((target, head, rest))
                else:   # toolchain|, url|, crate:<name>|, unproduced:..., other|
                    groups.append((target, None, head.split(":", 1)[0]))
            self.groups = tuple(groups)
            self.wanted = frozenset(h for _, h, _ in groups if h is not None)
            self.occurrences = sum(c for c, _ in refs.values())


@dataclass
class ChangeSet:
    """Additions, replacements and removals against an exact predecessor (CHANGE-3).

    ops: ("admit", Unit, facets) | ("remove", key) | ("facet", key, "references")
         | ("withdraw", pkg) | ("purge", pkg) | ("capability", name, recipe)
         | ("view", view_id, keys-or-None)
    """
    id: str
    predecessor: int
    ops: list
    label: str = ""


@dataclass
class Delta:
    status: str                        # applied | duplicate | gap | stale
    predecessor: int = 0
    revision: int = 0
    entered: dict = field(default_factory=dict)      # key -> Unit, newly served
    left: dict = field(default_factory=dict)         # key -> Unit, no longer served
    facet_added: set = field(default_factory=set)    # served keys that gained references
    presence: set = field(default_factory=set)       # self_keys whose served state changed
    resolver_changed: bool = False
    refs_cap_changed: bool = False
    views_changed: set = field(default_factory=set)
    refused: list = field(default_factory=list)       # (op kind, subject, reason)


class Inventory:
    """Authoritative store state: admitted units, facets, lifecycle, capabilities, views."""

    def __init__(self):
        self.revision = 0
        self.units = {}           # key -> Unit (stored records; purge deletes them)
        self.facets = {}          # key -> frozenset of produced facets
        self.withdrawn = set()    # package ids
        self.purged = set()
        self.caps = {"references": None, "resolver": RESOLVER_UNIT}
        self.views = {}           # view id -> tuple of requested unit keys
        self.applied = set()

    def served(self):
        """Units currently admissible: stored and not withdrawn (FRESH-3, LIFE-6)."""
        return {k: u for k, u in self.units.items() if u.pkg not in self.withdrawn}

    def by_self(self, served=None):
        out = {}
        for u in (served or self.served()).values():
            if u.self_key in out:
                raise ValueError(f"two served units share self key {u.self_key}")
            out[u.self_key] = u
        return out

    def apply(self, cs):
        if cs.id in self.applied:
            return Delta("duplicate", cs.predecessor, self.revision)
        if cs.predecessor != self.revision:
            return Delta("gap" if cs.predecessor > self.revision else "stale",
                         cs.predecessor, self.revision)
        before = self.served()
        before_facets = dict(self.facets)
        before_caps = dict(self.caps)
        before_views = dict(self.views)
        refused = []
        for op in cs.ops:
            kind = op[0]
            if kind == "admit":
                _, u, facets = op
                facets = frozenset(facets)
                reason = None
                if u.pkg in self.purged:
                    reason = "purged"
                elif u.pkg in self.withdrawn:
                    reason = "withdrawn"
                elif REFS in facets and self.caps["references"] is None:
                    reason = "no-references-recipe"
                elif REFS in facets and u.groups is None:
                    reason = "references-not-producible"
                elif u.key in self.units and self.units[u.key].facts_digest != u.facts_digest:
                    reason = "identity-conflict"   # CHANGE-2: never rebind an identity
                if reason:
                    refused.append(("admit", u.key, reason))
                    continue
                self.units[u.key] = u
                self.facets[u.key] = self.facets.get(u.key, frozenset()) | facets
            elif kind == "remove":
                self.units.pop(op[1], None)
                self.facets.pop(op[1], None)
            elif kind == "facet":
                _, key, facet = op
                u = self.units.get(key)
                reason = None
                if u is None:
                    reason = "not-admitted"
                elif u.pkg in self.withdrawn:
                    reason = "withdrawn"
                elif self.caps["references"] is None:
                    reason = "no-references-recipe"
                elif u.groups is None:
                    reason = "references-not-producible"
                if reason:
                    refused.append(("facet", key, reason))
                    continue
                self.facets[key] = self.facets[key] | {facet}
            elif kind == "withdraw":
                self.withdrawn.add(op[1])
            elif kind == "purge":
                self.withdrawn.add(op[1])
                self.purged.add(op[1])
                for key in [k for k, u in self.units.items() if u.pkg == op[1]]:
                    del self.units[key]
                    del self.facets[key]
            elif kind == "capability":
                _, name, recipe = op
                if name == "resolver" and recipe not in RESOLVERS:
                    raise ValueError(f"unknown resolver {recipe}")
                self.caps[name] = recipe
            elif kind == "view":
                _, vid, keys = op
                if keys is None:
                    self.views.pop(vid, None)
                else:
                    self.views[vid] = tuple(keys)
            else:
                raise ValueError(f"unknown op {kind}")
        self.applied.add(cs.id)
        self.revision += 1
        after = self.served()
        entered = {k: u for k, u in after.items() if k not in before}
        left = {k: u for k, u in before.items() if k not in after}
        facet_added = {k for k in after if k in before and REFS in self.facets[k]
                       and REFS not in before_facets.get(k, frozenset())}
        presence = {u.self_key for u in entered.values()} | {u.self_key for u in left.values()}
        views_changed = {v for v in set(self.views) | set(before_views)
                         if self.views.get(v) != before_views.get(v)}
        return Delta("applied", cs.predecessor, self.revision, entered, left, facet_added,
                     presence, before_caps["resolver"] != self.caps["resolver"],
                     before_caps["references"] != self.caps["references"], views_changed, refused)
