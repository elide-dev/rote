"""Hand-written units in experiment 00's facts format, for `make check`.

  U1  alpha 1.0.0, rustc key A. Declarations parse_config (fn), Config
      (struct), io (module), io::FileReader (struct). References: two local
      links to parse_config in JSON-kind spelling, a member anchor on Config,
      a local source span and a toolchain link.
  U2  beta 2.0.0, rustc key B. Declaration run (fn). References into alpha in
      cross-crate page spelling: fn.parse_config.html, io/index.html,
      struct.Config.html, and one to an unproduced unit.
  U3  alpha 1.0.0 in another context, rustc key C: the same declarations as
      U1 (shared payloads, distinct membership); references not produced.
  U4  alpha 1.1.0, rustc key D: parse_config only, identical to 1.0.0's
      (a payload shared across versions).
"""

import hashlib
import json
from compression import zstd

from .corpus import canonical

K1, K2, K3, K4 = "1" * 64, "2" * 64, "3" * 64, "4" * 64
A, B, C, D = "a" * 64, "b" * 64, "c" * 64, "d" * 64


def decl(path, kind, docs, line):
    return {"path": path, "kind": kind, "docs": docs, "deprecation": None, "attrs": [],
            "span": {"file": f"$REGISTRY/src/{path.split('::')[0]}.rs", "begin": [line, 1],
                     "end": [line + 2, 2]},
            "signature": {kind: {"sig": {"inputs": [["path", {"primitive": "str"}]]}}} if kind == "function"
            else {kind: {}},
            "links": {}}


ALPHA = {
    "alpha::parse_config|function": decl("alpha::parse_config", "function",
                                         "Parses a configuration file from disk.\n\nMore text.", 10),
    "alpha::Config|struct": decl("alpha::Config", "struct", "Holds settings for the parser.", 20),
    "alpha::io|module": decl("alpha::io", "module", "Input and output helpers.", 1),
    "alpha::io::FileReader|struct": decl("alpha::io::FileReader", "struct", None, 5),
}


def ref(file, line, col, n, target):
    return {"file": file, "line": line, "col": col, "len": n, "target": target}


FACTS = {
    K1: {"declarations": ALPHA, "exports": {}, "unresolved_exports": [], "references": [
        ref("lib.rs", 30, 4, 12, f"{A}|alpha/function.parse_config.html"),
        ref("lib.rs", 31, 8, 12, f"{A}|alpha/function.parse_config.html"),
        ref("lib.rs", 32, 0, 4, f"{A}|alpha/struct.Config.html#method.load"),
        ref("lib.rs", 33, 0, 3, f"{A}|src:lib.rs#1-2"),
        ref("lib.rs", 34, 0, 6, "toolchain|std/string/struct.String.html")]},
    K2: {"declarations": {"beta::run|function": decl("beta::run", "function",
                                                     "Runs the parser with a configuration.", 3)},
         "exports": {}, "unresolved_exports": [], "references": [
        ref("main.rs", 5, 4, 12, f"{A}|alpha/fn.parse_config.html"),
        ref("main.rs", 6, 4, 2, f"{A}|alpha/io/index.html"),
        ref("main.rs", 7, 4, 6, f"{A}|alpha/struct.Config.html"),
        ref("main.rs", 8, 4, 6, f"unproduced:libz.rlib|z/fn.inflate.html")]},
    K3: {"declarations": ALPHA, "exports": {}, "unresolved_exports": [], "references": None},
    K4: {"declarations": {"alpha::parse_config|function": ALPHA["alpha::parse_config|function"]},
         "exports": {}, "unresolved_exports": [], "references": []},
}

UNITS = [
    (K1, A, "alpha", "1.0.0", "host"),
    (K2, B, "beta", "2.0.0", "host"),
    (K3, C, "alpha", "1.0.0", "linux"),
    (K4, D, "alpha", "1.1.0", "host"),
]


def write_tree(root):
    """Write the fixture units as 00's facts tree under `root`."""
    by_cfg = {}
    for key, self_key, name, version, cfg in UNITS:
        out = root / "demo-1.0.0" / cfg
        out.mkdir(parents=True, exist_ok=True)
        blob = canonical(FACTS[key])
        (out / f"{key}.json.zst").write_bytes(zstd.compress(blob))
        by_cfg.setdefault(cfg, []).append({
            "tool": "rustdoc", "key": key, "self_key": self_key, "crate": name,
            "package": {"kind": "registry", "name": name, "version": version,
                        "checksum": hashlib.sha256(f"{name}{version}".encode()).hexdigest()},
            "facts": f"{key}.json.zst", "facts_digest": hashlib.sha256(blob).hexdigest(),
            "cpu_s": 0.1, "refs_cpu_s": 0.1})
    by_cfg["host"].append({"tool": "rustdoc", "key": "9" * 64, "self_key": "9" * 64, "crate": "app",
                           "package": {"kind": "private"}, "facts": "x.json.zst"})
    for cfg, units in by_cfg.items():
        (root / "demo-1.0.0" / cfg / "units.json").write_text(json.dumps(
            {"project": "demo-1.0.0", "config": cfg, "units": units}))
    return root
