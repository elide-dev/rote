"""Hand-made units for `check`. Every expectation in tests/ is computed by hand
from these definitions, not by the code under test.

Graph (exact contexts; a dependent's key changes when its dependency's does):

  alpha 1.0.0  a1    declares alpha::Thing (struct), alpha::make (function)
  alpha 1.0.1  a1d   documentation-only edit of a1; its self references shift down a line
  alpha 2.0.0  a2    alpha::Thing, alpha::make_thing (make is gone)
  beta  1.0.0  b1    against a1: 2 uses of Thing, 1 of make; re-exports Thing
  beta  1.0.0  b1f   b1 with feature "extra": also declares beta::extra
  beta  1.0.0  b2    against a2: 1 use of Thing, 1 of make_thing
  gamma 1.0.0  c1    against b1: 1 use of beta::run; 1 use of delta (never admitted)
  gamma 1.0.0  c1f   c1 against b1f
  gamma 1.0.0  c2    c1 against b2
  omega 1.0.0  o1    } byte-identical facts under two packages (shared content,
  omicron 1.0.0 o2    } independently admitted derivations)
  zeta  1.0.0  z1    references could not be extracted (facet not producible)
"""

import hashlib

from .model import Unit, decl_urls, digest


def K(name):
    return hashlib.sha256(name.encode()).hexdigest()


def S(name):
    """Self key: the key dependents' references name (00's rustc unit key)."""
    return K(name + ".rlib")


def coords(*cs):
    return digest(sorted(cs))


def ref(target, url):
    return f"{S(target)}|{url}"


def decls(**items):
    out = {}
    for spec, doc in items.items():
        path, kind = spec.replace("__", "::").split("_as_")
        out[f"{path}|{kind}"] = (digest([path, kind, doc]), tuple(decl_urls(path, kind)))
    return out


def unit(name, crate, version, decl_map, exports, refs, package=None):
    pkg = package or crate
    return Unit(K(name), S(name), {"name": pkg, "version": version, "checksum": K(pkg + version)},
                crate, decl_map, exports, refs, cpu={"declarations": 1.0, "references": 0.5})


def catalog():
    A = decls(alpha__Thing_as_struct="A thing.", alpha__make_as_function="Make one.")
    Ad = decls(alpha__Thing_as_struct="A thing, documented better.",
               alpha__make_as_function="Make one.")
    A2 = decls(alpha__Thing_as_struct="A thing.", alpha__make_thing_as_function="Make a thing.")
    a_exports = {"alpha::Thing|struct": "self|alpha::Thing|struct",
                 "alpha::make|function": "self|alpha::make|function"}
    u = {}
    u["a1"] = unit("a1", "alpha", "1.0.0", A, a_exports, {
        ref("a1", "alpha/struct.Thing.html"): (1, coords(("lib.rs", 3, 5, 5))),
        "toolchain|std/string/struct.String.html": (2, coords(("lib.rs", 4, 1, 6), ("lib.rs", 9, 1, 6))),
    })
    u["a1d"] = unit("a1d", "alpha", "1.0.1", Ad, a_exports, {
        ref("a1d", "alpha/struct.Thing.html"): (1, coords(("lib.rs", 4, 5, 5))),
        "toolchain|std/string/struct.String.html": (2, coords(("lib.rs", 5, 1, 6), ("lib.rs", 10, 1, 6))),
    })
    u["a2"] = unit("a2", "alpha", "2.0.0", A2, {
        "alpha::Thing|struct": "self|alpha::Thing|struct",
        "alpha::make_thing|function": "self|alpha::make_thing|function"}, {
        ref("a2", "alpha/struct.Thing.html"): (1, coords(("lib.rs", 3, 5, 5))),
    })
    B = decls(beta__run_as_function="Run.")
    b_exports = {"beta::run|function": "self|beta::run|function",
                 "beta::Thing|struct": "a1|alpha::Thing|struct"}
    b_refs = {
        ref("a1", "alpha/struct.Thing.html"): (2, coords(("lib.rs", 1, 12, 5), ("lib.rs", 7, 9, 5))),
        ref("a1", "alpha/fn.make.html"): (1, coords(("lib.rs", 8, 5, 4))),
        ref("b1", "beta/fn.run.html"): (1, coords(("lib.rs", 20, 3, 3))),
    }
    u["b1"] = unit("b1", "beta", "1.0.0", B, b_exports, b_refs)
    u["b1f"] = unit("b1f", "beta", "1.0.0", {**B, **decls(beta__extra_as_function="Extra.")},
                    {**b_exports, "beta::extra|function": "self|beta::extra|function"},
                    {ref("a1", "alpha/struct.Thing.html"): (2, coords(("lib.rs", 1, 12, 5), ("lib.rs", 7, 9, 5))),
                     ref("a1", "alpha/fn.make.html"): (1, coords(("lib.rs", 8, 5, 4))),
                     ref("b1f", "beta/fn.run.html"): (1, coords(("lib.rs", 20, 3, 3)))})
    u["b2"] = unit("b2", "beta", "1.0.0", B, {"beta::run|function": "self|beta::run|function",
                                               "beta::Thing|struct": "a2|alpha::Thing|struct"}, {
        ref("a2", "alpha/struct.Thing.html"): (1, coords(("lib.rs", 1, 12, 5))),
        ref("a2", "alpha/fn.make_thing.html"): (1, coords(("lib.rs", 8, 5, 10))),
    })
    C = decls(gamma__main_as_function="Entry.")
    for name, b in (("c1", "b1"), ("c1f", "b1f"), ("c2", "b2")):
        u[name] = unit(name, "gamma", "1.0.0", C, {"gamma::main|function": "self|gamma::main|function"}, {
            ref(b, "beta/fn.run.html"): (1, coords(("main.rs", 2, 5, 3))),
            ref("d1", "delta/struct.D.html"): (1, coords(("main.rs", 3, 5, 1))),
        })
    shared = {"toolchain|std/string/struct.String.html": (1, coords(("lib.rs", 2, 1, 6)))}
    for name, pkg in (("o1", "omega"), ("o2", "omicron")):
        u[name] = unit(name, "alpha", "1.0.0", A, a_exports, dict(shared), package=pkg)
    u["z1"] = unit("z1", "zeta", "1.0.0", decls(zeta__Z_as_struct="Z."),
                   {"zeta::Z|struct": "self|zeta::Z|struct"}, None)
    return u
