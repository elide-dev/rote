"""Context factoring: invariance and cause attribution, independent of ecosystem.

A *release* is seen under several *contexts* (consumer configurations and
producer profiles). Each context yields, per fact part, a map from a
context-free *identity* to a *value*:

  raw   the fact's canonical bytes as stored (dependency releases named
        exactly, e.g. `memchr@2.7.1`), reduced to a digest;
  slot  the same bytes with every dependency release replaced by its import
        slot (`memchr@*`), i.e. the intrinsic form a shard would store.

For each identity over the release's contexts:

  invariant       present in every context with equal raw bytes;
  slot-invariant  present in every context with equal slot bytes, raw bytes
                  differ: only the bound dependency release differs, which a
                  symbolic edge plus witness expresses;
  varying         anything else (absent in some context, or slot bytes differ).

A varying fact is attributed to the context dimension that explains it: the
fact's per-context slot value must be a function of that dimension (contexts
with equal dimension value carry equal values), and the test must be
*informative*: some class of equal dimension value holds contexts that differ
in some other recorded input. Among informative explanations the coarsest one
(fewest classes) wins, ties broken by the ecosystem's priority order. Then
combinations of dimensions in the same category, then the union of every
condition and dependency dimension. If a dimension is consistent but never
informative the fact is `confounded` (the data cannot tell). If no recorded
input explains it, it is `unexplained`, including two contexts with identical
recorded inputs and different facts.
"""

import hashlib
import json
from collections import Counter, defaultdict

INVARIANT = "invariant"
SLOT_INVARIANT = "slot-invariant"
CONFOUNDED = "confounded"
UNEXPLAINED = "unexplained"


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(obj):
    data = obj if isinstance(obj, (bytes, bytearray)) else canonical(obj).encode()
    return hashlib.sha256(data).digest()[:12]


class Dim:
    """A recorded context input. `category` groups dimensions for the gate."""

    def __init__(self, name, category):
        self.name, self.category = name, category

    def __repr__(self):
        return f"Dim({self.name!r}, {self.category!r})"


def classify(values):
    """Classify one identity. `values[i]` is (raw, slot[, strict slot]) or None per context."""
    if all(v is not None for v in values):
        if len({v[0] for v in values}) == 1:
            return INVARIANT
        if len({v[1] for v in values}) == 1:
            return SLOT_INVARIANT
    return None


def _consistent(values, dvals):
    seen = {}
    for v, d in zip(values, dvals):
        if seen.setdefault(d, v) != v:
            return False
    return True


def _informative(dvals, full):
    """Some class of equal dimension value holds contexts with different full inputs."""
    classes = defaultdict(set)
    for d, f in zip(dvals, full):
        classes[d].add(f)
    return any(len(s) > 1 for s in classes.values())


def attribute(values, dims, contexts, groups=(), fallback=(), pairs=()):
    """Explain a varying fact.

    values    per-context slot value (None when absent)
    dims      ordered list of Dim (priority order)
    contexts  per-context dict dim name -> hashable value (must cover dims)
    groups    combinations tried after single dimensions and pairs: (label,
              category, [dim names])
    fallback  dimensions included only in `full` (inputs that could matter but
              are not a cause category, e.g. consumer vs producer side)
    pairs     (name, name) combinations tried after single dimensions

    Order: (1) a single dimension, coarsest first; (2) a pair; (3) a group;
    each must be consistent and informative. (4) Elimination: the categories
    whose combined dimensions are consistent; exactly one (or exactly one pair
    of categories) is attributed `by elimination`, several are `confounded`.

    Returns (category, label, ambiguous). `ambiguous` is true when another
    informative single dimension of a different category explains the fact
    equally coarsely.
    """
    full = [tuple(c[d.name] for d in dims) + tuple(c[n] for n in fallback)
            for c in contexts]
    if not _consistent(values, full):
        return UNEXPLAINED, "equal recorded inputs, different facts", False
    best, found = None, []
    for rank, d in enumerate(dims):
        dvals = [c[d.name] for c in contexts]
        if not _consistent(values, dvals) or not _informative(dvals, full):
            continue
        cand = (len(set(dvals)), rank, d)
        found.append(cand)
        if best is None or cand < best:
            best = cand
    if best is not None:
        ambiguous = any(c[0] == best[0] and c[2].category != best[2].category for c in found)
        return best[2].category, best[2].name, ambiguous
    cat_of = {d.name: d.category for d in dims}
    best = None
    for rank, (a, b) in enumerate(pairs):
        dvals = [(c[a], c[b]) for c in contexts]
        if _consistent(values, dvals) and _informative(dvals, full):
            cand = (len(set(dvals)), rank, a, b)
            if best is None or cand < best:
                best = cand
    if best is not None:
        cats = [cat_of[best[2]], cat_of[best[3]]]
        category = cats[0] if cats[0] == cats[1] else "+".join(cats)
        return category, f"{best[2]} x {best[3]}", False
    for label, category, names in groups:
        dvals = [tuple(c[n] for n in names) for c in contexts]
        if _consistent(values, dvals) and _informative(dvals, full):
            return category, label, False
    categories = list(dict.fromkeys(d.category for d in dims))
    names = {k: [d.name for d in dims if d.category == k] for k in categories}

    def ok(cats):
        dvals = [tuple(c[n] for k in cats for n in names[k]) for c in contexts]
        return _consistent(values, dvals)

    alone = [k for k in categories if ok([k])]
    if len(alone) == 1:
        return alone[0], "by elimination", False
    if len(alone) > 1:
        return CONFOUNDED, "consistent with " + " | ".join(alone), False
    two = [(a, b) for i, a in enumerate(categories) for b in categories[i + 1:] if ok([a, b])]
    if len(two) == 1:
        return "+".join(two[0]), "by elimination", False
    if len(two) > 1:
        return CONFOUNDED, "consistent with " + " | ".join("+".join(t) for t in two), False
    if ok(categories):
        return CONFOUNDED, "only all categories together", False
    if fallback:
        dvals = [tuple(c[n] for n in fallback) for c in contexts]
        if _consistent(values, dvals) and _informative(dvals, full):
            return "other", "+".join(fallback), False
    return UNEXPLAINED, "no recorded input explains it", False


class PartStats:
    """Counts for one fact part, accumulated over releases."""

    def __init__(self):
        self.identities = 0
        self.invariant = 0
        self.slot_invariant = 0
        self.causes = Counter()        # (category, label) -> n
        self.categories = Counter()    # category -> n (varying only)
        self.ambiguous = 0             # attributed, but another category fits equally
        self.presence_only = 0         # varying only in presence: equal wherever present
        self.masked = 0                # slot-invariant only after masking hashed impl targets

    def add(self, other):
        self.identities += other.identities
        self.invariant += other.invariant
        self.slot_invariant += other.slot_invariant
        self.causes.update(other.causes)
        self.categories.update(other.categories)
        self.ambiguous += other.ambiguous
        self.presence_only += other.presence_only
        self.masked += other.masked

    def to_json(self):
        return {"identities": self.identities, "invariant": self.invariant,
                "slot_invariant": self.slot_invariant,
                "varying": self.identities - self.invariant - self.slot_invariant,
                "ambiguous": self.ambiguous,
                "presence_only": self.presence_only,
                "masked": self.masked,
                "categories": dict(self.categories.most_common()),
                "causes": {f"{c} / {l}": n for (c, l), n in self.causes.most_common()}}

    @classmethod
    def from_json(cls, d):
        s = cls()
        s.identities, s.invariant, s.slot_invariant = d["identities"], d["invariant"], \
            d["slot_invariant"]
        s.categories = Counter(d["categories"])
        s.ambiguous = d.get("ambiguous", 0)
        s.presence_only = d.get("presence_only", 0)
        s.masked = d.get("masked", 0)
        for k, n in d["causes"].items():
            c, _, l = k.partition(" / ")
            s.causes[(c, l)] = n
        return s


def factor_release(per_context, dims, contexts, groups=(), fallback=(), on_fact=None,
                   pairs=()):
    """Classify every identity of one release.

    per_context  list (one per context) of {part: {identity: (raw, slot)}}
    on_fact      optional callback(part, identity, status, category, label, values)
                 for every identity (status is INVARIANT, SLOT_INVARIANT or None)
    Returns {part: PartStats}.
    """
    parts = sorted({p for facts in per_context for p in facts})
    out = {}
    for part in parts:
        stats = PartStats()
        maps = [facts.get(part) for facts in per_context]
        present = [m for m in maps if m is not None]
        if len(present) < 2:
            continue  # the part was not produced under >= 2 contexts
        idx = [i for i, m in enumerate(maps) if m is not None]
        ctxs = [contexts[i] for i in idx]
        ids = set()
        for m in present:
            ids.update(m)
        for ident in sorted(ids):
            values = [m.get(ident) for m in present]
            stats.identities += 1
            status = classify(values)
            category = label = None
            if status == INVARIANT:
                stats.invariant += 1
            elif status == SLOT_INVARIANT:
                stats.slot_invariant += 1
                if len(values[0]) > 2 and len({v[2] for v in values}) > 1:
                    stats.masked += 1
            else:
                slot_values = [None if v is None else v[1] for v in values]
                stats.presence_only += len({v for v in slot_values if v is not None}) == 1
                category, label, ambiguous = attribute(slot_values, dims, ctxs, groups,
                                                       fallback, pairs)
                stats.ambiguous += ambiguous
                stats.causes[(category, label)] += 1
                stats.categories[category] += 1
            if on_fact is not None:
                on_fact(part, ident, status, category, label, values, idx)
        out[part] = stats
    return out


def gate(stats, explained_categories, item_min, explained_min, varying_explained=None):
    """Plan gate for one fact part (or a merged set).

    item_min: share of identities invariant in slot form (invariant +
    slot-invariant). explained_min: share of the rest whose category is in
    `explained_categories`. `varying_explained` overrides the explained count
    (used when a category is explained only for a bounded-witness subset).
    """
    n = stats.identities
    inv = stats.invariant + stats.slot_invariant
    rest = n - inv
    explained = varying_explained if varying_explained is not None else \
        sum(v for k, v in stats.categories.items() if k in explained_categories)
    inv_share = inv / n if n else None
    exp_share = explained / rest if rest else 1.0
    if not n:
        return {"identities": 0, "invariant_share": None, "raw_invariant_share": None,
                "varying": 0, "explained": 0, "explained_share": None, "pass": None}
    return {"identities": n, "invariant_share": inv_share,
            "raw_invariant_share": stats.invariant / n if n else None,
            "varying": rest, "explained": explained, "explained_share": exp_share,
            "pass": bool(n) and inv_share >= item_min and exp_share >= explained_min}
