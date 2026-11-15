"""Seeded query sampling over real (or fixture) units and views."""

import random

from .client import Query, segment
from .oracle import resolve

ABSENT = "zz_rote08_absent|function"


def scope(units, labels):
    return tuple((lab, units[lab].contexts) for lab in labels)


def profile(units):
    """Per unit: declaration keys, deprecated ones, export segments. One pass over facts."""
    out = {}
    for lab in sorted(units):
        f = units[lab].facts()
        decls = sorted(f["declarations"])
        out[lab] = {"decls": decls,
                    "deprecated": [k for k in decls if f["declarations"][k]["deprecation"]],
                    "segments": sorted({segment(k) for k in f["exports"]}),
                    "refs": len(f["references"])}
    return out


def make(units, views, cfg, seed, by_self, prof=None):
    """Declaration, prefix, references and refs-to-decl queries.

    Declarations: a share of deprecated declarations (to exercise the moved
    field) and of absent keys (negative answers must stay correct).
    Scope operations range over one view (one 00 configuration's public units).
    """
    rng = random.Random(seed)
    prof = prof or profile(units)
    labels = [lab for lab in sorted(units) if prof[lab]["decls"]]
    deprecated = [lab for lab in labels if prof[lab]["deprecated"]]
    view_names = sorted(v for v, labs in views.items() if labs)
    out = []
    for i in range(cfg["declaration"]):
        lab = rng.choice(labels)
        if deprecated and i % 4 == 0:
            lab = rng.choice(deprecated)
            dk = rng.choice(prof[lab]["deprecated"])
        elif i % 10 == 1:
            dk = ABSENT
        else:
            dk = rng.choice(prof[lab]["decls"])
        out.append(Query("declaration", scope(units, [lab]), (dk,)))
    for _ in range(cfg["prefix"]):
        view = views[rng.choice(view_names)]
        candidates = [lab for lab in view if prof[lab]["segments"]]
        seg = rng.choice(prof[rng.choice(candidates)]["segments"])
        n = rng.randint(cfg.get("prefix_min_len", 2), cfg.get("prefix_max_len", 4))
        out.append(Query("prefix", scope(units, view), (seg[:n],)))
    for _ in range(cfg["references"]):
        view = views[rng.choice(view_names)]
        target = units[rng.choice(view)].self_key
        out.append(Query("references", scope(units, view), (target,)))
    made = 0
    attempts = 0
    while made < cfg["refs_to_decl"] and attempts < cfg["refs_to_decl"] * 50:
        attempts += 1
        view = views[rng.choice(view_names)]
        lab = rng.choice(view)
        refs = units[lab].facts()["references"]
        if not refs:
            continue
        bound = resolve(rng.choice(refs)["target"], by_self)
        if bound is None:
            continue
        target, _, dk = bound.partition("|")
        out.append(Query("refs-to-decl", scope(units, view), (target, dk)))
        made += 1
    return out, prof
