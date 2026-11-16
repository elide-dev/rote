"""Shared plumbing: locations, canonical bytes, storage, the client audit, comparison.

Inputs are experiment 00's build outputs (and experiment 10's results, for
reference only), read-only. Everything this experiment writes goes to its own
`build/` (producer-side shards, interface tables, witnesses, pairwise tables,
client configurations) and `results/`.
"""

import hashlib
import json
import os
import sys
from collections import Counter
from compression import zstd
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENTS = HERE.parent
REPO = EXPERIMENTS.parent
EXP00 = EXPERIMENTS / "00-useful-coverage"
EXP10 = EXPERIMENTS / "10-context-factoring"
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config" / "evaluation-v1.toml"
PARTS = ("declarations", "exports", "unresolved_exports", "references")


def rel(path):
    """Repository-relative path for messages and reports (no home paths)."""
    try:
        return Path(path).resolve().relative_to(REPO)
    except ValueError:
        return Path(path)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(obj, n=16):
    data = obj if isinstance(obj, (bytes, bytearray)) else \
        (obj.encode() if isinstance(obj, str) else canonical(obj).encode())
    return hashlib.sha256(data).hexdigest()[:n]


def zload(path):
    with open(path, "rb") as h:
        return json.loads(zstd.decompress(h.read()))


def zsave(path, obj, level=6):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = zstd.compress(canonical(obj).encode(), level=level)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.rename(path)
    return len(data)


def require(paths_, target):
    missing = [p for p in paths_ if not Path(p).exists()]
    if missing:
        raise SystemExit("missing inputs " + ", ".join(str(rel(p)) for p in missing) +
                         f"; run `{target}`")


# ------------------------------------------------------------------ client audit

class Audit:
    """Records what the client-side binder touches while active.

    The plan's hard gate: no dependency unit is parsed, compiled or extracted
    on the client. The binder is pure table lookups by construction; this
    audit makes that observable. While active, every `open` outside the
    published producer outputs (shards, interface and binding tables, merge
    tables), the client's own configuration and the Python installation is a
    violation, and so is any process launch.
    """

    PROCESS_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
                      "os.spawn", "os.fork")

    def __init__(self, allowed):
        self.allowed = [str(Path(a).resolve()) for a in allowed]
        self.allowed += [str(Path(p).resolve()) for p in
                         {sys.prefix, sys.base_prefix, sys.exec_prefix, str(HERE / "rote11")}]
        self.active = False
        self.opens = 0
        self.violations = Counter()
        sys.addaudithook(self._hook)

    def _hook(self, event, args):
        if not self.active:
            return
        if event == "open":
            path = args[0]
            if isinstance(path, int):
                return
            try:
                p = os.path.realpath(os.fsdecode(path))
            except (TypeError, ValueError):
                return
            self.opens += 1
            if not any(p == a or p.startswith(a + os.sep) for a in self.allowed):
                self.violations[f"open {rel(p)}"] += 1
        elif event in self.PROCESS_EVENTS:
            self.violations[event] += 1

    def __enter__(self):
        self.active = True
        return self

    def __exit__(self, *exc):
        self.active = False


# ------------------------------------------------------------------ comparison

class PartResult:
    """One (unit, part) comparison of bound facts against the consumer's local facts."""

    __slots__ = ("local", "equal", "different", "unbound", "complete", "complete_violated",
                 "examples")

    def __init__(self):
        self.local = 0
        self.equal = 0
        self.different = 0
        self.unbound = Counter()
        self.complete = False
        self.complete_violated = False
        self.examples = []

    def to_json(self):
        return {"local": self.local, "equal": self.equal, "different": self.different,
                "unbound": dict(self.unbound), "complete": self.complete,
                "complete_violated": self.complete_violated, "examples": self.examples[:3]}


def compare_keyed(bound, unbound, local, complete, absent_cause):
    """Keyed parts (declarations, exports): identity -> canonical value strings.

    `bound` maps identity to the value the binder asserts, `unbound` maps an
    identity to the cause the binder gave for not binding it. A bound identity
    missing locally, or with another value, is bound-but-different. A local
    identity the binder did not bind counts as unbound with the binder's cause,
    or `absent_cause` when the binder had no fact with that identity. A part the
    binder claimed complete must have no unbound local identity.
    """
    r = PartResult()
    r.local = len(local)
    r.complete = complete
    for k, v in bound.items():
        lv = local.get(k)
        if lv is not None and lv == v:
            r.equal += 1
        else:
            r.different += 1
            if len(r.examples) < 3:
                r.examples.append({"identity": k, "bound": v[:300],
                                   "local": None if lv is None else lv[:300]})
    for k in local:
        if k in bound and bound[k] == local[k]:
            continue
        if k in bound:
            continue  # counted as different
        r.unbound[unbound.get(k, absent_cause)] += 1
    if complete and sum(r.unbound.values()):
        r.complete_violated = True
    return r


def compare_multiset(bound, unbound, local, complete, absent_cause):
    """Multiset parts (references by site, unresolved exports by record).

    `bound` and `local` map a group key (a reference site) to a Counter of
    values; `unbound` maps a group key to a cause.
    """
    r = PartResult()
    r.local = sum(sum(c.values()) for c in local.values())
    r.complete = complete
    for g, values in bound.items():
        lv = local.get(g) or Counter()
        for v, n in values.items():
            m = min(n, lv.get(v, 0))
            r.equal += m
            if n > m:
                r.different += n - m
                if len(r.examples) < 3:
                    r.examples.append({"identity": g, "bound": v[:300],
                                       "local": sorted(lv)[:3]})
    for g, values in local.items():
        bv = bound.get(g) or Counter()
        miss = sum(max(0, n - bv.get(v, 0)) for v, n in values.items())
        if miss:
            r.unbound[unbound.get(g, absent_cause)] += miss
    if complete and sum(r.unbound.values()):
        r.complete_violated = True
    return r


def site_of(ref):
    return f"{ref['file']}:{ref['line']}:{ref['col']}:{ref['len']}"


def ref_groups(refs, render=lambda t: t):
    out = {}
    for ref in refs or ():
        out.setdefault(site_of(ref), Counter())[render(ref["target"])] += 1
    return out
