"""TypeScript lock-only context establishment: package-lock.json + tsconfig + published tables.

Client files (build/clients/ts/<project>__<config>/): the consumer's own
`package.json`, `package-lock.json` and compiler options (00 transcribed the
project's tsconfig into the configuration), and the compiler it pins.

Published tables (build/tables/ts/):
  releases.json.zst   per release: typed or not, and per producer profile
                      (`ts<major.minor>-<nodenext|bundler>`): entry resolution,
                      import labels of its declaration files (`module:x`,
                      `types:x`), whether it declares globals or augments a
                      module, and the `/// <reference lib>` names its files use
  toolchain.json      per pinned compiler: lib file -> referenced libs, and
                      the default lib file per target (from the compiler's own
                      lib directory: toolchain data, not a dependency)

Lock-only configuration: compiler version, module resolution and modes
(the compiler's option defaulting), the program's dependency units (direct
roots and automatic `@types`, then every import label of a typed unit,
resolved through the lockfile's install layout by Node's walk-up), each
unit's entry resolution and `--extern` edges, the lib files, the global
environment (units whose published manifest declares globals or augments a
module) and the global merge key (as experiment 11 computes it).
"""

import glob
import hashlib
import json
import os
import re
import shutil
import sys
import tomllib

from . import common

ROOT = common.EXP00 / "ts"
OUT = common.TABLES / "ts"
COMPILERS = {"5.9": "5.9.3", "6.0": "6.0.3"}
LIB_ALIAS = {"es6": "es2015", "es7": "es2016"}
REF_LIB = re.compile(r'^\s*///\s*<reference\s+lib\s*=\s*["\']([^"\']+)["\']', re.M)


def require():
    common.require([ROOT / "build" / "facts", ROOT / "build" / "producer" / "out",
                    ROOT / "build" / "inputs", ROOT / "tools" / "node_modules"], common.MAKE_00["ts"])


def corpus():
    return tomllib.loads((ROOT / "corpus" / "projects-v1.toml").read_text())


def _lockfile_mod():
    sys.dont_write_bytecode = True
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from rotets import lockfile  # noqa: PLC0415  (00's pure lockfile walk; read-only import)
    return lockfile


# ------------------------------------------------------------------ compiler option rules

def resolution_of(ts_minor, options):
    """moduleResolution the compiler uses (its documented defaulting)."""
    mr = str(options.get("moduleResolution") or "").lower()
    named = {"node": "Node10", "node10": "Node10", "node16": "Node16", "nodenext": "NodeNext",
             "bundler": "Bundler", "classic": "Classic"}
    if mr:
        return named[mr]
    module = str(options.get("module") or "").lower()
    if module == "node16":
        return "Node16"
    if module == "nodenext":
        return "NodeNext"
    if module == "preserve":
        return "Bundler"
    if ts_minor.startswith("5."):
        return "Node10" if module in ("commonjs", "") else "Classic"
    return "Bundler"  # TypeScript 6.0: Bundler for every other module kind


def modes_of(resolution):
    return ["import", "require"] if resolution in ("Node16", "NodeNext") else ["import"]


def family(resolution):
    return "nodenext" if resolution in ("Node16", "NodeNext") else "bundler"


def lib_file(name, lib_map=None):
    name = name.lower()
    if lib_map and name in lib_map:
        return lib_map[name]
    return f"lib.{LIB_ALIAS.get(name, name)}.d.ts"


def lib_closure(roots, refs, lib_map=None):
    out, stack = set(), list(roots)
    while stack:
        f = stack.pop()
        if f in out or f not in refs:
            continue
        out.add(f)
        stack.extend(lib_file(x, lib_map) for x in refs[f])
    return out


# ------------------------------------------------------------------ client side

def types_name(pkg):
    return f"@types/{pkg[1:].replace('/', '__')}" if pkg.startswith("@") else f"@types/{pkg}"


def resolve_label(label, path, packages, lockfile, typed):
    """Install path an import label resolves to from `path`, as the compiler would.

    `types:x` looks for @types/x, then x. `module:x` takes x when the release
    there ships types, else @types/x (the compiler's fallback), else an untyped x.
    """
    kind, _, spec = label.partition(":")
    pkg = "/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0]
    if kind == "types":
        order = [types_name(pkg), pkg]
    else:
        own = lockfile.resolve(packages, pkg, path)
        if own is not None and typed(own):
            return own
        at = lockfile.resolve(packages, types_name(pkg), path)
        return at  # an untyped resolution adds no declaration file to the program
    for name in order:
        t = lockfile.resolve(packages, name, path)
        if t is not None:
            return t
    return None


def establish(client, tables, lockfile):
    req = client["request"]
    ts_minor = req["typescript"]
    options = req["options"]
    resolution = resolution_of(ts_minor, options)
    fam = family(resolution)
    pid = f"ts{ts_minor}-{fam}"
    lock = json.loads(client["files"]["package-lock.json"])
    packages = lock["packages"]
    root = packages.get("", {})
    rels = tables["releases"]
    counts = {"lock_packages": len(packages) - 1, "unpublished": 0, "profile_missing": 0,
              "unresolved_labels": 0}
    def typed(p):
        e = packages[p]
        r = rels.get(f"{lockfile.package_name(p, e)}@{e.get('version')}")
        return bool(r and r["typed"])

    # Roots: the consumer's direct dependencies (00's policy) and automatic @types.
    roots = []
    for name in lockfile.root_names(root, req["roots"]):
        p = resolve_label(f"module:{name}", "", packages, lockfile, typed) or \
            lockfile.resolve(packages, name, "")
        if p is not None:
            roots.append(p)
    # The installed tree is the closure of those roots (00 installs exactly this),
    # so automatic type inclusion sees only top-level @types in it. TypeScript 6.0
    # defaults `types` to [] (no automatic inclusion).
    installed, _, _ = lockfile.closure(lock, req["roots"])
    if options.get("types") is not None:
        auto = [f"@types/{t}" for t in options["types"]]
    elif ts_minor.startswith("5."):
        auto = sorted(k[len("node_modules/"):] for k in installed
                      if k.startswith("node_modules/@types/") and k.count("node_modules/") == 1)
    else:
        auto = []
    for name in auto:
        p = lockfile.resolve(packages, name, "")
        if p is not None:
            roots.append(p)
    units, queue = {}, list(dict.fromkeys(roots))
    while queue:
        path = queue.pop(0)
        if path in units:
            continue
        entry = packages[path]
        name = lockfile.package_name(path, entry)
        rid = f"{name}@{entry.get('version')}"
        rec = rels.get(rid)
        u = {"path": path, "name": name, "version": entry.get("version"), "release": rid,
             "entries": [], "externs": [], "documented": False}
        units[path] = u
        if rec is None:
            counts["unpublished"] += 1
            continue
        prof = rec["profiles"].get(pid)
        if not rec["typed"]:
            continue
        if prof is None:
            counts["profile_missing"] += 1
            continue
        u["documented"] = True
        u["entries"] = prof["entries"]
        for label in prof["labels"]:
            target = resolve_label(label, path, packages, lockfile, typed)
            if target is None:
                counts["unresolved_labels"] += 1
                continue
            u["externs"].append([label, target])
            queue.append(target)
        for label in prof.get("open_labels") or ():
            target = resolve_label(label, path, packages, lockfile, typed)
            if target is not None:
                u["externs"].append([label, target])
                queue.append(target)
        u["externs"].sort()
    # Lib files: the compiler's own lib closure plus libs the program's files reference.
    tc = tables["toolchain"][COMPILERS[ts_minor]]
    lm = tc["lib_map"]
    if options.get("lib"):
        lib_roots = [lib_file(x, lm) for x in options["lib"]]
    else:
        lib_roots = [tc["default_lib"][str(options.get("target", "es5")).lower()]]
    referenced = set()
    env = []
    for u in units.values():
        rec = rels.get(u["release"])
        if rec is None:
            continue
        referenced.update(lib_file(x, lm) for x in rec.get("reference_libs") or ())
        if rec["globals"]:
            env.append(u["release"])
    lib = sorted(lib_closure(set(lib_roots) | referenced, tc["refs"], lm))
    env = sorted(set(env))
    merge_key = common.digest({"typescript": COMPILERS[ts_minor], "lib": lib, "env": env}, 16)
    counts["units"] = len(units)
    return {"typescript": COMPILERS[ts_minor], "resolution": resolution,
            "modes": "+".join(modes_of(resolution)), "profile": pid,
            "units": sorted(units.values(), key=lambda u: u["path"]), "lib_files": lib,
            "env": env, "merge_key": merge_key, "counts": counts}


# ------------------------------------------------------------------ build side

def toolchain_table():
    out = {}
    for minor, full in COMPILERS.items():
        libdir = ROOT / "tools" / "node_modules" / f"typescript-{minor}" / "lib"
        refs = {}
        for f in sorted(glob.glob(str(libdir / "lib*.d.ts"))):
            refs[os.path.basename(f)] = sorted(set(REF_LIB.findall(open(f, encoding="utf-8").read())))
        targets = ["es3", "es5", "es6", "es2015"] + [f"es{y}" for y in range(2016, 2026)] + ["esnext"]
        default = {}
        for t in targets:
            if t in ("es3", "es5"):
                default[t] = "lib.d.ts"
            elif t in ("es6", "es2015"):
                default[t] = "lib.es6.d.ts"
            else:
                default[t] = f"lib.{t}.full.d.ts"
        src = open(libdir / "typescript.js", encoding="utf-8").read()
        start = src.index("var libEntries = [")
        block = src[start:src.index("];", start)]
        lib_map = dict(re.findall(r'\[\s*"([^"]+)",\s*"([^"]+)"\s*\]', block))
        out[full] = {"refs": refs, "lib_map": lib_map,
                     "default_lib": {k: v for k, v in default.items() if v in refs}}
    return out


def unpacked_index():
    """release -> unpacked directory of 00's producer (named by tarball digest)."""
    out = {}
    for d in sorted(glob.glob(str(ROOT / "build" / "producer" / "unpacked" / "*"))):
        pj = os.path.join(d, "package.json")
        if not os.path.isfile(pj):
            continue
        try:
            m = json.loads(open(pj, encoding="utf-8").read())
        except (ValueError, UnicodeDecodeError):
            continue
        out.setdefault(f"{m.get('name')}@{m.get('version')}", d)
    return out


def build_tables(log=print):
    require()
    unpacked = unpacked_index()
    rels, no_files = {}, 0
    for rj in sorted(glob.glob(str(ROOT / "build" / "producer" / "out" / "*" / "release.json"))):
        rec = json.loads(open(rj).read())
        rid = rec["release"]
        base = os.path.dirname(rj)
        out = {"typed": bool(rec.get("typed")), "profiles": {}, "globals": False,
               "reference_libs": []}
        files = set()
        for pid in rec.get("profiles") or ():
            mp = os.path.join(base, f"{pid}.manifest.json")
            if not os.path.isfile(mp):
                continue
            m = json.loads(open(mp).read())
            g = m.get("globals") or {}
            if g.get("names") or g.get("augmentations") or \
                    "UMD global (export as namespace)" in (m.get("ambient") or ()):
                out["globals"] = True
            out["profiles"][pid] = {
                "entries": sorted([e.get("subpath"), e.get("mode"), e.get("file"), e.get("extension")]
                                  if isinstance(e, dict) else list(e) for e in m.get("entries") or ()
                                  if (e.get("file") if isinstance(e, dict) else e[2])),
                "labels": sorted({e[0] for e in m.get("edges") or ()}),
                # Specifiers the producer's own tree resolved to nothing or to an
                # ambient declaration (node builtins); an installed package can
                # take them over in a consumer's tree.
                "open_labels": sorted(set(m.get("unresolved_specs") or ())
                                      - {e[0] for e in m.get("edges") or ()})}
            files.update(m.get("files") or ())
        d = unpacked.get(rid)
        libs = set()
        if d is None and files:
            no_files += 1
        for f in sorted(files):
            p = os.path.join(d, f) if d else None
            if p and os.path.isfile(p):
                libs.update(REF_LIB.findall(open(p, encoding="utf-8", errors="replace").read()))
        out["reference_libs"] = sorted(libs)
        rels[rid] = out
    sizes = {"releases": common.zsave(OUT / "releases.json.zst", rels)}
    common.save_json(OUT / "toolchain.json", toolchain_table())
    log(f"ts tables: {len(rels)} releases ({no_files} without unpacked files)")
    return {"releases": len(rels), "no_unpacked_files": no_files, "bytes": sizes}


def baselines():
    res = sorted(glob.glob(str(ROOT / "results" / "*" / "summary.json")))
    if not res:
        return {}
    d = json.loads(open(res[-1]).read())
    out = {}
    for r in d["runs"]:
        w = r.get("work")
        if not w:
            continue
        out[r["run"]] = {"source": common.rel(res[-1]), "status": r.get("status"),
                         "baseline_cpu_s": w["declaration"]["base_cpu_s"],
                         "baseline_references_cpu_s": w["references"]["base_cpu_s"],
                         "context_establishment_cpu_s": w["context_establishment_cpu_s"],
                         "context_components": w.get("context_components")}
    return out


def build_clients_and_truth(log=print):
    base = baselines()
    cp = corpus()
    n = 0
    for p in cp["project"]:
        for c in p["config"]:
            facts = ROOT / "build" / "facts" / p["id"] / c["id"] / "units.json"
            if not facts.is_file():
                continue
            d = json.loads(facts.read_text())
            if not d.get("units"):
                continue
            cid = f"{p['id']}__{c['id']}"
            cdir = common.CLIENTS / "ts" / cid
            cdir.mkdir(parents=True, exist_ok=True)
            files = []
            for f in ("package.json", "package-lock.json", "tsconfig.json"):
                src = ROOT / "build" / "inputs" / p["id"] / f
                if src.is_file():
                    shutil.copyfile(src, cdir / f)
                    files.append(f)
            common.save_json(cdir / "request.json", {
                "typescript": c["typescript"], "options": c.get("options") or {},
                "roots": cp["roots"], "files": files})
            by_key = {u.get("key"): u for u in d["units"] if u.get("key")}
            units = []
            for u in d["units"]:
                if u.get("tool") != "tsdoc":
                    continue
                pkg = u.get("package") or {}
                ext = sorted([nm, (by_key[k].get("package") or {}).get("path")]
                             for nm, k in zip(u.get("extern_names") or [], u.get("externs") or [])
                             if k in by_key)
                units.append({"path": pkg.get("path"), "name": pkg.get("name"),
                              "version": pkg.get("version"), "kind": pkg.get("kind"),
                              "entries": sorted([e.get("subpath"), e.get("mode"), e.get("file"),
                                                 e.get("extension")] for e in u.get("entries") or ()
                                                if e.get("file")),
                              "externs": ext, "documented": bool(u.get("facts"))})
            _, resolution, modes = (d.get("target") or "//").split("/", 2)
            common.save_json(common.TRUTH / "ts" / f"{cid}.json", {
                "config": f"{p['id']}/{c['id']}", "typescript": d.get("typescript"),
                "resolution": resolution, "modes": modes, "lib_files": sorted(d.get("lib_files") or ()),
                "units": units, "baseline": base.get(f"{p['id']}/{c['id']}")})
            n += 1
    log(f"ts clients: {n} configurations")
    return n


def load_tables():
    return {"releases": common.zload(OUT / "releases.json.zst"),
            "toolchain": json.loads((OUT / "toolchain.json").read_text())}


def load_client(cdir):
    req = json.loads((cdir / "request.json").read_text())
    return {"request": req, "files": {f: (cdir / f).read_text() for f in req["files"]}}


def lock_sha(text):
    return hashlib.sha256(text.encode()).hexdigest()
