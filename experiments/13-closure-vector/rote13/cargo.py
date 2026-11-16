"""Rust lock-only context establishment: Cargo.lock + Cargo.toml + published tables.

The client computes its configuration (which releases are compiled, for which
platform, with which features, which `--extern` edges, which build-script
outputs) without running Cargo, rustc, build scripts or any dependency
tooling. It reads:

  - its own `Cargo.toml` and `Cargo.lock` (consumer files);
  - the published *release table*: per release, the registry index row
    (dependencies with kind, target, optional, default-features, features,
    rename; features and features2) plus three facts from the release's own
    published manifest (lib target name, proc-macro, has build script);
  - the published *toolchain table*: `rustc --print cfg` per triple;
  - the published *build-script output table*: outputs observed for
    (release, platform, features) in producer runs (`build-script-run-v1`
    outputs, keyed here without the compile key; a miss is counted).

Feature resolution follows Cargo's resolver 2 (decoupled host features,
no dev-dependencies for a doc/build of the root, weak `?/` and `dep:`
syntax, implicit optional-dependency features). It is a reimplementation; the
check against 00's recorded planner output is the measurement of whether it is
right.
"""

import re
import tomllib

HOST = "aarch64-apple-darwin"
CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"


# ------------------------------------------------------------------ cfg expressions

_TOK = re.compile(r'\s*(?:(\()|(\))|(,)|(=)|"((?:[^"\\]|\\.)*)"|([A-Za-z_][A-Za-z0-9_]*))')


def parse_cfg(text):
    """Parse a cfg predicate (without the outer `cfg(...)`) into a tuple tree."""
    toks, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = _TOK.match(text, pos)
        if not m or m.end() == pos:
            raise ValueError(f"bad cfg {text!r}")
        pos = m.end()
        lp, rp, comma, eq, s, ident = m.groups()
        toks.append(("(" if lp else ")" if rp else "," if comma else "=" if eq else
                     ("s", s) if s is not None else ("i", ident)))
    i = 0

    def pred():
        nonlocal i
        t = toks[i]
        if not (isinstance(t, tuple) and t[0] == "i"):
            raise ValueError(f"bad cfg {text!r}")
        i += 1
        name = t[1]
        if i < len(toks) and toks[i] == "(" and name in ("all", "any", "not"):
            i += 1
            args = []
            while toks[i] != ")":
                args.append(pred())
                if toks[i] == ",":
                    i += 1
            i += 1
            if name == "not" and len(args) != 1:
                raise ValueError(f"bad not() in {text!r}")
            return (name, args)
        if i < len(toks) and toks[i] == "=":
            i += 1
            v = toks[i]
            i += 1
            return ("kv", name, v[1])
        return ("name", name)

    tree = pred()
    if i != len(toks):
        raise ValueError(f"trailing tokens in cfg {text!r}")
    return tree


def eval_cfg(tree, cfgset):
    kind = tree[0]
    if kind == "all":
        return all(eval_cfg(t, cfgset) for t in tree[1])
    if kind == "any":
        return any(eval_cfg(t, cfgset) for t in tree[1])
    if kind == "not":
        return not eval_cfg(tree[1][0], cfgset)
    if kind == "kv":
        return (tree[1], tree[2]) in cfgset
    return (tree[1], None) in cfgset


def cfg_set(lines):
    """`rustc --print cfg` lines -> {(key, value-or-None)}."""
    out = set()
    for line in lines:
        k, eq, v = line.partition("=")
        out.add((k, v.strip('"') if eq else None))
    return out


def platform_matches(target_spec, triple, cfgset, cache=None):
    if not target_spec:
        return True
    if target_spec.startswith("cfg(") and target_spec.endswith(")"):
        key = target_spec
        if cache is not None and key in cache:
            tree = cache[key]
        else:
            tree = parse_cfg(target_spec[4:-1])
            if cache is not None:
                cache[key] = tree
        return eval_cfg(tree, cfgset)
    return target_spec == triple


# ------------------------------------------------------------------ semver requirements

def _ver(v):
    core = v.split("+", 1)[0]
    core, _, pre = core.partition("-")
    parts = [int(x) for x in core.split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3]), pre


def _cmp_ok(op, req, ver):
    rparts = req.split(".")
    if rparts[-1] in ("*", "x", "X"):
        rparts = rparts[:-1]
        op = op or "="
        if op != "=":
            raise ValueError(req)
    n = len(rparts)
    r = tuple(int(x) for x in rparts) + (0,) * (3 - n)
    v, _ = _ver(ver)
    if op in ("", "^"):
        if v < r:
            return False
        if r[0] > 0 or n == 1:
            return v[0] == r[0]
        if r[1] > 0 or n == 2:
            return v[:2] == r[:2]
        return v == r
    if op == "~":
        if v < r:
            return False
        return v[:1] == r[:1] if n == 1 else v[:2] == r[:2]
    if op == "=":
        return v[:n] == r[:n]
    if op == ">=":
        return v >= r
    if op == ">":
        return v > r if n == 3 else v[:n] > r[:n]
    if op == "<":
        return v < r
    if op == "<=":
        return v <= r if n == 3 else v[:n] <= r[:n]
    raise ValueError(op)


def req_matches(req, version):
    req = (req or "*").strip()
    if req == "*":
        return True
    for clause in req.split(","):
        clause = clause.strip()
        m = re.match(r"^(\^|~|=|>=|<=|>|<)?\s*v?([0-9][0-9A-Za-z.*\-+]*)$", clause)
        if not m:
            raise ValueError(f"unsupported requirement {req!r}")
        op, rv = m.group(1) or "", m.group(2).split("-", 1)[0].split("+", 1)[0]
        if not _cmp_ok(op, rv, version):
            return False
    return True


# ------------------------------------------------------------------ inputs

def parse_lock(text):
    """Cargo.lock -> (packages {(name, version): entry}, root candidates)."""
    lock = tomllib.loads(text)
    pkgs = {}
    for p in lock.get("package", []):
        deps = []
        for d in p.get("dependencies", []):
            parts = d.split(" ")
            deps.append((parts[0], parts[1] if len(parts) > 1 else None))
        pkgs[(p["name"], p["version"])] = {"source": p.get("source"), "checksum": p.get("checksum"),
                                            "deps": deps}
    return lock.get("version"), pkgs


def manifest_deps(manifest):
    """Index-style dependency rows from a Cargo.toml (the consumer's own)."""
    out = []

    def add(table, kind, target):
        for name, spec in (table or {}).items():
            if isinstance(spec, str):
                spec = {"version": spec}
            pkg = spec.get("package")
            out.append({"name": name, "package": pkg, "req": spec.get("version", "*"),
                        "features": list(spec.get("features", [])),
                        "optional": bool(spec.get("optional", False)),
                        "default_features": spec.get("default-features",
                                                     spec.get("default_features", True)),
                        "target": target, "kind": kind,
                        "registry_dep": "path" not in spec and "git" not in spec})

    for key, kind in (("dependencies", "normal"), ("build-dependencies", "build"),
                      ("build_dependencies", "build"), ("dev-dependencies", "dev"),
                      ("dev_dependencies", "dev")):
        add(manifest.get(key), kind, None)
    for tgt, t in (manifest.get("target") or {}).items():
        for key, kind in (("dependencies", "normal"), ("build-dependencies", "build"),
                          ("build_dependencies", "build"), ("dev-dependencies", "dev"),
                          ("dev_dependencies", "dev")):
            add(t.get(key), kind, tgt)
    return out


def manifest_facts(manifest, has_build_rs):
    """lib target name, proc-macro, build script, from a release's Cargo.toml."""
    pkg = manifest.get("package") or {}
    lib = manifest.get("lib") or {}
    build = pkg.get("build")
    if build is False:
        has_build = False
    elif isinstance(build, str):
        has_build = True
    else:
        has_build = bool(has_build_rs)
    return {"lib_name": lib.get("name") or pkg.get("name", "").replace("-", "_"),
            "proc_macro": bool(lib.get("proc-macro", lib.get("proc_macro", False))),
            "build_script": has_build, "links": pkg.get("links")}


def index_row_to_release(row, facts):
    feats = dict(row.get("features") or {})
    feats.update(row.get("features2") or {})
    deps = []
    for d in row.get("deps") or ():
        deps.append({"name": d["name"], "package": d.get("package"), "req": d.get("req", "*"),
                     "features": list(d.get("features") or []),
                     "optional": bool(d.get("optional")),
                     "default_features": d.get("default_features", True),
                     "target": d.get("target"), "kind": d.get("kind") or "normal"})
    return {"deps": deps, "features": feats, **facts}


# ------------------------------------------------------------------ resolver

class Unresolvable(Exception):
    pass


class Resolver:
    """Cargo resolver-2 feature unification over a lockfile and release rows.

    `releases[(name, version)]` -> {deps, features, lib_name, proc_macro,
    build_script}. The root is given as its own row. State is per
    (package, for_host).
    """

    def __init__(self, lock_pkgs, releases, root, root_row, target, cfgs, resolver="2"):
        self.v1 = resolver == "1"
        self.lock = lock_pkgs
        self.rel = dict(releases)
        self.rel[root] = root_row
        self.root = root
        self.target = target
        self.cfgsets = {t: cfg_set(c) for t, c in cfgs.items()}
        self.cfg_cache = {}
        self.features = {}     # (pkg, h) -> set
        self.active = {}       # (pkg, h) -> {dep index -> (child, child_h)}
        self.weak = {}         # (pkg, h, dep name) -> set of features
        self.seen = set()
        self.missing = set()   # releases with no published row
        self.dep_cache = {}
        self.implicit = {}

    # -- tables
    def row(self, pkg):
        r = self.rel.get(pkg)
        if r is None:
            self.missing.add(pkg)
            raise Unresolvable(f"no release row for {pkg[0]}@{pkg[1]}")
        return r

    def platform(self, h):
        return HOST if h else self.target

    def deps(self, pkg, h):
        """Non-dev dependency rows of pkg that apply on its platform, with index.

        Build-dependencies count only when the package has a build script.
        Resolver 1 (`self.v1`) propagates features over every platform's
        dependencies and over the root's dev-dependencies (Cargo's v1
        unification); compiled units are still platform-filtered (`unit_deps`).
        """
        key = (pkg, h)
        if key in self.dep_cache:
            return self.dep_cache[key]
        r = self.row(pkg)
        plat = self.platform(h)
        out = []
        for i, d in enumerate(r["deps"]):
            if d["kind"] == "dev" and not (self.v1 and pkg == self.root):
                continue
            if d["kind"] == "build" and not r["build_script"]:
                continue
            if not self.v1 and not platform_matches(d["target"], plat, self.cfgsets[plat],
                                                    self.cfg_cache):
                continue
            out.append((i, d))
        self.dep_cache[key] = out
        return out

    def unit_deps(self, pkg, h):
        r = self.row(pkg)
        plat = self.platform(h)
        for i, d in enumerate(r["deps"]):
            if d["kind"] == "dev" or (d["kind"] == "build" and not r["build_script"]):
                continue
            if platform_matches(d["target"], plat, self.cfgsets[plat], self.cfg_cache):
                yield i, d

    def implicit_features(self, pkg):
        if pkg not in self.implicit:
            r = self.row(pkg)
            explicit = {v[4:] for vals in r["features"].values() for v in vals
                        if v.startswith("dep:")}
            self.implicit[pkg] = {d["name"] for d in r["deps"]
                                  if d["optional"] and d["name"] not in explicit
                                  and d["kind"] != "dev"}
        return self.implicit[pkg]

    def locked_child(self, pkg, d):
        pname = d["package"] or d["name"]
        cands = [(n, v) for n, v in self.lock[pkg]["deps"] if n == pname]
        if not cands:
            raise Unresolvable(f"{pkg[0]}@{pkg[1]}: {pname} not in lock entry")
        resolved = []
        for n, v in cands:
            if v is None:
                vs = [k[1] for k in self.lock if k[0] == n]
                if len(vs) != 1:
                    raise Unresolvable(f"ambiguous unversioned lock dependency {n}")
                v = vs[0]
            resolved.append((n, v))
        if len(resolved) == 1:
            return resolved[0]
        ok = [c for c in resolved if req_matches(d["req"], c[1])]
        if len(ok) != 1:
            raise Unresolvable(f"{pkg[0]}@{pkg[1]}: {pname} matches {len(ok)} locked versions")
        return ok[0]

    def child_host(self, h, d, child):
        if self.v1:
            return False  # one feature set per package
        return h or d["kind"] == "build" or self.row(child)["proc_macro"]

    # -- activation
    def activate(self, pkg, h):
        if (pkg, h) in self.seen:
            return
        self.seen.add((pkg, h))
        self.features.setdefault((pkg, h), set())
        self.active.setdefault((pkg, h), {})
        for i, d in self.deps(pkg, h):
            if not d["optional"]:
                self.activate_dep(pkg, h, i, d)

    def activate_dep(self, pkg, h, i, d):
        child = self.locked_child(pkg, d)
        ch = self.child_host(h, d, child)
        first = i not in self.active[(pkg, h)]
        self.active[(pkg, h)][i] = (child, ch)
        self.activate(child, ch)
        if first:
            if d["default_features"]:
                self.enable_feature(child, ch, "default", soft=True)
            for f in d["features"]:
                self.enable_fv(child, ch, f)
            for f in sorted(self.weak.pop((pkg, h, d["name"]), ())):
                self.enable_fv(child, ch, f)

    def activate_named(self, pkg, h, name):
        for i, d in self.deps(pkg, h):
            if d["name"] == name:
                self.activate_dep(pkg, h, i, d)

    def enable_fv(self, pkg, h, fv):
        if fv.startswith("dep:"):
            self.activate_named(pkg, h, fv[4:])
            return
        if "/" in fv:
            dname, feat = fv.split("/", 1)
            weak = dname.endswith("?")
            dname = dname.rstrip("?")
            entries = [(i, d) for i, d in self.deps(pkg, h) if d["name"] == dname]
            if not weak:
                if entries and dname in self.implicit_features(pkg):
                    self.enable_feature(pkg, h, dname)
                for i, d in entries:
                    self.activate_dep(pkg, h, i, d)
            hit = False
            for i, d in entries:
                if i in self.active[(pkg, h)]:
                    child, ch = self.active[(pkg, h)][i]
                    self.enable_fv(child, ch, feat)
                    hit = True
            if weak and not hit:
                self.weak.setdefault((pkg, h, dname), set()).add(feat)
            return
        self.enable_feature(pkg, h, fv)

    def enable_feature(self, pkg, h, f, soft=False):
        cur = self.features.setdefault((pkg, h), set())
        if f in cur:
            return
        r = self.row(pkg)
        if f in r["features"]:
            cur.add(f)
            for v in r["features"][f]:
                self.enable_fv(pkg, h, v)
        elif f in self.implicit_features(pkg):
            cur.add(f)
            self.activate_named(pkg, h, f)
        elif not soft:
            raise Unresolvable(f"{pkg[0]}@{pkg[1]} has no feature {f!r}")

    def resolve(self, features, no_default):
        self.activate(self.root, False)
        if not no_default:
            self.enable_feature(self.root, False, "default", soft=True)
        for f in features:
            self.enable_fv(self.root, False, f)
        return self.units()

    def units(self):
        """Compiled lib units: (package, for_host) reachable over platform-filtered edges."""
        if not self.v1:
            nodes = {k: self.active[k] for k in self.features}
        else:
            nodes = {}
            stack = [(self.root, False)]
            while stack:
                pkg, h = stack.pop()
                if (pkg, h) in nodes:
                    continue
                act = self.active.get((pkg, False), {})
                edges = {}
                for i, d in self.unit_deps(pkg, h):
                    if i not in act:
                        continue  # optional and never activated
                    child = act[i][0]
                    ch = h or d["kind"] == "build" or self.row(child)["proc_macro"]
                    edges[i] = (child, ch)
                    stack.append((child, ch))
                nodes[(pkg, h)] = edges
        out = []
        for (pkg, h), edges in sorted(nodes.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            if pkg == self.root:
                continue
            r = self.row(pkg)
            feats = self.features.get((pkg, False) if self.v1 else (pkg, h), set())
            externs, slots = [], []
            for i, (child, ch) in sorted(edges.items()):
                d = self.rel[pkg]["deps"][i]
                if d["kind"] != "normal":
                    continue
                name = d["name"].replace("-", "_") if d["package"] else self.row(child)["lib_name"]
                externs.append([name, f"{child[0]}@{child[1]}"])
                slots.append([name, unit_id(child, self.platform(ch), ch)])
            build_deps = sorted({f"{c[0]}@{c[1]}" for i, (c, _) in edges.items()
                                 if self.rel[pkg]["deps"][i]["kind"] == "build"})
            out.append({"id": unit_id(pkg, self.platform(h), h), "lib_name": r["lib_name"],
                        "slots": sorted(set(map(tuple, slots))),
                        "release": f"{pkg[0]}@{pkg[1]}", "name": pkg[0], "version": pkg[1],
                        "platform": self.platform(h), "for_host": h,
                        "features": sorted(feats), "externs": sorted(set(map(tuple, externs))),
                        "proc_macro": r["proc_macro"], "build_script": r["build_script"],
                        "build_deps": build_deps, "unknown_manifest": bool(r.get("unknown")),
                        "checksum": self.lock[pkg]["checksum"]})
        self.unit_nodes = nodes
        return out

    def root_externs(self):
        """(name, unit id) of the root's normal dependencies (its own --extern edges)."""
        out = set()
        for i, (child, ch) in self.unit_nodes[(self.root, False)].items():
            d = self.rel[self.root]["deps"][i]
            if d["kind"] == "normal":
                out.add((d["name"].replace("-", "_") if d["package"] else
                         self.row(child)["lib_name"], unit_id(child, self.platform(ch), ch)))
        return sorted(out)


def establish(client, tables):
    """Lock-only configuration of one Rust client.

    `client`: {"lock": Cargo.lock text, "manifest": Cargo.toml text, "target",
    "features", "no_default_features"}. `tables`: {"releases", "cfgs",
    "build_outputs"}. Returns the configuration and counters; never raises for
    a missing table row (it is counted).
    """
    version, pkgs = parse_lock(client["lock"])
    manifest = tomllib.loads(client["manifest"])
    pk = manifest["package"]
    root = (pk["name"], pk["version"])
    if root not in pkgs:
        raise Unresolvable("root package not in Cargo.lock")
    root_row = {"deps": manifest_deps(manifest), "features": dict(manifest.get("features") or {}),
                "lib_name": pk["name"].replace("-", "_"), "proc_macro": False,
                "build_script": True, "links": None}
    releases = {}
    rows_used = 0
    for key, e in pkgs.items():
        if key == root:
            continue
        if e["source"] != CRATES_IO:
            continue
        r = tables["releases"].get(f"{key[0]}@{key[1]}")
        if r is not None:
            releases[key] = r
            rows_used += 1
    target = client["target"]
    resolver = str(pk.get("resolver") or (manifest.get("workspace") or {}).get("resolver") or
                   ("2" if str(pk.get("edition", "2015")) >= "2021" else "1"))
    res = Resolver(pkgs, releases, root, root_row, target,
                   {t: tables["cfgs"][t] for t in {target, HOST}}, resolver)
    units = res.resolve(client.get("features") or [], client.get("no_default_features", False))
    bo = tables["build_outputs"]
    hits = misses = 0
    for u in units:
        if not u["build_script"]:
            u["build_outputs"] = None
            continue
        rec = bo.get(build_output_key(u["release"], u["platform"], u["features"]))
        if rec is None:
            u["build_outputs"] = "miss"
            misses += 1
        else:
            u["build_outputs"] = rec
            hits += 1
    return {"lock_version": version, "root": f"{root[0]}@{root[1]}", "target": target,
            "resolver": resolver,
            "units": units, "root_externs": res.root_externs(),
            "counts": {"lock_packages": len(pkgs), "release_rows": rows_used,
                       "units": len(units), "build_script_units": hits + misses,
                       "build_output_hits": hits, "build_output_misses": misses}}


def unit_id(pkg, platform, host):
    return f"{pkg[0]}@{pkg[1]}|{platform}|{'host' if host else 'target'}"


def build_output_key(release, platform, features):
    return f"{release}|{platform}|{','.join(sorted(features))}"
