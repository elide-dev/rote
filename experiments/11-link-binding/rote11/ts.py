"""TypeScript (npm): intrinsic shards, dependency slots, ambient slots, global merge tables.

Producer side (`build`), from experiment 00's producer-backfill store
(`00-useful-coverage/ts/build/producer/out/`):

* **Intrinsic shard** per release: facts of every producer profile (TypeScript
  {5.9, 6.0} x {NodeNext, Bundler}) stored once per distinct symbolic value
  with the profiles it occurs under. Condition class: TypeScript version,
  resolution family and the release's entry resolution (subpath, mode, file).
* **Symbolic targets.** A merged target (`a & b`) whose every declaration is a
  global (a lib file, or a global-environment release's script or `declare
  global` declaration) becomes the **ambient slot** `@global:<chain>`. Other
  components name releases by import slot `name@*`, bound through the edge
  path the producer's manifest records (`module:x`, `<env>`, ...).
* **Interface table**: a release's exports (route witness for dependency
  targets) and its manifest's entries and augmentations.
* **Global merge tables** keyed (TypeScript version, lib files, global
  environment releases), built registry-side by `ts_globals.cjs` over the lib
  files and environment releases only.

Client side (`bind`): class lookup, slot binding along the consumer's own
resolution edges, ambient slots rendered from the merge table for its key,
dependency witnesses, augmentation check. Table lookups only.
"""

import glob
import json
import os
import re
import subprocess
from collections import Counter
from urllib.parse import unquote

from . import common

NAME = "ts"
ROOT = common.EXP00 / "ts" / "build"
TOOLS = common.EXP00 / "ts" / "tools"
OUT = common.BUILD / "ts"
SHARDS = OUT / "shards"
CLIENTS = OUT / "clients"
MERGE = OUT / "merge"
MAKE = "make -C experiments/00-useful-coverage/ts build run"
HEX = re.compile(r"\b[0-9a-f]{64}\b")
RELEASE = re.compile(r"^((?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*)@(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$")
NODE_PIN = "24.22.1"  # experiments/00-useful-coverage/ts/mise.toml
GLOBAL_AMBIENT = ("declare global", "script declaration file (globals)",
                  "UMD global (export as namespace)")


def require():
    common.require([ROOT / "facts", ROOT / "producer" / "out", TOOLS / "node_modules"], MAKE)


def split_release(rid):
    m = RELEASE.match(rid)
    return (m[1], m[2]) if m else (rid, "")


def family(resolution):
    return "nodenext" if resolution.lower() in ("node16", "nodenext") else "bundler"


def norm_entries(entries):
    return sorted([e["subpath"], e["mode"], e["file"], e["extension"]] if isinstance(e, dict)
                  else list(e) for e in entries or ())


def global_chain(component, global_owners):
    """The global chain a declaration target names, or None if it is not a global."""
    owner, _, rest = component.partition("|")
    file, _, chain = rest.partition("::")
    if not chain or rest.startswith("src:"):
        return None
    if owner == "toolchain":
        return chain
    if owner not in global_owners:
        return None
    if "global." in chain:
        return chain.rsplit("global.", 1)[1] or None
    return chain if (owner, file) in global_owners[owner] else None


def published_globals(rid):
    """(contributes globals, augmentation specifiers) from a release's published manifests."""
    p = SHARDS / f"{safe(rid)}.json.zst"
    if not p.is_file():
        return None
    sh = common.zload(p)
    contributes = any(v.get("global_names") or v.get("umd") for v in sh["profiles"].values())
    augs = sorted({a[0] for v in sh["profiles"].values() for a in v["augmentations"]})
    return contributes, augs


def merge_order(target):
    """00 joins a merged symbol's declarations in program order; compare them sorted."""
    if " & " in target:
        return " & ".join(sorted(target.split(" & ")))
    return target


def candidate_chain(component):
    """The global chain a declaration would have if it is a global (checked at bind time)."""
    owner, _, rest = component.partition("|")
    file, _, chain = rest.partition("::")
    if not chain or rest.startswith("src:"):
        return None
    if owner == "toolchain" or "global." not in chain:
        return chain
    return chain.rsplit("global.", 1)[1] or None


def _slot(component):
    owner, sep, rest = component.partition("|")
    m = RELEASE.match(owner)
    return f"{m[1]}@*{sep}{rest}" if m else component


def symbolic(target, self_name, global_owners):
    """Slot form of a target; a candidate global becomes `@global:<chain>|<slotted target>`.

    Whether a non-lib declaration is part of the global merge (a script-file
    global or `declare global`) or a module-local declaration of the same name
    is decided at bind time against the merge table, never here.
    """
    target = merge_order(target)
    comps = target.split(" & ")
    has_lib = any(c.startswith("toolchain|") for c in comps)
    env = any(global_chain(c, global_owners) for c in comps if not c.startswith("toolchain|"))
    if has_lib or env:
        chains = {candidate_chain(c) for c in comps}
        if None not in chains and len(chains) == 1:
            return "@global:" + chains.pop() + "|" + " & ".join(_slot(c) for c in comps)
        return "@mixed:" + target  # a global merged with a non-global declaration
    return " & ".join(_slot(c) for c in comps)


def _walk_targets(value, fn):
    """Apply `fn` to every target in a fact: `target` fields and declaration `links`."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k == "target" and isinstance(v, str):
                out[k] = fn(v)
            elif k == "links" and isinstance(v, list):
                out[k] = [[x[0], fn(x[1])] if isinstance(x, list) and len(x) == 2
                          and isinstance(x[1], str) else x for x in v]
            elif k == "references" and isinstance(v, list):
                out[k] = [_walk_targets(x, fn) for x in v]
            elif isinstance(v, (dict, list)) and k in ("declarations", "exports",
                                                         "unresolved_exports") or \
                    isinstance(v, dict):
                out[k] = _walk_targets(v, fn)
            else:
                out[k] = v
        return out
    if isinstance(value, list):
        return [_walk_targets(v, fn) for v in value]
    return value


# ------------------------------------------------------------------ producer build

def build_release(rel_json):
    rec = json.loads(open(rel_json).read())
    if rec.get("status") != "produced":
        return None
    base = os.path.dirname(rel_json)
    rid = rec["release"]
    name, _ = split_release(rid)
    shard = {"release": rid, "profiles": {}, "declarations": {}, "exports": {},
             "unresolved_exports": {}, "references": {}}
    for pid in rec.get("profiles") or ():
        mpath, fpath = os.path.join(base, f"{pid}.manifest.json"), \
            os.path.join(base, f"{pid}.json.zst")
        if not (os.path.isfile(mpath) and os.path.isfile(fpath)):
            continue
        m = json.loads(open(mpath).read())
        facts = common.zload(fpath)
        global_owners = {}
        for gname, sites in (m.get("global_sites") or {}).items():
            for s in sites:
                if s.startswith("lib:"):
                    continue
                ident, _, file = s.partition(":")
                global_owners.setdefault(ident, set()).add((ident, file))
        for ident in m.get("env") or ():
            global_owners.setdefault(ident, set())
        # The release's own global declarations (script-file globals, declare global).
        for gname, file in (m.get("globals") or {}).get("names") or ():
            global_owners.setdefault(rid, set()).add((rid, file))
        fn = lambda t: symbolic(t, name, global_owners)  # noqa: E731
        shard["profiles"][pid] = {
            "typescript": (m.get("key_material") or {}).get("profile", {}).get("typescript"),
            "family": family(m.get("module_resolution") or pid.split("-")[1]),
            "entries": norm_entries(m.get("entries")),
            "bindings": m.get("bindings") or {},
            "labels": sorted({e[0] for e in m.get("edges") or ()}),
            "unresolved_specs": m.get("unresolved_specs") or [],
            "augment_sites": {k: sorted(v) for k, v in (m.get("augment_sites") or {}).items()},
            "augmentations": (m.get("globals") or {}).get("augmentations") or [],
            "aug_decls": _aug_decls(facts, (m.get("globals") or {}).get("augmentations") or []),
            "global_names": len((m.get("globals") or {}).get("names") or ()),
            "umd": "UMD global (export as namespace)" in (m.get("ambient") or ()),
            "env": m.get("env") or []}
        # Interface table: a signature-level digest per declaration (symbolic targets).
        shard["profiles"][pid]["iface_items"] = {
            key: common.digest({k: _walk_targets(fact, fn).get(k)
                                for k in ("kind", "signature", "attrs", "deprecation", "links")})
            for key, fact in (facts.get("declarations") or {}).items()}
        for part in ("declarations", "exports"):
            for key, fact in (facts.get(part) or {}).items():
                _merge(shard[part], key, common.canonical(_walk_targets(fact, fn)), pid)
        unr = sorted(common.canonical(_walk_targets(u, fn))
                     for u in facts.get("unresolved_exports") or ())
        _merge(shard["unresolved_exports"], "*", unr, pid)
        sites = {}
        for r in facts.get("references") or ():
            sites.setdefault(common.site_of(r), []).append(fn(r["target"]))
        for site, targets in sites.items():
            _merge(shard["references"], site, sorted(targets), pid)
    if not shard["profiles"]:
        return None
    for part in common.PARTS:
        shard[part] = {k: [[v, sorted(p)] for v, p in vals] for k, vals in shard[part].items()}
    size = common.zsave(SHARDS / f"{safe(rid)}.json.zst", shard)
    return rid, size


def _aug_decls(facts, augmentations):
    """Augmentation edges a release publishes: {module: [[file, chain inside it]]}."""
    out = {}
    for spec, file_ in augmentations:
        out.setdefault(spec, set()).add((file_, ""))  # the `declare module` block itself
        prefix = json.dumps(spec) + "."
        for key in (facts.get("declarations") or {}):
            path = key.rpartition("|")[0]
            file, _, chain = path.partition("::")
            if chain.startswith(prefix):
                out.setdefault(spec, set()).add((file, chain[len(prefix):]))
    return {k: sorted(map(list, v)) for k, v in out.items()}


def _bare(spec):
    return spec[len("node:"):] if spec.startswith("node:") else spec


def safe(rid):
    return rid.replace("/", "%2f")


def _merge(table, key, value, pid):
    vals = table.setdefault(key, [])
    for v in vals:
        if v[0] == value:
            v[1].add(pid)
            return
    vals.append((value, {pid}))


def build_clients():
    keys = {}
    n = 0
    for f in sorted(glob.glob(str(ROOT / "facts" / "*" / "*" / "units.json"))):
        d = json.loads(open(f).read())
        _, resolution, modes = (d.get("target") or "//").split("/", 2)
        units = []
        for r in d["units"]:
            if r.get("tool") != "tsdoc" or not r.get("key"):
                continue
            pkg = r.get("package") or {}
            units.append({"key": r["key"], "name": pkg.get("name"), "version": pkg.get("version"),
                          "kind": pkg.get("kind"), "path": pkg.get("path"),
                          "entries": norm_entries(r.get("entries")),
                          "externs": r.get("externs") or [],
                          "extern_names": r.get("extern_names") or [],
                          "ambient": r.get("ambient") or [],  # dropped below
                          "documented": bool(r.get("facts"))})
        # The global environment from published manifests only: every program
        # release whose producer manifest declares globals (00's `ambient` field
        # comes from scanning dependency files and is not used by the client).
        env_units, unknown = [], []
        for u in units:
            if u["kind"] != "registry":
                continue
            pub = published_globals(f"{u['name']}@{u['version']}")
            if pub is None:
                unknown.append(f"{u['name']}@{u['version']}")
            elif pub[0] or pub[1]:
                env_units.append(u)  # declares globals or augments a module
        for u in units:
            u.pop("ambient", None)
        contributors = sorted(f"{u['name']}@{u['version']}" for u in env_units)
        key = {"typescript": d.get("typescript"), "lib": sorted(d.get("lib_files") or ()),
               "env": contributors}
        kd = common.digest(key)
        keys.setdefault(kd, {"key": key, "project": d["project"],
                             "contributors": [{"identity": f"{u['name']}@{u['version']}",
                                               "path": u["path"],
                                               "entries": sorted({e[2] for e in u["entries"]})}
                                              for u in env_units]})
        client = {"config": f"{d['project']}/{d['config']}", "typescript": d.get("typescript"),
                  "resolution": resolution, "modes": modes, "merge_key": kd, "units": units,
                  "env": contributors, "unpublished": unknown}
        common.zsave(CLIENTS / f"{d['project']}__{d['config']}.json.zst", client)
        n += 1
    return n, keys


def node_bin():
    try:
        home = subprocess.run(["mise", "where", f"node@{NODE_PIN}"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit(f"ts merge tables need node {NODE_PIN}: run `mise install` in "
                         "experiments/00-useful-coverage/ts")
    return os.path.join(home, "bin", "node")


def tool_env():
    env = {k: v for k, v in os.environ.items()
           if k in {"PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG"}
           or k.startswith("LC_")}
    home = OUT / "home"
    home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home)
    return env


def build_merge_tables(keys, log=print):
    """One table per (TypeScript version, lib files, environment releases) key."""
    node = node_bin()
    stats = []
    for kd, spec in sorted(keys.items()):
        key = spec["key"]
        proj = ROOT / "projects" / spec["project"]
        req = {"tools": str(TOOLS), "typescript": ".".join(key["typescript"].split(".")[:2]),
               "lib_files": key["lib"], "probe_dir": str(OUT / "probe"),
               "contributors": [{"identity": c["identity"], "dir": str(proj / c["path"]),
                                 "entries": c["entries"]} for c in spec["contributors"]],
               "out": str(MERGE / f"{kd}.raw.json")}
        MERGE.mkdir(parents=True, exist_ok=True)
        (OUT / "probe").mkdir(parents=True, exist_ok=True)
        rp = MERGE / f"{kd}.request.json"
        rp.write_text(json.dumps(req))
        p = subprocess.run([node, str(common.HERE / "rote11" / "ts_globals.cjs"), str(rp)],
                           env=tool_env(), capture_output=True, text=True)
        if p.returncode:
            raise SystemExit(f"ts merge table {kd} failed:\n{p.stderr[-2000:]}")
        raw = json.loads((MERGE / f"{kd}.raw.json").read_text())
        table = {k: [" & ".join(v), raw["kinds"].get(k)] if v else None
                 for k, v in raw["table"].items()}
        size = common.zsave(MERGE / f"{kd}.json.zst", {"key": key, "table": table}, level=19)
        (MERGE / f"{kd}.raw.json").unlink()
        rp.unlink()
        stats.append({"key": kd, "typescript": key["typescript"], "lib_files": len(key["lib"]),
                      "env": key["env"], "names": len(table), "cpu_s": raw["cpu_s"],
                      "bytes": size})
        log(f"ts merge table {kd}: {len(table)} global chains, {raw['cpu_s']:.1f} CPU-s")
    return stats


def build(workers, log=print):
    require()
    rels = sorted(glob.glob(str(ROOT / "producer" / "out" / "*" / "release.json")))
    sizes = {}
    for i, rel in enumerate(rels, 1):
        got = build_release(rel)
        if got:
            sizes[got[0]] = got[1]
        if i % 100 == 0:
            log(f"ts shards {i}/{len(rels)}")
    n, keys = build_clients()
    merge = build_merge_tables(keys, log)
    return {"shards": len(sizes), "shard_bytes": sum(sizes.values()), "clients": n,
            "merge_tables": len(merge), "merge_cpu_s": sum(m["cpu_s"] for m in merge),
            "merge_bytes": sum(m["bytes"] for m in merge), "merge": merge}


def client_files():
    return sorted(CLIENTS.glob("*.json.zst"))


# ------------------------------------------------------------------ client: binder

class Binder:
    def __init__(self, client):
        self.client = client
        self.by_key = {u["key"]: u for u in client["units"]}
        self.merge = common.zload(MERGE / f"{client['merge_key']}.json.zst")["table"]
        self.shards = {}
        self.results = {}
        self.ts = ".".join(client["typescript"].split(".")[:2])
        self.family = family(client["resolution"])
        envset = set(client["env"])
        self.env = {u["name"]: u for u in client["units"]
                    if f"{u['name']}@{u['version']}" in envset}
        # Module augmentations in the consumer's program, from each augmenting
        # release's published manifest: package or ambient module -> augmenters.
        self.names = {u["name"] for u in client["units"]}
        self.aug_pkg, self.aug_mod, self.aug_unknown = {}, {}, False
        self.aug_index = {}  # (module, chain) -> augmenting declaration targets
        self.pkg_aug_index = {}  # (package specifier, chain) -> augmenting declaration targets
        self.entries = {u["name"]: u["entries"] for u in client["units"]}
        for u in client["units"]:
            if u["kind"] != "registry":
                continue
            sh = self.shard(f"{u['name']}@{u['version']}")
            if sh is None:
                continue  # listed in client["unpublished"]; see bind_unit
            ident = f"{u['name']}@{u['version']}"
            augs = set()
            for p in sh["profiles"].values():
                augs.update(a[0] for a in p["augmentations"])
            for spec in augs:
                ident = f"{u['name']}@{u['version']}"
                if _package_of(spec) in self.names:
                    self.aug_pkg.setdefault(_package_of(spec), set()).add(ident)
                else:
                    self.aug_mod.setdefault(spec, set()).add(ident)
            for p in sh["profiles"].values():
                for spec, decls in (p.get("aug_decls") or {}).items():
                    if _package_of(spec) in self.names:
                        for file, chain in decls:
                            if chain:
                                self.pkg_aug_index.setdefault((spec, chain), set()).add(
                                    f"{ident}|{file}::{json.dumps(spec)}.{chain}")
                        continue
                    for file, chain in decls:
                        self.aug_index.setdefault((spec, chain), set()).add(
                            f"{ident}|{file}::{json.dumps(spec)}" + (f".{chain}" if chain else ""))

    def shard(self, rid):
        if rid not in self.shards:
            p = SHARDS / f"{safe(rid)}.json.zst"
            self.shards[rid] = common.zload(p) if p.is_file() else None
        return self.shards[rid]

    def units(self):
        return [u for u in self.client["units"] if u["documented"] and u["kind"] == "registry"]

    def bind_all(self):
        return {u["key"]: self.bind_unit(u) for u in self.units()}

    def identity_of(self, u, path):
        """Follow a producer edge path (labels) from unit `u` in the consumer's graph."""
        cur = u
        for label in path:
            if label == "<env>":
                return None  # resolved by package name against the environment
            names = cur["extern_names"]
            if label not in names:
                return None
            nxt = self.by_key.get(cur["externs"][names.index(label)])
            if nxt is None:
                return None
            cur = nxt
        return f"{cur['name']}@{cur['version']}"

    def bind_unit(self, u):
        if u["key"] in self.results:
            return self.results[u["key"]]
        rid = f"{u['name']}@{u['version']}"
        res = {"release": rid, "parts": {}, "unit_cause": None, "profile": None, "extra": {}}
        self.results[u["key"]] = res
        sh = self.shard(rid)
        if sh is None:
            res["unit_cause"] = "release not produced"
            return res
        pid = f"ts{self.ts}-{self.family}"
        prof = sh["profiles"].get(pid)
        if prof is None:
            res["unit_cause"] = "condition class not produced (TypeScript version/resolution)"
            return res
        if prof["entries"] != u["entries"]:
            res["unit_cause"] = "condition class not produced (entry resolution differs)"
            return res
        if set(u["extern_names"]) & set(prof["unresolved_specs"]):
            # An import the producer's publish-time tree left unresolved (a peer
            # dependency it did not install) resolves in the consumer's program.
            res["unit_cause"] = "condition class not produced (import unresolved by the producer)"
            return res
        res["profile"] = pid
        # Slots: every identity the producer's facts name, bound along the same edge path.
        versions, slot_cause = {u["name"]: u["version"]}, {}
        for ident, paths_ in prof["bindings"].items():
            name, pv = split_release(ident)
            got = None
            for path in ([paths_] if paths_ and isinstance(paths_[0], str) else paths_):
                if path == ["<env>"] or (path and path[-1] == "<env>"):
                    e = self.env.get(name)
                    got = f"{e['name']}@{e['version']}" if e else None
                else:
                    got = self.identity_of(u, path)
                if got:
                    break
            if got is None:
                slot_cause[name] = "slot not bound in the consumer's resolution"
            elif split_release(got)[0] != name:
                slot_cause[name] = "slot bound to another package"
            else:
                versions[name] = split_release(got)[1]
        changed = {n for n, v in versions.items() if n != u["name"]
                   and any(split_release(i)[0] == n and split_release(i)[1] != v
                           for i in prof["bindings"])}
        res["extra"]["changed"] = sorted(changed)
        prod_pkg, prod_mod = {}, {}
        for pkg, sites in prof["augment_sites"].items():
            for site in sites:
                ident, _, rest = site.partition(":")
                spec = rest.partition(":")[2]
                if _package_of(spec) == pkg:
                    prod_pkg.setdefault(pkg, set()).add(ident)
                else:
                    prod_mod.setdefault(spec, set()).add(ident)
        aug_pkg = {p for p in set(self.aug_pkg) | set(prod_pkg)
                   if self.aug_pkg.get(p, set()) != prod_pkg.get(p, set())}
        aug_mod = {m for m in set(self.aug_mod) | set(prod_mod)
                   if self.aug_mod.get(m, set()) != prod_mod.get(m, set())}
        prod_augmenters = {i for ids in prod_mod.values() for i in ids}
        ctx = {"versions": versions, "slot_cause": slot_cause, "changed": changed,
               "aug_pkg": aug_pkg, "aug_mod": {_bare(m) for m in aug_mod}, "self": u["name"],
               "prod_augmenters": {split_release(i)[0] for i in prod_augmenters}
               - {split_release(i)[0] for ids in self.aug_mod.values() for i in ids}}
        res["extra"]["unpublished_in_program"] = len(self.client["unpublished"])
        for part in ("declarations", "exports"):
            bound, unbound = {}, {}
            for key, vals in sh[part].items():
                stored = next((v for v, ps in vals if pid in ps), None)
                if stored is None:
                    continue
                v, cause = self.render_value(stored, ctx)
                if v is not None and part == "exports" and '"target":"@global:' in stored \
                        and key.startswith('"'):
                    # An ambient module's export of a global (`export =` a global
                    # namespace): which members it exports depends on the merge.
                    v, cause = None, "ambient module export of a global"
                if v is not None and part == "exports" and '"target":"@global:' in stored:
                    # An export of a global: its kind is the merged symbol's kind
                    # in the consumer's environment, from the merge table.
                    q = json.loads(stored)["target"][len("@global:"):].partition("|")[0]
                    kind = (self.merge.get(q) or [None, None])[1]
                    if kind is None:
                        v, cause = None, "merged kind of a global unknown"
                    else:
                        d = json.loads(v)
                        d["kind"] = kind
                        v = common.canonical(d)
                        key = key.rpartition("|")[0] + "|" + kind
                if v is None:
                    unbound[key] = cause
                else:
                    bound[key] = v
            res["parts"][part] = {"bound": bound, "unbound": unbound, "complete": not unbound}
        stored = next((v for v, ps in sh["unresolved_exports"].get("*", []) if pid in ps), [])
        vals, unbound = Counter(), {}
        for s in stored:
            v, cause = self.render_value(s, ctx)
            if v is None:
                unbound["*"] = cause
            else:
                vals[v] += 1
        res["parts"]["unresolved_exports"] = {"bound": {"*": vals}, "unbound": unbound,
                                              "complete": not unbound}
        bound, unbound = {}, {}
        for site, vals_ in sh["references"].items():
            stored = next((v for v, ps in vals_ if pid in ps), None)
            if stored is None:
                continue
            got = Counter()
            for t in stored:
                v, cause = self.render_target(t, dict(ctx, refs=True))
                if v is None:
                    unbound[site] = cause
                else:
                    got[v] += 1
            if got:
                bound[site] = got
        res["parts"]["references"] = {"bound": bound, "unbound": unbound, "complete": not unbound}
        return res

    def render_value(self, stored, ctx):
        causes = []

        def fn(t):
            v, c = self.render_target(t, ctx)
            if v is None:
                causes.append(c)
                return t
            return v
        value = _walk_targets(json.loads(stored), fn)
        if causes:
            return None, causes[0]
        return common.canonical(value), None

    def render_target(self, t, ctx):
        if t.startswith("@global:"):
            q, _, prod = t[len("@global:"):].partition("|")
            v = self.merge.get(q)
            if v is None:
                return None, "global chain absent or ambiguous in the merge table"
            v = v[0]
            merged = set(v.split(" & "))
            for c in prod.split(" & "):
                if c.startswith("toolchain|"):
                    continue
                owner, sep, rest = c.partition("|")
                name = owner[:-2] if owner.endswith("@*") else split_release(owner)[0]
                e = self.env.get(name)
                if e is None or f"{name}@{e['version']}{sep}{rest}" not in merged:
                    return None, "declaration not part of the consumer's global merge"
            # The table's program holds every augmenting release of this
            # environment, so its merge already includes their declarations.
            return v, None
        if t.startswith("@mixed:"):
            return None, "global merged with a non-global declaration"
        if t.startswith("other|unresolved"):
            return None, "unresolved by the producer"
        out, pkg_extra = [], set()
        for c in t.split(" & "):
            owner, sep, rest = c.partition("|")
            if ctx.get("refs") and owner.endswith("@*") and owner[:-2] in ctx["prod_augmenters"] \
                    and "::" + '"' in rest:
                continue  # the producer program's augmentation of a package
            if ctx.get("refs") and owner.endswith("@*") and owner[:-2] in ctx["prod_augmenters"] \
                    and self._module_chain(rest) is not None:
                continue  # the producer program's augmentation, absent from this program
            if owner.endswith("@*"):
                name = owner[:-2]
                if name in ctx["slot_cause"]:
                    return None, ctx["slot_cause"][name]
                v = ctx["versions"].get(name)
                if v is None:
                    return None, "slot not in the producer's bindings"
                if ctx.get("refs") and name in ctx["aug_pkg"]:
                    got = self._pkg_augment(name, rest)
                    if got is None:
                        return None, "augmented in the consumer's program"
                    pkg_extra.update(got)
                elif self.augmented(f"{name}@{v}{sep}{rest}", ctx):
                    return None, "augmented in the consumer's program"
                if name in ctx["changed"] and not self.witness(name, v, rest):
                    return None, "dependency witness failed or unavailable"
                out.append(f"{name}@{v}{sep}{rest}")
            else:
                out.append(c)
        # Augmentation edges, applied at link time: every augmenting release in
        # this program that declares the same chain inside the same module.
        extra = set()
        for c in (out if ctx.get("refs") else ()):
            mc = self._module_chain(c.partition("|")[2])
            if mc is None or _bare(mc[0]) not in ctx["aug_mod"]:
                continue
            other = mc[0][len("node:"):] if mc[0].startswith("node:") else "node:" + mc[0]
            if self.aug_index.get((other, mc[1])):
                # An augmentation of the other spelling ("http" vs "node:http") merges
                # or not depending on the specifier the site imported through.
                return None, "augmentation through another module specifier"
            extra |= self.aug_index.get(mc, set())
        extra |= pkg_extra
        if not out:
            return None, "only augmentations of the producer's program"
        return merge_order(" & ".join(sorted(set(out) | extra))), None

    def _pkg_augment(self, pkg, rest):
        """Augmentation edges for one declaration of an augmented package, or None.

        An augmentation of "pkg/sub" merges into the symbol that subpath exports.
        Through the package's published entry resolution, the declaration must be
        in that entry file; a declaration of an augmented chain elsewhere (a
        re-export) cannot be placed and stays unbound.
        """
        if rest.startswith("src:"):
            return None  # a source range (module symbol, type parameter, local): not placeable
        file, _, chain = rest.partition("::")
        out = set()
        for (spec, achain), comps in self.pkg_aug_index.items():
            if _package_of(spec) != pkg or achain != chain:
                continue
            sub = "." + spec[len(pkg):] if spec != pkg else "."
            files = {e[2] for e in self.entries.get(pkg, ()) if e[0] == sub}
            if files != {file}:
                return None
            out |= comps
        return out

    @staticmethod
    def _module_chain(rest):
        """(bare module, chain) of a declaration inside `declare module "m"`, else None."""
        chain = rest.partition("::")[2]
        if not chain.startswith('"'):
            return None
        try:
            spec, end = json.JSONDecoder().raw_decode(chain)
        except ValueError:
            return None
        if end == len(chain):
            return spec, ""
        if chain[end:end + 1] != ".":
            return None
        return spec, chain[end + 1:]

    @staticmethod
    def augmented(component, ctx):
        owner, _, rest = component.partition("|")
        if split_release(owner)[0] in ctx["aug_pkg"]:
            return True
        chain = rest.partition("::")[2]
        # `declare module "http"` merges with @types/node's "node:http" as well.
        bare = {m[len("node:"):] if m.startswith("node:") else m for m in ctx["aug_mod"]}
        return any(chain.startswith(json.dumps(m)) or chain.startswith(json.dumps("node:" + m))
                   for m in bare)

    def witness(self, name, version, rest):
        """The target declaration exists in the bound release and its name is unambiguous there."""
        rid = f"{name}@{version}"
        sh = self.shard(rid)
        if sh is None or rest.startswith("src:"):
            return False
        pid = f"ts{self.ts}-{self.family}"
        file, _, chain = rest.partition("::")
        if not any(k.startswith(rest + "|") and any(pid in ps for _, ps in vals)
                   for k, vals in sh["declarations"].items()):
            return False
        leaf = chain.rsplit(".", 1)[-1]
        want = f"{name}@*|{rest}"
        for key, vals in sh["exports"].items():
            if key.split("|", 1)[0].rsplit("::", 1)[-1] != leaf:
                continue
            for v, ps in vals:
                if pid in ps and want not in v:
                    return False
        return True


def _package_of(spec):
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") else parts[0]


# ------------------------------------------------------------------ local facts

def local_facts(client_id):
    project, config = client_id.split("/")
    d = json.loads((ROOT / "facts" / project / config / "units.json").read_text())
    out = {}
    for r in d["units"]:
        pkg = r.get("package") or {}
        if r.get("tool") == "tsdoc" and r.get("facts") and pkg.get("kind") == "registry":
            out[r["key"]] = (ROOT / "facts" / project / config / r["facts"], client_id)
    return out


_RENAME = {}


def _rename(client_id):
    if client_id not in _RENAME:
        project, config = client_id.split("/")
        d = json.loads((ROOT / "facts" / project / config / "units.json").read_text())
        _RENAME.clear()
        _RENAME[client_id] = {r["key"]: f"{r['package']['name']}@{r['package']['version']}"
                              for r in d["units"] if r.get("tool") == "tsdoc"
                              and r.get("key") and r.get("package")}
    return _RENAME[client_id]


_STUBS = {}


def stubs(client_id):
    """Units whose facts are an empty stub: a duplicate install of a name@version that
    TypeScript redirects to the first copy (set aside and counted, as experiment 10 does)."""
    if client_id not in _STUBS:
        project, config = client_id.split("/")
        d = json.loads((ROOT / "facts" / project / config / "units.json").read_text())
        full, out = {}, set()
        rows = [r for r in d["units"] if r.get("tool") == "tsdoc" and r.get("facts")
                and (r.get("package") or {}).get("kind") == "registry"]
        for r in rows:
            if (r.get("counts") or {}).get("declarations"):
                full.setdefault(f"{r['package']['name']}@{r['package']['version']}", set()) \
                    .add(r["facts"])
        for r in rows:
            c = r.get("counts") or {}
            rid = f"{r['package']['name']}@{r['package']['version']}"
            if not c.get("declarations") and not c.get("references") \
                    and full.get(rid, set()) - {r["facts"]}:
                out.add(r["facts"])
        _STUBS.clear()
        _STUBS[client_id] = out
    return _STUBS[client_id]


def compare_unit(bound, arg):
    path, client_id = arg
    if os.path.basename(path) in stubs(client_id):
        return None
    rename = _rename(client_id)
    with open(path, "rb") as h:
        from compression import zstd
        raw = zstd.decompress(h.read()).decode()
    raw = HEX.sub(lambda m: rename.get(m[0], m[0]), raw)
    facts = _walk_targets(json.loads(raw), merge_order)
    parts = bound["parts"]
    absent = "not in the producer facts of this class" if parts else \
        (bound.get("unit_cause") or "unbound")
    if not parts:
        parts = {p: {"bound": {}, "unbound": {}, "complete": False} for p in common.PARTS}
    out = {}
    for p in ("declarations", "exports"):
        local = {k: common.canonical(v) for k, v in (facts.get(p) or {}).items()}
        out[p] = common.compare_keyed(parts[p]["bound"], parts[p]["unbound"], local,
                                      parts[p]["complete"], absent)
    local = Counter(common.canonical(x) for x in facts.get("unresolved_exports") or ())
    p = parts["unresolved_exports"]
    out["unresolved_exports"] = common.compare_multiset(
        {k: v for k, v in p["bound"].items() if v}, p["unbound"],
        {"*": local} if local else {}, p["complete"], absent)
    if facts.get("references") is not None:
        p = parts["references"]
        out["references"] = common.compare_multiset(
            p["bound"], p["unbound"],
            common.ref_groups(facts["references"], merge_order), p["complete"], absent)
    return out


def extra_metrics(rows):
    """Dependency witnesses that failed are what pairwise tables would serve (not built)."""
    waiting, keys = 0, set()
    for r in rows:
        for u in r["units"]:
            for p, res in u["parts"].items():
                n = res["unbound"].get("dependency witness failed or unavailable", 0)
                if n:
                    waiting += n
                    for d in (u.get("extra") or {}).get("changed") or ():
                        keys.add((u["release"], u["profile"], d))
    return {"pairwise_tables_needed_upper_bound": len(keys),
            "facts_waiting_on_pairwise_tables": waiting, "pairwise_tables_built": 0}
