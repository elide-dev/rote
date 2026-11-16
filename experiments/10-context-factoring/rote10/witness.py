"""Witness sizing and interface-class collapse over the factored releases.

Interface table: per release (slot@version) and group (Rust: target triple,
where signatures are target-dependent; elsewhere one group), every declared
item path with the set of its signature-level digests (kind, signature, attrs,
deprecation, in slot form; no docs, span or links) over the group's contexts.
More than one digest means the item itself is condition-dependent. Versions
are compared within a group they share.

Witness of a dependency edge: the target item's digest in the dependency
release the edge binds to. Path and type-name references need that one item
(plus the re-export chain the path went through, which the facts do not
record). Type-dependent references (Rust method calls, field accesses,
type-relative associated paths) also need the receiver type and every impl or
trait in scope that could have been selected, including negative entries;
the facts do not record those, so only a lower bound is reported.
"""

from collections import Counter, defaultdict

from . import core

LOWER_BOUND = {
    "path": 1, "html_root_url link": 1, "type name": 1,
    "member (owner/name/descriptor)": 1,
    "type/value name (declaration file)": 1,
    "associated path (type-relative)": 2,
    "method call (type-dependent)": 2,
    "field access (type-dependent)": 2,
}
TYPE_DEPENDENT = {"associated path (type-relative)", "method call (type-dependent)",
                  "field access (type-dependent)", "unknown (no source)"}
NO_FACTS = "fewer than 2 bound versions have facts in the data"
NOT_FOUND = "witness item not found in the dependency's facts"
NO_COMMON = "bound versions share no group (target) with the item"
EQUAL = "witness item digest equal across the versions bound"
DIFFERS = "witness item digest differs across the versions bound"


def version_key(v):
    out = []
    for p in v.replace("-", ".").replace("+", ".").split("."):
        out.append((0, int(p), "") if p.isdigit() else (1, 0, p))
    return tuple(out)


def caret(v):
    """Caret-compatibility class: leftmost non-zero of major.minor.patch."""
    parts = v.split("-")[0].split("+")[0].split(".")
    nums = [int(p) if p.isdigit() else None for p in parts[:3]]
    if not nums or nums[0] is None:
        return v
    for i, n in enumerate(nums):
        if n:
            return ".".join(str(x) for x in nums[:i + 1])
    return ".".join(str(x) for x in nums)


def interfaces(rows, release_id):
    """{slot: {version: {group: {path: frozenset(digest hex)}}}}."""
    out = defaultdict(dict)
    for r in rows:
        slot, version = release_id(r["release"])
        groups = out[slot].setdefault(version, {})
        for g, t in r["table"].items():
            table = groups.setdefault(g, {})
            for path, ds in t.items():
                table[path] = frozenset(table.get(path, frozenset()) | set(ds))
    return out


def is_version_varying(cls):
    return cls == core.SLOT_INVARIANT or "dependency" in (cls or "")


def compare(ifaces, slot, versions, item):
    """Outcome of comparing one witness item across the dependency versions.

    Versions without facts in the data (publish-time versions no consumer
    locked, which the producer inventory does not hold) are left out; fewer
    than two remaining versions cannot be compared.
    """
    tabs = [ifaces.get(slot, {}).get(v) for v in versions]
    tabs = [t for t in tabs if t is not None]
    if len(tabs) < 2:
        return NO_FACTS, 0
    common = set.intersection(*[{g for g, t in gs.items() if item in t} for gs in tabs])
    if not item or not all(any(item in t for t in gs.values()) for gs in tabs):
        return NOT_FOUND, 0
    if not common:
        return NO_COMMON, 0
    distinct = max(len({gs[g][item] for gs in tabs}) for g in common)
    return (EQUAL if distinct == 1 else DIFFERS), distinct


def sizing(rows, release_id, semver=True):
    ifaces = interfaces(rows, release_id)

    # All dependency edges by syntax (any class), for the share that is
    # type-dependent at all.
    all_edges = defaultdict(Counter)
    for r in rows:
        for e in r["edges"]:
            all_edges[e["syntax"]]["edges"] += e["n"]
            all_edges[e["syntax"]]["version-varying" if is_version_varying(e["class"])
                                   else (e["class"] or "?")] += e["n"]

    # 4. Witness sizing for version-varying dependency edges.
    by_syntax = defaultdict(Counter)
    items = defaultdict(set)
    for r in rows:
        for e in r["edges"]:
            if not is_version_varying(e["class"]):
                continue
            s = by_syntax[e["syntax"]]
            s["edges"] += e["n"]
            items[e["syntax"]].add((e["slot"], e["item"]))
            versions = [v for v in e["versions"] if not v.startswith("docs.rs:")]
            if not versions:
                s["no exact version (html_root_url)"] += e["n"]
                continue
            outcome, distinct = compare(ifaces, e["slot"], versions, e["item"])
            s[outcome] += e["n"]
            if distinct:
                s["distinct witness digests (edge-weighted sum)"] += distinct * e["n"]
    witness = {}
    for syntax, c in sorted(by_syntax.items()):
        witness[syntax] = {"edges": c.pop("edges"), "distinct target items": len(items[syntax]),
                           "witness lower bound (items per edge)": LOWER_BOUND.get(syntax),
                           "type-dependent": syntax in TYPE_DEPENDENT, **dict(c)}

    # 5. Interface classes per dependency, and per (release, dependency) pair.
    per_dep = {}
    for slot, versions in sorted(ifaces.items()):
        if len(versions) < 2:
            continue
        groups = {g for gs in versions.values() for g in gs}
        classes = 0
        for g in groups:
            whole = {core.digest(sorted((p, sorted(d)) for p, d in gs[g].items())).hex()
                     for gs in versions.values() if g in gs}
            classes = max(classes, len(whole))
        ranges = {caret(v) if semver else "all" for v in versions}
        per_dep[slot] = {"versions": len(versions), "interface classes": classes,
                         "compatible ranges": len(ranges)}
    pairs = Counter()
    pair_rows = []
    for r in rows:
        used = defaultdict(set)
        bound = defaultdict(set)
        for e in r["edges"]:
            if e["item"]:
                used[e["slot"]].add(e["item"])
            bound[e["slot"]].update(v for v in e["versions"] if not v.startswith("docs.rs:"))
        for slot, w in used.items():
            versions = ifaces.get(slot, {})
            ranges = {caret(v) if semver else "all" for v in bound[slot]}
            cand = sorted((v for v in versions
                           if (caret(v) if semver else "all") in ranges), key=version_key)
            if len(cand) < 2:
                continue
            groups = {g for v in cand for g in versions[v]}
            classes = 0
            for g in groups:
                have = [v for v in cand if g in versions[v]]
                if len(have) < 2:
                    continue
                cls = {tuple(sorted((i, tuple(sorted(versions[v][g].get(i, ())))) for i in w))
                       for v in have}
                classes = max(classes, len(cls))
            if not classes:
                continue
            pairs["pairs (release, dependency) with >= 2 compatible versions"] += 1
            pairs["compatible dependency versions (sum)"] += len(cand)
            pairs["witness classes (sum)"] += classes
            pairs["pairs collapsing to 1 class"] += classes == 1
            pair_rows.append({"release": r["release"], "dependency": slot,
                              "versions": len(cand), "classes": classes,
                              "witnessed items": len(w)})
    pair_rows.sort(key=lambda p: (-p["classes"], -p["versions"], p["release"]))
    return {"dependency edges": {k: dict(v) for k, v in sorted(all_edges.items())},
            "witness": witness,
            "interface classes": {
                "dependencies with >= 2 versions": len(per_dep),
                "versions (sum)": sum(d["versions"] for d in per_dep.values()),
                "whole-interface classes (sum)": sum(d["interface classes"]
                                                     for d in per_dep.values()),
                "per dependency": per_dep},
            "pairwise": {**dict(pairs), "largest": pair_rows[:15]}}
