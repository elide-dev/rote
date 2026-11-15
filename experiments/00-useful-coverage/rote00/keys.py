"""Exact-context keys over recorded compiler invocations ("invocation-closure-v1").

A unit's key digests everything its compiler invocation observed that can
change the interpreted program: source package identity, crate name/types,
edition, target, cfgs, semantic codegen and -Z flags, compiler-visible
environment, generated OUT_DIR content, toolchain, and the keys of every
--extern dependency (recursively, through the rustc units that produced them).

The classification is conservative: an argument not explicitly known to be
irrelevant is kept verbatim (after path normalization), so an unknown flag can
only split contexts, never merge them.
"""

from dataclasses import dataclass, field
import hashlib
import json
import os
import re
import tomllib

SCHEME = "invocation-closure-v1"

# Arguments that only control diagnostics, output placement, or Cargo-internal
# naming. Their values are path- or project-specific and cannot change the
# analyzed program. (`-C metadata`/`extra-filename` are Cargo's own context
# hashes; including them would make keys depend on Cargo's hashing scheme.)
IGNORED_WITH_VALUE = {"--error-format", "--json", "--out-dir", "-o", "--emit", "--check-cfg",
                      "--cap-lints", "-L", "--diagnostic-width", "--color", "--crate-version",
                      "-W", "-A", "-D", "-F", "--force-warn", "--extern-html-root-url",
                      "--allow", "--warn", "--deny", "--forbid"}
# -Z options that only select output encoding, never the analyzed program.
IGNORED_UNSTABLE = {"embed-metadata"}
IGNORED_FLAGS = {"--test", "-Zunstable-options", "--document-private-items"}
IGNORED_CODEGEN = {"metadata", "extra-filename", "incremental", "debuginfo", "split-debuginfo",
                   "strip", "embed-bitcode", "linker", "codegen-units", "lto", "prefer-dynamic",
                   "link-arg", "link-args", "relocation-model", "save-temps", "opt-level"}
# Environment Cargo or this harness sets that is volatile or tool plumbing.
IGNORED_ENV = {"CARGO_MAKEFLAGS", "MAKEFLAGS", "MFLAGS", "CARGO", "RUSTC", "RUSTDOC",
               "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "CARGO_RUSTC_CURRENT_DIR",
               "CARGO_TARGET_TMPDIR", "CARGO_PRIMARY_PACKAGE", "CARGO_TARGET_DIR",
               "CARGO_HOME", "RUSTUP_TOOLCHAIN", "RUSTUP_HOME", "CARGO_INCREMENTAL",
               "CARGO_TERM_COLOR", "DYLD_FALLBACK_LIBRARY_PATH", "LD_LIBRARY_PATH",
               "CARGO_MANIFEST_PATH", "CARGO_SBOM_PATH"}
IGNORED_ENV_PREFIXES = ("ROTE00_", "__CARGO", "RUSTUP_")
# Process bookkeeping that the shell or OS adds between Cargo and the wrapper.
# These are not inputs to compilation. __CF_USER_TEXT_ENCODING encodes the macOS
# user id, so keying it would split identical contexts by machine user. A crate
# that does read one of these through env!() still shows up in the dep-info
# env-dep audit, which is keyed separately.
IGNORED_ENV |= {"SHLVL", "_", "PWD", "OLDPWD", "__CF_USER_TEXT_ENCODING",
                "__CFBundleIdentifier", "XPC_FLAGS", "XPC_SERVICE_NAME"}
OUTPUT_SUFFIXES = (".rmeta", ".rlib", ".dylib", ".so", ".dll")
REGISTRY_DIR = re.compile(r"^\$REGISTRY/[^/]+/(?P<pkg>[^/]+)$")


@dataclass
class Unit:
    """One recorded compiler invocation."""
    record: dict
    tool: str
    crate_name: str
    package: dict             # {"kind": "registry"|"private"|"toolchain", ...}
    material: dict            # key material other than externs
    externs: list             # [(name, absolute path or None)]
    outputs: list = field(default_factory=list)
    dep_info: str = None
    key: str = None

    @property
    def id(self):
        return self.record["id"]


def normalizer(pairs):
    def apply(text):
        for prefix, placeholder in pairs:
            text = text.replace(prefix, placeholder)
        return text
    return apply


def lock_checksums(project_dir):
    with open(os.path.join(project_dir, "Cargo.lock"), "rb") as handle:
        lock = tomllib.load(handle)
    out = {}
    for pkg in lock.get("package", ()):
        source = pkg.get("source", "")
        if source.startswith("registry+") and "checksum" in pkg:
            out[(pkg["name"], pkg["version"])] = pkg["checksum"]
    return out


def classify_package(manifest_dir, norm, checksums, project_id):
    rel = norm(manifest_dir)
    m = REGISTRY_DIR.match(rel)
    if m:
        dirname = m["pkg"]
        for (name, version), checksum in checksums.items():
            if dirname == f"{name}-{version}":
                return {"kind": "registry", "name": name, "version": version,
                        "checksum": checksum}
        return {"kind": "refused", "reason": "registry source without Cargo.lock checksum",
                "dir": rel}
    if rel.startswith("$PROJECT"):
        return {"kind": "private", "project": project_id, "dir": rel}
    if rel.startswith("$SYSROOT"):
        return {"kind": "toolchain", "dir": rel}
    return {"kind": "refused", "reason": "unrecognized source", "dir": rel}


def parse(record, norm, checksums, project_id, host, base_env):
    args = record["args"]
    env = record["env"]
    crate_name = None
    crate_types = []
    edition = "2015"
    target = host
    cfgs = []
    kept = []
    codegen = []
    externs = []
    sources = []
    out_dir = None
    extra = ""
    i = 0
    while i < len(args):
        arg = args[i]
        value = None
        name = arg
        if arg.startswith("--") and "=" in arg:
            name, value = arg.split("=", 1)
        elif arg in IGNORED_WITH_VALUE or arg in {"--crate-name", "--crate-type", "--edition",
                                                  "--target", "--cfg", "-C", "--extern", "-Z",
                                                  "--out-dir", "-l", "--cap-lints"}:
            value = args[i + 1] if i + 1 < len(args) else None
            i += 1
        elif arg.startswith("-C") and len(arg) > 2:
            name, value = "-C", arg[2:]
        elif arg.startswith("-Z") and len(arg) > 2:
            name, value = "-Z", arg[2:]
        i += 1
        if name == "--crate-name":
            crate_name = value
        elif name == "--crate-type":
            crate_types.append(value)
        elif name == "--edition":
            edition = value
        elif name == "--target":
            target = value
        elif name == "--cfg":
            cfgs.append(value)
        elif name == "--out-dir":
            out_dir = value
        elif name == "-C":
            opt, _, val = value.partition("=")
            if opt == "extra-filename":
                extra = val
            if opt not in IGNORED_CODEGEN:
                codegen.append(norm(value))
        elif name == "--extern":
            ext_name, _, path = value.partition("=")
            externs.append((ext_name, path or None))
        elif name == "-l":
            pass  # native link directives do not affect analysis
        elif name in IGNORED_WITH_VALUE or name in IGNORED_FLAGS:
            pass
        elif name == "-Z" and (value == "unstable-options"
                               or value.partition("=")[0] in IGNORED_UNSTABLE):
            pass
        elif not arg.startswith("-") and arg.endswith(".rs"):
            sources.append(arg)
        else:
            kept.append(norm(name if value is None else f"{name}={value}"))
    manifest_dir = env.get("CARGO_MANIFEST_DIR", "")
    package = classify_package(manifest_dir, norm, checksums, project_id) if manifest_dir else \
        {"kind": "toolchain-probe"}
    out_dir_env = env.get("OUT_DIR")
    env_norm = norm if not out_dir_env else (lambda t: norm(t.replace(out_dir_env, "$OUT_DIR")))
    visible_env = {}
    for key, value in env.items():
        if key in IGNORED_ENV or key.startswith(IGNORED_ENV_PREFIXES):
            continue
        if base_env.get(key) == value:
            continue  # ambient; see env-dep audit for anything read via env!()
        visible_env[key] = env_norm(value)
    material = {
        "scheme": SCHEME,
        "tool": record["tool"],
        "package": package,
        "crate_name": crate_name,
        "crate_types": sorted(crate_types),
        "edition": edition,
        "target": target,
        "cfgs": sorted(cfgs),
        "codegen": sorted(codegen),
        "other_args": sorted(kept),
        "sources": sorted(norm(s) for s in sources),
        "env": visible_env,
        "out_dir_digest": record.get("out_dir_digest"),
    }
    unit = Unit(record, record["tool"], crate_name, package, material, externs)
    if record["tool"] == "rustc" and out_dir and crate_name:
        unit.outputs = [os.path.join(out_dir, f"lib{crate_name}{extra}{suffix}")
                        for suffix in OUTPUT_SUFFIXES]
        unit.dep_info = os.path.join(out_dir, f"{crate_name}{extra}.d")
    return unit


def unit_ident(unit):
    """Identity shared by a crate's rustc and rustdoc invocations in one build."""
    m = unit.material
    return (json.dumps(m["package"], sort_keys=True), unit.crate_name, m["target"],
            tuple(m["cfgs"]))


def attach_env_deps(units, env_deps, norm):
    """Key every env var a unit read via env!/option_env! (value or absence).

    rustc records these in dep-info; a rustdoc invocation of the same crate
    and cfgs compiles the same source, so it inherits them. Returns dep-info
    files that matched no unit (e.g. build-script probe compilations).
    """
    by_file = {u.dep_info: u for u in units if u.dep_info}
    by_ident = {}
    for u in units:
        if u.tool == "rustc":
            by_ident.setdefault(unit_ident(u), []).append(u)
    unmatched = {}
    for dep_file, lines in env_deps.items():
        unit = by_file.get(dep_file)
        if unit is None:
            unmatched[dep_file] = lines
            continue
        unit.material["env_deps"] = sorted(norm(line) for line in lines)
    for u in units:
        if u.tool == "rustdoc":
            sources = by_ident.get(unit_ident(u), [])
            deps = sorted({d for s in sources for d in s.material.get("env_deps", ())})
            if deps:
                u.material["env_deps"] = deps
    return unmatched


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


def compute(units, toolchain_id):
    """Assign unit.key for every unit; returns {output path: unit}."""
    producers = {}
    for unit in units:
        for out in unit.outputs:
            producers[out] = unit
    state = {}

    def key_of(unit):
        if unit.key is not None:
            return unit.key
        if state.get(unit.id) == "visiting":
            raise ValueError(f"extern cycle at {unit.crate_name}")
        state[unit.id] = "visiting"
        ext = []
        for name, path in unit.externs:
            if path is None:
                ext.append([name, "builtin"])
            elif path in producers:
                ext.append([name, key_of(producers[path])])
            else:
                ext.append([name, "unproduced:" + os.path.basename(path)])
        unit.key = _digest({**unit.material, "toolchain": toolchain_id,
                            "externs": sorted(ext)})
        state[unit.id] = "done"
        return unit.key

    for unit in units:
        key_of(unit)
    return producers
