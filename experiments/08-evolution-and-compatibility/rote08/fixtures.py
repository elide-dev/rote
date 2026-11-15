"""Hand-built units for `make check`. Expected answers in tests/ are written out by hand.

Three packages:
  alpha@1.0.0  f (deprecated), g, Widget; references into beta, itself and std
  beta@2.0.0   Thing, make (deprecated), inner (module); one unresolved glob re-export
  gamma@0.1.0  h (deprecated, note null); references into alpha and beta

Sets used by the evolution sequence: H = {alpha, beta}, H1 = {alpha},
A = gamma (withdrawn: hazardous-data), B = beta (v2 withdrawn: correctness).
"""

import hashlib

from .sources import SCHEME, SourceUnit

TC = "nightly-2026-10-09"
TC_PREV = "nightly-2026-09-16"


def key(name):
    return hashlib.sha256(name.encode()).hexdigest()


KA, KB, KC = key("unit-alpha"), key("unit-beta"), key("unit-gamma")
SA, SB, SC = key("rustc-alpha"), key("rustc-beta"), key("rustc-gamma")


def span(file, line, end):
    return {"file": file, "begin": [line, 1], "end": [end, 2]}


def decl(path, kind, docs=None, deprecation=None, line=1):
    return {"path": path, "kind": kind, "span": span("src/lib.rs", line, line + 2),
            "docs": docs, "deprecation": deprecation, "attrs": [],
            "signature": {kind: {"name": path.rsplit("::", 1)[-1]}}, "links": {}}


def export(path, kind):
    return {"path": path, "kind": kind, "target": f"self|{path}|{kind}"}


def occ(file, line, col, length, target):
    return {"file": file, "line": line, "col": col, "len": length, "target": target}


DEP_F = {"since": "1.0", "note": "use g"}
DEP_MAKE = {"since": "2.0", "note": "use Thing::new"}
DEP_H = {"since": "0.1", "note": None}

FACTS = {
    KA: {
        "declarations": {
            "alpha::f|function": decl("alpha::f", "function", "Old entry point.\n\nUse g.", DEP_F, 3),
            "alpha::g|function": decl("alpha::g", "function", "New entry point.", None, 6),
            "alpha::Widget|struct": decl("alpha::Widget", "struct", None, None, 9),
        },
        "exports": {k: export(*k.split("|")) for k in
                    ("alpha::f|function", "alpha::g|function", "alpha::Widget|struct")},
        "unresolved": [],
        "references": [
            occ("src/lib.rs", 5, 4, 5, f"{SB}|beta/struct.Thing.html"),
            occ("src/lib.rs", 6, 8, 4, f"{SB}|beta/fn.make.html"),
            occ("src/lib.rs", 7, 2, 1, f"{SA}|alpha/function.f.html"),
            occ("src/lib.rs", 9, 2, 3, "toolchain|std/vec/struct.Vec.html"),
        ],
    },
    KB: {
        "declarations": {
            "beta::Thing|struct": decl("beta::Thing", "struct", "A thing.", None, 2),
            "beta::make|function": decl("beta::make", "function", "Makes a thing.", DEP_MAKE, 5),
            "beta::inner|module": decl("beta::inner", "module", None, None, 8),
        },
        "exports": {k: export(*k.split("|")) for k in
                    ("beta::Thing|struct", "beta::make|function", "beta::inner|module")},
        "unresolved": [{"at": "beta", "glob": "inner::*"}],
        "references": [occ("src/lib.rs", 2, 1, 5, f"{SB}|beta/struct.Thing.html")],
    },
    KC: {
        "declarations": {"gamma::h|function": decl("gamma::h", "function", "Helper.", DEP_H, 1)},
        "exports": {"gamma::h|function": export("gamma::h", "function")},
        "unresolved": [],
        "references": [
            occ("src/main.rs", 1, 0, 5, f"{SA}|alpha/fn.g.html"),
            occ("src/main.rs", 2, 0, 5, f"{SB}|beta/struct.Thing.html"),
        ],
    },
}
PACKAGES = {KA: ("alpha", "1.0.0"), KB: ("beta", "2.0.0"), KC: ("gamma", "0.1.0")}
SELF = {KA: SA, KB: SB, KC: SC}
SETS = {"H": ["alpha@1.0.0", "beta@2.0.0"], "H1": ["alpha@1.0.0"], "A": "gamma@0.1.0",
        "B": "beta@2.0.0"}


def units(toolchain=TC, facts=None):
    out = {}
    for k, f in (facts or FACTS).items():
        name, version = PACKAGES[k]
        out[k] = SourceUnit(k, SELF[k], {"kind": "registry", "name": name, "version": version,
                                         "checksum": key(name)}, name, toolchain,
                            [(SCHEME, toolchain, k)], facts=f, ident=name)
    return out


def by_self(us):
    return {u.self_key: u for u in us.values()}


VIEWS = {"all": [KA, KB, KC], "ab": [KA, KB]}
