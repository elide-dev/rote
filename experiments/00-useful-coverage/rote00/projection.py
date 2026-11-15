"""Interface projection of exact contexts ("interface-projection-v1"; evaluation-v2).

A projected key (PK) replaces two inputs of the exact key and keeps every other
one verbatim:

  * target triple -> the target cfg values the crate's own source can observe:
    every `rustc --print cfg --target <triple>` entry whose name occurs as an
    identifier anywhere in the package's library source files, plus
    `target_pointer_width` and `target_endian` always (they fix layout and
    `usize` constants without any cfg). A unit with non-empty generated
    OUT_DIR content keeps the full triple, because generated files are not
    scanned;
  * the exact keys of its --extern dependencies -> their projected keys,
    recursively (the "interface keys" of its externs).

Justification: rustc observes the target in a crate's own code only through
cfg evaluation and target layout. Two units whose source, explicit cfgs,
environment, generated inputs, flags, toolchain and observable target cfgs
are equal, and whose externs are equal under the same rule, have equal inputs
to name resolution and type collection, so their public declarations and
exported names are equal. Two things are not covered by this argument and are
measured instead: target cfgs that reach a crate only through a macro defined
in another crate, and target dependence that rustdoc renders without any cfg
(for example an evaluated constant that depends on alignment).

Only the declaration and export fact parts are projected. Facts name external
items by the exact key of the defining unit; projected facts name them by its
projected key instead. References stay on exact keys.
"""

import functools
import hashlib
import json
import os
import re
import tomllib

SCHEME = "interface-projection-v1"
ALWAYS = ("target_pointer_width", "target_endian")
PROJECTED_PARTS = ("declarations", "exports")
EMPTY_TREE = hashlib.sha256(b"").hexdigest()
HEX_KEY = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Cargo's conventional non-library target directories. Library code cannot
# reach them through `mod`; build-script effects are keyed through cfgs, env
# and OUT_DIR, so the build script source is excluded too.
NON_LIB_DIRS = ("tests", "benches", "examples")


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


def cfg_name(line):
    return line.partition("=")[0]


def referenced_names(text, names):
    """Target cfg names that occur as identifiers in `text`."""
    return {tok for tok in IDENT.findall(text) if tok in names}


@functools.lru_cache(maxsize=None)
def scan_package(pkg_dir, names):
    """Target cfg names referenced by a registry package's library sources."""
    exclude = set()
    manifest = os.path.join(pkg_dir, "Cargo.toml")
    build = "build.rs"
    if os.path.isfile(manifest):
        with open(manifest, "rb") as handle:
            build = tomllib.load(handle).get("package", {}).get("build", "build.rs")
    if isinstance(build, str):
        exclude.add(os.path.normpath(os.path.join(pkg_dir, build)))
    found = set()
    for dirpath, dirnames, filenames in os.walk(pkg_dir):
        if dirpath == pkg_dir:
            dirnames[:] = [d for d in dirnames if d not in NON_LIB_DIRS]
        dirnames.sort()
        for name in sorted(filenames):
            path = os.path.normpath(os.path.join(dirpath, name))
            if not name.endswith(".rs") or path in exclude:
                continue
            with open(path, encoding="utf-8", errors="replace") as handle:
                found |= referenced_names(handle.read(), names)
    return frozenset(found)


def projected_target(target_lines, referenced):
    keep = set(referenced) | set(ALWAYS)
    return sorted(line for line in target_lines if cfg_name(line) in keep)


def project_material(material, target_lines, referenced):
    """Material with the triple replaced by the observable target cfgs."""
    out = dict(material)
    out["scheme"] = SCHEME
    od = material.get("out_dir_digest")
    if od is not None and od != EMPTY_TREE:
        out["target_projection"] = {"full": material["target"]}
    else:
        out["target_projection"] = projected_target(target_lines, referenced)
    del out["target"]
    return out


class Projector:
    """Projected keys for the units of one run.

    `target_cfgs` maps a triple to its `--print cfg` lines; `package_dir(pkg)`
    gives a registry package's source directory (None: not scannable).
    """

    def __init__(self, target_cfgs, package_dir, toolchain):
        self.target_cfgs = target_cfgs
        self.names = frozenset(cfg_name(l) for lines in target_cfgs.values() for l in lines)
        self.package_dir = package_dir
        self.toolchain = toolchain

    def referenced(self, package):
        pkg_dir = self.package_dir(package)
        if pkg_dir is None or not os.path.isdir(pkg_dir):
            return None
        return scan_package(pkg_dir, self.names)

    def keys(self, rows):
        """{exact key: projected key} for every row of one run."""
        rustc = {r["key"]: r for r in rows if r["tool"] == "rustc"}
        out = {}

        def pk(row):
            key = row["key"]
            memo = (row["tool"], key)
            if memo in out:
                return out[memo]
            package = row["package"]
            referenced = self.referenced(package) if package.get("kind") == "registry" else None
            lines = self.target_cfgs.get(row["material"]["target"])
            if referenced is None or lines is None:
                out[memo] = key  # private, refused, or unscannable: exact key, unprojected
                return out[memo]
            ext = []
            names = row.get("extern_names") or [None] * len(row["externs"])
            for name, ek in zip(names, row["externs"]):
                ext.append([name, pk(rustc[ek]) if ek in rustc else ek])
            material = project_material(row["material"], lines, referenced)
            out[memo] = _digest({**material, "toolchain": self.toolchain,
                                 "externs": sorted(ext, key=json.dumps)})
            return out[memo]

        for row in rows:
            pk(row)
        return {k: v for (tool, k), v in out.items() if tool == "rustc"}, \
            {k: v for (tool, k), v in out.items() if tool == "rustdoc"}


# Lists that facts.py sorts by member name. Member names embed keys, so a
# rewritten list must be sorted again to stay canonical.
SORTED_LISTS = {"items", "impls", "implementations", "fields", "variants", "blanket_impls",
                "synthetic_impls"}


def rewrite(obj, mapping):
    """Replace every exact key token in a fact part with its mapped value."""
    def sub(text):
        return HEX_KEY.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)

    def walk(value, key=None):
        if isinstance(value, dict):
            return {sub(k): walk(v, k) for k, v in value.items()}
        if isinstance(value, list):
            out = [walk(v) for v in value]
            if key in SORTED_LISTS and all(isinstance(v, str) for v in out):
                out.sort()
            return out
        if isinstance(value, str):
            return sub(value)
        return value
    return walk(obj)


def project_parts(facts, rustc_pk):
    """Projected declaration and export parts: external items named by projected key."""
    return {part: rewrite(facts[part], rustc_pk) for part in PROJECTED_PARTS}


def inverse(rustc_pk):
    """Projected key -> exact key for one run, and the projected keys that are ambiguous."""
    back = {}
    ambiguous = set()
    for exact, projected in rustc_pk.items():
        if projected in back and back[projected] != exact:
            ambiguous.add(projected)
        back.setdefault(projected, exact)
    return back, ambiguous


def ambiguous_tokens(parts, ambiguous):
    """Projected keys in `parts` that name more than one exact unit in the client's closure."""
    if not ambiguous:
        return set()
    text = json.dumps(parts, ensure_ascii=False)
    return {tok for tok in HEX_KEY.findall(text) if tok in ambiguous}


def deproject(parts, back, ambiguous):
    """Map projected parts back to this run's exact keys; None if ambiguous.

    Names only: a hashed member name (`impl:...:for:<hash>`) keeps the hash of
    the projected type, so de-projected parts are compared in projected form.
    """
    if ambiguous_tokens(parts, ambiguous):
        return None
    return rewrite(parts, back)


def soundness(entries):
    """Projected-key collisions with different projected parts.

    `entries` yields (run id, unit row) for documented units with projected
    facts. Returns (groups, conflicts): every projected key with the exact keys
    and runs it covers, and the keys whose projected parts disagree.
    """
    groups = {}
    for rid, u in entries:
        g = groups.setdefault(u["projected_key"], {"exact": set(), "runs": set(), "parts": {}})
        g["exact"].add(u["key"])
        g["runs"].add(rid)
        for part, d in u["projected_part_digests"].items():
            g["parts"].setdefault(part, set()).add(d)
    conflicts = [{"projected_key": pk, "exact_keys": len(g["exact"]),
                  "parts": sorted(p for p, ds in g["parts"].items() if len(ds) > 1),
                  "runs": sorted(g["runs"])}
                 for pk, g in sorted(groups.items())
                 if any(len(ds) > 1 for ds in g["parts"].values())]
    return groups, conflicts
