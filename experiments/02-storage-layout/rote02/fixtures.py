"""Synthetic units for correctness checks and extremes (never for real-workload claims).

Each builder returns a unit in the encoder's form:
{"facets": {facet: sorted [[key, value], ...] or None}}. Keys follow the
workload's shapes: declarations `path|kind`, occurrences
`owner\\x1ffile\\x1fLLLLLLL:CCCCC:NNNNN`, exports `path|kind`.
"""

import random

from .cut import hits

SEP = "\x1f"


def occ_key(owner, file, line, col, n):
    return f"{owner}{SEP}{file}{SEP}{line:07d}:{col:05d}:{n:05d}"


def build(decls, docs=None, occurrences=None, exports=None, types=True):
    """decls: {key: decl value}; docs: {key: text}; occurrences: [(owner, target)]."""
    docs = docs or {}
    facets = {
        "declarations": sorted([k, v] for k, v in decls.items()),
        "types": sorted([k, {"signature": {"fn": k.split("|")[0]}}] for k in decls) if types
        else [],
        "documentation": sorted([k, {"docs": d}] for k, d in docs.items()),
        "occurrences": None if occurrences is None else sorted(
            [occ_key(owner, "lib.rs", i + 1, 4, 3), {"t": target}]
            for i, (owner, target) in enumerate(occurrences)),
        "exports": sorted([k, {"target": "self|" + k}] for k in (exports or [])),
    }
    return {"facets": facets}


def decl(key):
    path, _, kind = key.partition("|")
    return {"kind": kind, "span": {"file": "lib.rs", "begin": [1, 0], "end": [2, 1]},
            "attrs": [], "deprecation": None, "links": {}}


def names(n, prefix="demo::m", kind="fn", rng=None):
    return [f"{prefix}{i // 100}::item_{i:06d}|{kind}" for i in range(n)]


def synthetic(n_decls, doc_share, occ_per_decl, seed=7, payload=None):
    rng = random.Random(seed)
    keys = names(n_decls)
    docs = {k: f"Documentation for {k.split('|')[0]}." for k in keys if rng.random() < doc_share}
    if payload:
        for k in sorted(docs)[: payload[0]]:
            docs[k] = "x" * payload[1]
    occ = [(k, f"self|{rng.choice(keys)}") for k in keys for _ in range(occ_per_decl)]
    return build({k: decl(k) for k in keys}, docs, occ, exports=keys[: n_decls // 2])


def no_natural_boundary(n, bits=5):
    """Keys whose cut hash never meets the threshold: every cut is forced."""
    out, i = [], 0
    while len(out) < n:
        k = f"adv::k{i:07d}|fn"
        if not hits(k, bits):
            out.append(k)
        i += 1
    return out


def catalog():
    """Named extremes for `run` (each reported per layout, refusals included)."""
    rng = random.Random(11)
    keys = names(3000)
    skew_targets = [f"target-{i:02d}-" + "z" * 40 for i in range(10)]
    skew_occ = [(keys[i % 300], rng.choice(skew_targets) if rng.random() < 0.8
                 else f"unique-target-{i:06d}-" + "u" * 20) for i in range(8000)]
    adv = no_natural_boundary(4000)
    long_keys = [f"demo::{'l' * 900}::{i:05d}|fn" for i in range(300)]
    return {
        "tiny": build({"t::one|fn": decl("t::one|fn")}, {}, [("t::one|fn", "self|x")],
                      exports=["t::one|fn"]),
        "large": synthetic(12000, 0.3, 3),
        "sparse-docs": synthetic(3000, 0.01, 1),
        "dense-occurrences": build({k: decl(k) for k in keys[:50]}, {},
                                   [(keys[7], f"self|{keys[i % 50]}") for i in range(40000)]),
        "long-keys": build({k: decl(k) for k in long_keys}, {k: "d" for k in long_keys[::3]},
                           [], exports=long_keys),
        "large-payloads": synthetic(200, 0.5, 1, payload=(5, 100_000)),
        "oversized-payload": synthetic(50, 0.5, 1, payload=(1, 400_000)),
        "over-limit-key": build({f"demo::{'k' * 1100}|fn": decl("x|fn")}, {}, []),
        "skewed-dictionary": build({k: decl(k) for k in keys[:300]}, {}, skew_occ),
        "many-empty-ranges": build({k: decl(k) for k in keys}, {}, [], types=False),
        "occurrences-not-analyzed": build({k: decl(k) for k in keys[:500]},
                                          {k: "d" for k in keys[:500:7]}, None),
        "no-natural-boundary": build({k: decl(k) for k in adv},
                                     {k: "doc" for k in adv[::5]}, [(k, "self|t") for k in adv]),
    }
