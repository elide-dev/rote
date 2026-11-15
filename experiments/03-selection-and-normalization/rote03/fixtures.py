"""Hand-checked logical fixtures and seeded synthetic extremes.

These exercise correctness only. They never stand in for 00's real facts in
cost comparisons.

HAND fixture (expected answers are written out literally in tests/):
  inst-a1  three producers. P1 and P3 publish identical facts (duplicate layers,
           one source root). P2 overlaps them: it repeats `a::f`, adds `a::g`
           and `a::fob`, and claims a different `a::foo` (conflicting singleton).
  inst-a2  same crate and local keys as a1, another context: a distinct
           dependency instance whose `a::f` differs, never a conflict. Its P2
           layer is withdrawn.
  inst-b   a cyclic group (Even <-> Odd) written with layer-local references;
           P1 and P2 number the locals differently.
  inst-c   references not analyzed.
  inst-d   only an unsupported-schema layer.
  inst-e   only a layer from an untrusted producer.
"""

import random

from .model import FACT_SCHEMA, encode_layer, layer_record

TRUST = {"producers": ["P1", "P2", "P3"]}
CLOSURE = ["inst-a1", "inst-a2", "inst-b", "inst-c", "inst-d", "inst-e"]


def _ref(file, line, col, length, target):
    return {"file": file, "line": line, "col": col, "len": length, "target": target}


A1 = {
    "declarations": {"a::f|fn": {"kind": "fn", "sig": "fn f()"},
                     "a::foo|struct": {"kind": "struct", "sig": "struct foo"}},
    "exports": {"a::f|fn": {"target": "a1:f"}, "a::foo|struct": {"target": "a1:foo"}},
    "references": [_ref("lib.rs", 1, 4, 1, "T:a::f"), _ref("lib.rs", 9, 2, 3, "T:a::foo"),
                   _ref("lib.rs", 1, 4, 1, "T:a::f")],          # exact duplicate occurrence
    "unresolved_exports": [],
}
A1_P2 = {
    "declarations": {"a::f|fn": {"kind": "fn", "sig": "fn f()"},
                     "a::g|fn": {"kind": "fn", "sig": "fn g()"},
                     "a::foo|struct": {"kind": "struct", "sig": "struct foo<T>"}},
    "exports": {"a::f|fn": {"target": "a1:f"}, "a::fob|fn": {"target": "a1:fob"},
                "a::g|fn": {"target": "a1:g"}},
    "references": [_ref("lib.rs", 1, 4, 1, "T:a::f"), _ref("main.rs", 3, 1, 1, "T:a::g")],
    "unresolved_exports": [],
}
A2 = {
    "declarations": {"a::f|fn": {"kind": "fn", "sig": "fn f(x: u8)"}},
    "exports": {"a::f|fn": {"target": "a2:f"}},
    "references": [_ref("lib.rs", 1, 4, 1, "T:a::f")],
    "unresolved_exports": [],
}
B_P1 = {
    "declarations": {"b::Even|fn": {"kind": "fn", "calls": {"$local": 1}},
                     "b::Odd|fn": {"kind": "fn", "calls": {"$local": 0}}},
    "exports": {"b::Even|fn": {"target": "b:Even"}, "b::Odd|fn": {"target": "b:Odd"}},
    "references": [],
    "unresolved_exports": [],
    "locals": ["b::Even|fn", "b::Odd|fn"],
}
B_P2 = {
    "declarations": {"b::Even|fn": {"kind": "fn", "calls": {"$local": 0}},
                     "b::Odd|fn": {"kind": "fn", "calls": {"$local": 1}}},
    "exports": {"b::Even|fn": {"target": "b:Even"}, "b::Odd|fn": {"target": "b:Odd"}},
    "references": [],
    "unresolved_exports": [],
    "locals": ["b::Odd|fn", "b::Even|fn"],
}
C = {
    "declarations": {"c::fold|fn": {"kind": "fn", "sig": "fn fold()"}},
    "exports": {"c::fold|fn": {"target": "c:fold"}},
    "references": None,
    "unresolved_exports": [],
}
D = {"declarations": {"d::x|fn": {"kind": "fn"}}, "exports": {"d::x|fn": {"target": "d:x"}},
     "references": [], "unresolved_exports": []}
E = {"declarations": {"e::fx|fn": {"kind": "fn"}}, "exports": {"e::fx|fn": {"target": "e:fx"}},
     "references": [_ref("lib.rs", 2, 2, 1, "T:a::f")], "unresolved_exports": []}

# (producer, instance, facts, schema)
HAND = [
    ("P1", "inst-a1", A1, FACT_SCHEMA),
    ("P2", "inst-a1", A1_P2, FACT_SCHEMA),
    ("P3", "inst-a1", A1, FACT_SCHEMA),
    ("P1", "inst-a2", A2, FACT_SCHEMA),
    ("P2", "inst-a2", A2, FACT_SCHEMA),          # withdrawn in HAND_STATUS
    ("P1", "inst-b", B_P1, FACT_SCHEMA),
    ("P2", "inst-b", B_P2, FACT_SCHEMA),
    ("P1", "inst-c", C, FACT_SCHEMA),
    ("P1", "inst-d", D, "rote03-facts/v9"),
    ("mallory", "inst-e", E, FACT_SCHEMA),
]


class Catalog:
    """Layer records, their encoded sources, and the raw facts behind each layer."""

    def __init__(self, profile, store):
        self.profile, self.store = profile, store
        self.records = []
        self.facts = {}      # layer id -> raw facts (for the oracle only)
        self.roots = {}      # (instance, canonical facts) -> source root

    def add(self, producer, instance, facts, schema=FACT_SCHEMA):
        root = encode_layer(self.profile, self.store, instance, facts, schema)
        rec = layer_record(self.profile.hasher, producer, instance, schema, root)
        self.records.append(rec)
        self.facts[rec["layer"]] = facts
        return rec

    def admitted_facts(self, selection):
        out = {}
        for r in selection.admitted:
            out.setdefault(r["instance"], []).append(self.facts[r["layer"]])
        return out

    def find(self, producer, instance):
        return next(r for r in self.records
                    if r["producer"] == producer and r["instance"] == instance)


def hand_catalog(profile, store):
    cat = Catalog(profile, store)
    for producer, inst, facts, schema in HAND:
        cat.add(producer, inst, facts, schema)
    status = {cat.find("P2", "inst-a2")["layer"]: "withdrawn"}
    return cat, status


def synthetic(seed, instances=40, decls=120, refs=300, producers=3, conflict_rate=0.02):
    """Seeded extremes: many leaves and routing levels, overlap, duplicates, conflicts.

    Returns (closure, [(producer, instance, facts)]). Every instance has one base
    fact set; each producer publishes it whole (duplicate), a projection of it
    (overlap), or a copy with a few altered declarations (conflicts). Local keys
    repeat across instances on purpose (distinct dependency instances).
    """
    rng = random.Random(seed)
    words = ["alpha", "beta", "gamma", "delta", "eps", "zeta", "eta", "theta", "iota", "kappa",
             "lambda", "mu", "nu", "xi", "omicron", "pi", "rho", "sigma", "tau", "upsilon"]
    closure, entries = [], []
    targets = [f"T:{w}{i}" for w in words for i in range(8)]
    for i in range(instances):
        inst = f"syn-{i:03d}"
        closure.append(inst)
        crate = f"c{i % 7}"     # 7 crates, many instances each
        d = {}
        for j in range(decls):
            path = f"{crate}::{rng.choice(words)}::{rng.choice(words)}{j}"
            kind = rng.choice(["fn", "struct", "trait"])
            d[f"{path}|{kind}"] = {"kind": kind, "sig": f"{kind} {path}()" + "x" * rng.randint(0, 200)}
        exports = {k: {"target": f"{inst}:{k}"} for k in sorted(d) if rng.random() < 0.7}
        occ = [_ref(f"src/{rng.randint(0, 9)}.rs", rng.randint(1, 3000), rng.randint(1, 80),
                    rng.randint(1, 20), rng.choice(targets)) for _ in range(refs)]
        base = {"declarations": d, "exports": exports, "references": occ,
                "unresolved_exports": []}
        for p in range(rng.randint(1, producers)):
            mode = rng.choice(["whole", "whole", "projection", "conflict"])
            if mode == "whole":
                facts = base
            elif mode == "projection":
                keep = sorted(d)[: len(d) // 2]
                facts = {"declarations": {k: d[k] for k in keep},
                         "exports": {k: v for k, v in exports.items() if k in keep},
                         "references": occ[: len(occ) // 2], "unresolved_exports": [],
                         "references_partial": True}
            else:
                alt = dict(d)
                for k in sorted(d):
                    if rng.random() < conflict_rate:
                        alt[k] = {**d[k], "sig": d[k]["sig"] + " /*alt*/"}
                facts = {**base, "declarations": alt}
            entries.append((f"S{p}", inst, facts))
    if instances > 1:
        # One instance with references not analyzed by its only producer.
        entries = [e for e in entries if e[1] != closure[-1]]
        entries.append(("S0", closure[-1], {**entries[0][2], "references": None}))
    return closure, entries
