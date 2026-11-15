"""Deterministic logical edits on a unit, with the keys each one touches.

An edit returns (new_unit, dirty, logical_bytes) where dirty maps facet -> set
of keys inserted, deleted or changed, and logical_bytes is the placeholder size
of every removed plus every added row: the least a content-addressed update
could transfer. Exports are not edited (their key domain is independent in
every candidate).
"""

import copy

from .objects import PlaceholderJson

SEP = "\x1f"
EDITED_FACETS = ("declarations", "types", "documentation", "occurrences")


def _maps(unit):
    return {f: (None if recs is None else dict((k, v) for k, v in recs))
            for f, recs in unit["facets"].items()}


def _unit(maps):
    return {"facets": {f: (None if m is None else sorted([k, v] for k, v in m.items()))
                       for f, m in maps.items()}}


def _owned(occ, key):
    if occ is None:
        return []
    return [k for k in occ if k.startswith(key + SEP)]


def _rename_key(key, suffix):
    path, _, kind = key.partition("|")
    return f"{path}{suffix}|{kind}"


def apply(unit, kind, rng, target=None):
    """Apply one edit kind. Returns None when the unit has no eligible key."""
    m = _maps(unit)
    old = copy.deepcopy(m)
    decls = sorted(m["declarations"])
    if not decls:
        return None
    if kind == "doc_edit":
        keys = sorted(m["documentation"])
        if not keys:
            return None
        k = target or rng.choice(keys)
        m["documentation"][k] = {"docs": (m["documentation"][k].get("docs") or "") + "\n\nEdited."}
    elif kind == "doc_add":
        keys = [k for k in decls if k not in m["documentation"]]
        if not keys:
            return None
        k = target or rng.choice(keys)
        m["documentation"][k] = {"docs": "Added documentation."}
    elif kind == "sig_edit":
        keys = sorted(m["types"])
        if not keys:
            return None
        k = target or rng.choice(keys)
        m["types"][k] = {"signature": {"edited": m["types"][k].get("signature")}}
    elif kind == "insert":
        base = target or rng.choice(decls)
        k = _rename_key(base, "_rote02_new")
        if k in m["declarations"]:
            return None
        m["declarations"][k] = m["declarations"][base]
        if base in m["types"]:
            m["types"][k] = m["types"][base]
        m["documentation"][k] = {"docs": "A newly inserted declaration."}
    elif kind == "delete":
        k = target or rng.choice(decls)
        for f in ("declarations", "types", "documentation"):
            m[f].pop(k, None)
        for o in _owned(m["occurrences"], k):
            del m["occurrences"][o]
    elif kind == "rename":
        k = target or rng.choice(decls)
        k2 = _rename_key(k, "_renamed")
        if k2 in m["declarations"]:
            return None
        for f in ("declarations", "types", "documentation"):
            if k in m[f]:
                m[f][k2] = m[f].pop(k)
        for o in _owned(m["occurrences"], k):
            m["occurrences"][k2 + o[len(k):]] = m["occurrences"].pop(o)
    else:
        raise ValueError(kind)
    return diff(old, m)


def diff(old, new):
    """(new unit, dirty keys per facet, logical bytes) between two facet maps."""
    dirty, logical = {}, 0
    for f in EDITED_FACETS:
        a, b = old.get(f), new.get(f)
        if a is None or b is None:
            continue
        keys = {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}
        if keys:
            dirty[f] = keys
        for k in keys:
            if k in a:
                logical += PlaceholderJson.row_size(k, a[k])
            if k in b:
                logical += PlaceholderJson.row_size(k, b[k])
    return _unit(new), dirty, logical


def insert_before(unit, facet_key):
    """Adversarial edit: insert a declaration sorting immediately before `facet_key`."""
    m = _maps(unit)
    old = copy.deepcopy(m)
    path, _, kind = facet_key.partition("|")
    k = f"{path[:-1]}{chr(ord(path[-1]) - 1)}~|{kind}"
    m["declarations"][k] = m["declarations"][facet_key]
    return diff(old, m)
