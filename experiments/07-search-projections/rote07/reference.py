"""Independent reference answers for exact operations, from 00's raw facts.

It shares no code with projection or indexing: it enumerates the URL spellings
a declaration can be linked by (as experiment 04 found: page kinds across
crates, JSON kinds within a crate, `index.html` or `module.m.html` for a
module) and scans every admitted unit's raw references for exactly those
targets. Anchored links (`#method.x`) name a member, not the declaration, and
are excluded on both sides.
"""

from . import corpus
from .corpus import digest

PAGE_KIND = {"function": "fn", "type_alias": "type", "proc_derive": "derive",
             "proc_attribute": "attr", "trait_alias": "traitalias"}


def decl_urls(path, kind):
    parts = path.split("::")
    if kind == "module":
        return {"/".join(parts) + "/index.html", "/".join(parts[:-1]) + f"/module.{parts[-1]}.html"}
    base = "/".join(parts[:-1])
    return {f"{base}/{kind}.{parts[-1]}.html", f"{base}/{PAGE_KIND.get(kind, kind)}.{parts[-1]}.html"}


def raw_targets(rustc_key, path, kind):
    return {f"{rustc_key}|{u}" for u in decl_urls(path, kind)}


def exact_name(c, name, admitted):
    """Exact-name reference: entries of admitted units with that declared name."""
    return sorted(e for e in c.name_entries.get(name, ()) if e.split("|", 1)[0] in admitted)


def answers(rows, admitted, subjects, hit_entries, c):
    """Pass 2 over raw facts: refs-to-declaration answers and hit bindings.

    subjects: entry ids whose referencing occurrences are wanted.
    hit_entries: entry ids returned in any hit, to check their bindings.
    """
    wanted = {}
    for eid in subjects:
        rk, path, kind = c.entries[eid]
        for t in raw_targets(rk, path, kind):
            wanted.setdefault(t, set()).add(eid)
    refs = {eid: [] for eid in subjects}
    hits_by_unit = {}
    for eid in hit_entries:
        hits_by_unit.setdefault(eid.split("|", 1)[0], []).append(eid)
    bindings = {}
    for key in sorted(admitted):
        row = rows[key]
        facts = corpus.verified_facts(row)
        for eid in hits_by_unit.get(key, ()):
            fact = facts["declarations"].get(eid.split("|", 1)[1])
            bindings[eid] = None if fact is None else {
                "unit": key, "rustc_key": row.self_key, "package": row.package,
                "path": fact["path"], "kind": fact["kind"], "span": fact.get("span"),
                "decl_digest": digest(fact)}
        for r in facts.get("references") or ():
            for eid in wanted.get(r["target"], ()):
                refs[eid].append((key, r["file"], r["line"], r["col"], r["len"]))
    for eid in hit_entries:
        bindings.setdefault(eid, None)
    return {eid: sorted(v) for eid, v in refs.items()}, bindings
