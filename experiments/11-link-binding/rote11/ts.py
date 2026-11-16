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

def producer_manifests(rid):
    """{pid: manifest} of a release in 00's producer store (published data)."""
    if rid not in _MANIFESTS:
        out = {}
        rec_path = ROOT / "producer" / "out" / safe(rid) / "release.json"
        if rec_path.is_file():
            rec = json.loads(rec_path.read_text())
            for pid in rec.get("profiles") or ():
                mp = rec_path.parent / f"{pid}.manifest.json"
                if mp.is_file():
                    out[pid] = json.loads(mp.read_text())
        if len(_MANIFESTS) > 64:
            _MANIFESTS.clear()
        _MANIFESTS[rid] = out
    return _MANIFESTS[rid]


_MANIFESTS = {}


def iface_class(m):
    """A release's published interface class for one profile: its entry resolution and
    the digests of its declarations and exports (00's `part_digests`). Releases of a
    package with equal classes are interchangeable for a peer slot."""
    pd = m.get("part_digests") or {}
    return common.digest({"entries": norm_entries(m.get("entries")),
                          "declarations": pd.get("declarations"), "exports": pd.get("exports")})


def ambient_exact(m):
    """Unresolved `module:s` specifiers the producer program resolved through an exact
    (non-pattern) ambient module declaration. TypeScript's checker looks up an exact
    ambient module before file resolution (`resolveExternalModule` calls
    `tryFindAmbientModule` first), so a consumer file that resolves `s` does not change
    what such an import binds to, as long as the consumer's program also declares an
    exact ambient module `s` (checked against the merge table)."""
    out = []
    for spec, sites in (m.get("ambient_sites") or {}).items():
        s = spec.partition(":")[2]
        if any(site.split(":", 2)[2] == s for site in sites if site.count(":") >= 2):
            out.append(spec)
    return sorted(out)


def ambient_declarers(rid, pid, m):
    """{ambient module m: declarers in the producer program} for the modules R declares.

    Declarers are `ident|file::"m"` over the producer program's environment releases
    (00's `env`: every unit with script files, `declare global` or augmentations), from
    each one's published `globals`. A module whose declarers cannot all be read (an
    environment release with no published manifest) is left out (never bound).
    """
    own = (m.get("globals") or {}).get("ambient_modules") or []
    mods = sorted({s for s, _ in own})
    if not mods:
        return {}
    env_globals, unknown = {rid: m.get("globals") or {}}, False
    for ident in m.get("env") or ():
        if ident == rid:
            continue
        mans = producer_manifests(ident)
        mm = mans.get(pid) or next(iter(mans.values()), None)
        if mm is None:
            unknown = True
            continue
        env_globals[ident] = mm.get("globals") or {}
    out = {}
    if unknown:
        return out
    for mod in mods:
        decl = set()
        for ident, g in env_globals.items():
            for s, file in (g.get("ambient_modules") or []) + (g.get("augmentations") or []):
                if s == mod:
                    decl.add(f"{ident}|{file}::{json.dumps(mod)}")
        out[mod] = sorted(decl)
    return out


def _add_profile(shard, rid, pid, m, facts, extra=None):
    """One producer profile (base or variant) into a shard."""
    name, _ = split_release(rid)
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
    base_pid = pid.partition("+")[0]
    shard["profiles"][pid] = {
        "typescript": (m.get("key_material") or {}).get("profile", {}).get("typescript"),
        "family": family(m.get("module_resolution") or base_pid.split("-")[1]),
        "entries": norm_entries(m.get("entries")),
        "bindings": m.get("bindings") or {},
        "labels": sorted({e[0] for e in m.get("edges") or ()}),
        "unresolved_specs": m.get("unresolved_specs") or [],
        "ambient_exact": ambient_exact(m),
        "ambient_decl": ambient_declarers(rid, base_pid, m),
        "iface_class": iface_class(m),
        "augment_sites": {k: sorted(v) for k, v in (m.get("augment_sites") or {}).items()},
        "augmentations": (m.get("globals") or {}).get("augmentations") or [],
        "aug_decls": _aug_decls(facts, (m.get("globals") or {}).get("augmentations") or []),
        "global_names": len((m.get("globals") or {}).get("names") or ()),
        "umd": "UMD global (export as namespace)" in (m.get("ambient") or ()),
        "env": m.get("env") or [], **(extra or {})}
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


def build_release(rel_json):
    from . import ts_produce
    rec = json.loads(open(rel_json).read())
    if rec.get("status") != "produced":
        return None
    base = os.path.dirname(rel_json)
    rid = rec["release"]
    shard = {"release": rid, "profiles": {}, "declarations": {}, "exports": {},
             "unresolved_exports": {}, "references": {}}
    for pid in rec.get("profiles") or ():
        mpath, fpath = os.path.join(base, f"{pid}.manifest.json"), \
            os.path.join(base, f"{pid}.json.zst")
        if not (os.path.isfile(mpath) and os.path.isfile(fpath)):
            continue
        _add_profile(shard, rid, pid, json.loads(open(mpath).read()), common.zload(fpath))
    # Round 3: peer-slot variants (R produced with an unresolved package installed),
    # published as profiles `<pid>+<variant>` with the peer's interface class.
    for vrec, vdir in ts_produce.variants_of(rid):
        for pid, row in vrec["profiles"].items():
            mpath, fpath = vdir / f"{pid}.manifest.json", vdir / f"{pid}.json.zst"
            if row.get("status") != "ok" or not (mpath.is_file() and fpath.is_file()):
                continue
            extra = {}
            for kind in ("peer", "swap"):
                if kind not in vrec:
                    continue
                classes = {}
                for pkg, prid in vrec[kind].items():
                    pm = producer_manifests(prid).get(pid)
                    if pm is None:
                        break
                    classes[pkg] = {"release": prid, "class": iface_class(pm)}
                else:
                    extra[kind] = classes
            if not extra:
                continue
            _add_profile(shard, rid, f"{pid}+{vrec['variant']}",
                         json.loads(mpath.read_text()), common.zload(fpath), extra)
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
        # Round 3: the declaration index over the same program (ts_decls.cjs).
        req["out"] = str(MERGE / f"{kd}.decls.json")
        rp.write_text(json.dumps(req))
        p = subprocess.run([node, str(common.HERE / "rote11" / "ts_decls.cjs"), str(rp)],
                           env=tool_env(), capture_output=True, text=True)
        if p.returncode:
            raise SystemExit(f"ts declaration index {kd} failed:\n{p.stderr[-2000:]}")
        dx = json.loads((MERGE / f"{kd}.decls.json").read_text())
        decls = {k: [" & ".join(v[0]), v[1]] if v else None for k, v in dx["decls"].items()}
        size = common.zsave(MERGE / f"{kd}.json.zst",
                            {"key": key, "table": table, "files": dx["files"], "decls": decls},
                            level=19)
        (MERGE / f"{kd}.raw.json").unlink()
        (MERGE / f"{kd}.decls.json").unlink()
        rp.unlink()
        stats.append({"key": kd, "typescript": key["typescript"], "lib_files": len(key["lib"]),
                      "env": key["env"], "names": len(table), "cpu_s": raw["cpu_s"],
                      "decl_index_cpu_s": dx["cpu_s"], "decl_index_entries": len(decls),
                      "decl_index_files": sum(len(v) for v in dx["files"].values()),
                      "bytes": size})
        log(f"ts merge table {kd}: {len(table)} global chains, {len(decls)} merged "
            f"declarations, {raw['cpu_s'] + dx['cpu_s']:.1f} CPU-s")
    return stats


def build(workers, log=print):
    from . import ts_produce
    require()
    # Round 3 producer extraction (resumable): peer-slot variants.
    ts_produce.produce_all(ts_produce.peer_jobs(ts_produce._plan()), workers, log)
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
    # Round 3: TypeScript pairwise tables (R re-extracted with one dependency
    # swapped to the release a client binds), for the witness failures of this
    # corpus; the affected shards are rebuilt with the swap profiles.
    jobs, pairwise = ts_produce.swap_demand(log)
    ts_produce.produce_all(jobs, workers, log)
    for rid in sorted({j[0] for j in jobs}):
        got = build_release(str(ROOT / "producer" / "out" / safe(rid) / "release.json"))
        if got:
            sizes[got[0]] = got[1]
    return {"shards": len(sizes), "shard_bytes": sum(sizes.values()), "clients": n,
            "merge_tables": len(merge), "merge_cpu_s": sum(m["cpu_s"] for m in merge),
            "decl_index_cpu_s": sum(m["decl_index_cpu_s"] for m in merge),
            "merge_bytes": sum(m["bytes"] for m in merge), "merge": merge,
            "variants": ts_produce.stats(), "pairwise": pairwise}


def client_files():
    return sorted(CLIENTS.glob("*.json.zst"))


# ------------------------------------------------------------------ client: binder

class Binder:
    def __init__(self, client):
        self.client = client
        self.by_key = {u["key"]: u for u in client["units"]}
        mt = common.zload(MERGE / f"{client['merge_key']}.json.zst")
        self.merge = mt["table"]
        # Round 3: declaration index (ts_decls.cjs) of the same program.
        self.decls = mt.get("decls") or {}
        self.decl_files = {o: set(fs) for o, fs in (mt.get("files") or {}).items()}
        self.shards = {}
        self.results = {}
        self.decl_prefixes = {}
        self.spans = {}
        self.stats = Counter()
        # Unit keys per release identity: 00 sorts declaration links after
        # substituting unit keys, so link order follows the consumer's keys.
        self.keys_of = {}
        for u in client["units"]:
            if u.get("name") and u.get("version"):
                self.keys_of.setdefault(f"{u['name']}@{u['version']}", set()).add(u["key"])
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

    def summary(self):
        return dict(self.stats)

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

    # -------------------------------------------------------------- condition class

    def shadowed(self, label, prof):
        """A producer-unresolved import that an exact ambient module answers in both programs."""
        if label not in prof.get("ambient_exact", ()):
            return False
        return self.merge.get(json.dumps(label.partition(":")[2])) is not None

    def select_profile(self, u, sh, pid0):
        """(pid, profile, unit cause): the base profile, or a peer-slot variant.

        An import the producer's publish-time tree left unresolved must either be
        shadowed by an exact ambient module in both programs, or be a peer slot:
        a variant profile produced with that package installed, whose peer
        release has the same published interface class as the release this
        consumer's own resolution binds the slot to.
        """
        prof = sh["profiles"][pid0]
        names = set(u["extern_names"])
        open_ = {lab for lab in names & set(prof["unresolved_specs"])
                 if not self.shadowed(lab, prof)}
        if not open_:
            if names & set(prof["unresolved_specs"]):
                self.stats["units bound with a shadowed unresolved import"] += 1
            return pid0, prof, None
        cause = "condition class not produced (import unresolved by the producer)"
        for vpid, vp in sorted(sh["profiles"].items()):
            if not vpid.startswith(pid0 + "+") or "peer" not in vp:
                continue
            if vp["entries"] != u["entries"]:
                continue
            if any(not self.shadowed(lab, vp) for lab in names & set(vp["unresolved_specs"])):
                continue
            ok = True
            for pkg, want in vp["peer"].items():
                got = self.slot_class(u, vp, pkg, want, pid0)
                if got is not True:
                    ok = False
                    if got == "class":
                        cause = "condition class not produced (peer interface class not produced)"
                    break
            if ok:
                self.stats["units bound through a peer slot"] += 1
                return vpid, vp, None
        return None, None, cause

    def slot_class(self, u, vp, pkg, want, pid0):
        """True if the consumer binds a variant's slot `pkg` (peer or swapped
        dependency) to a release of the variant's interface class, else a reason."""
        paths_ = vp["bindings"].get(want["release"])
        paths_ = [paths_] if paths_ and isinstance(paths_[0], str) else (paths_ or [])
        got = None
        for p in paths_:
            if p == ["<env>"] or (p and p[-1] == "<env>"):
                e = self.env.get(pkg)
                got = f"{e['name']}@{e['version']}" if e else None
            else:
                got = self.identity_of(u, p)
            if got:
                break
        if got is None or split_release(got)[0] != pkg:
            return "slot"
        if got == want["release"]:
            return True
        psh = self.shard(got)
        pp = psh and psh["profiles"].get(pid0)
        return True if pp and pp.get("iface_class") == want["class"] else "class"

    def select_swap(self, u, sh, pid0):
        """A pairwise table: a variant of the base profile produced with one
        dependency swapped to the release (class) this consumer binds it to."""
        names = set(u["extern_names"])
        for vpid, vp in sorted(sh["profiles"].items()):
            if not vpid.startswith(pid0 + "+") or "swap" not in vp or vp["entries"] != u["entries"]:
                continue
            if any(not self.shadowed(lab, vp) for lab in names & set(vp["unresolved_specs"])):
                continue
            if all(self.slot_class(u, vp, pkg, want, pid0) is True
                   for pkg, want in vp["swap"].items()):
                self.stats["units bound through a pairwise table"] += 1
                return vpid, vp
        return None

    # -------------------------------------------------------------- one unit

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
        pid0 = f"ts{self.ts}-{self.family}"
        prof = sh["profiles"].get(pid0)
        if prof is None:
            res["unit_cause"] = "condition class not produced (TypeScript version/resolution)"
            return res
        if prof["entries"] != u["entries"]:
            res["unit_cause"] = "condition class not produced (entry resolution differs)"
            return res
        pid, prof, cause = self.select_profile(u, sh, pid0)
        if cause:
            res["unit_cause"] = cause
            return res
        if pid == pid0:
            got = self.select_swap(u, sh, pid0)
            if got:
                pid, prof = got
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
               "pid": pid0,
               "prod_augmenters": {split_release(i)[0] for i in prod_augmenters}
               - {split_release(i)[0] for ids in self.aug_mod.values() for i in ids}}
        res["extra"]["unpublished_in_program"] = len(self.client["unpublished"])
        # Round 3: declarations bind their links with link-time augmentation edges
        # (as references do); exports too, where no augmentation edge touches the
        # target (the merged symbol, so its kind, is the producer's).
        link_ctx = dict(ctx, refs=True)
        own_mods = {json.dumps(m_) for m_ in prof.get("ambient_decl") or ()}
        own_augmented = u["name"] in aug_pkg or any(
            _bare(json.loads(m_)) in ctx["aug_mod"] for m_ in own_mods)
        exports_by_path = {}
        for key, vals in sh["exports"].items():
            stored = next((v for v, ps in vals if pid in ps), None)
            if stored is not None:
                exports_by_path.setdefault(key.rpartition("|")[0], []).append(stored)
        closed = {}
        for part in ("declarations", "exports"):
            bound, unbound = {}, {}
            for key, vals in sh[part].items():
                stored = next((v for v, ps in vals if pid in ps), None)
                if stored is None:
                    continue
                if part == "declarations":
                    v, cause = self.render_decl(stored, link_ctx)
                    if v is not None:
                        bound[key] = v
                    else:
                        unbound[key] = cause
                    continue
                key2, v, cause = self.render_export(key, stored, link_ctx, prof, rid,
                                                    exports_by_path, closed)
                if not own_augmented and self._through_augmented(stored, ctx):
                    own_augmented = True  # a re-export of an augmented package or module
                if v is None:
                    unbound[key] = cause
                else:
                    bound[key2] = v
            complete = not unbound
            if part == "exports" and own_augmented:
                complete = False  # augmentation in either program can add export names
            res["parts"][part] = {"bound": bound, "unbound": unbound, "complete": complete}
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
                v, cause = self.render_target(t, link_ctx)
                if v is None:
                    unbound[site] = cause
                else:
                    got[v] += 1
            if got:
                bound[site] = got
        res["parts"]["references"] = {"bound": bound, "unbound": unbound, "complete": not unbound}
        return res

    # -------------------------------------------------------------- exports

    def render_export(self, key, stored, ctx, prof, rid, by_path, closed):
        """(key, value, cause) for one export fact."""
        fact = json.loads(stored)
        t = fact.get("target")
        if not isinstance(t, str):
            v, cause = self.render_value(stored, ctx)
            return key, v, cause
        touched = []
        v, cause, kind = self._render(t, dict(ctx, touched=touched))
        if v is None:
            return key, None, cause
        if touched:
            # An augmentation edge changed the merged symbol: its kind may change.
            return key, None, "augmented in the consumer's program"
        if key.startswith('"') and t.startswith("@global:"):
            # An export of an ambient module whose target is a candidate global. The
            # module's member set depends on every declarer of the module and on the
            # merged namespaces walked under it: bind only a *closed* module.
            mod = json.JSONDecoder().raw_decode(key)[0]
            if mod not in closed:
                closed[mod] = self.module_closed(mod, prof, rid, ctx, by_path)
            if closed[mod] is not None:
                return key, None, closed[mod]
        fact["target"] = v
        if t.startswith("@global:") and kind is not None:
            # The merged symbol's kind in the consumer's environment.
            fact["kind"] = kind
            key = key.rpartition("|")[0] + "|" + kind
        return key, common.canonical(fact), None

    def module_closed(self, mod, prof, rid, ctx, by_path):
        """None if ambient module `mod`'s exports are fixed by published data, else a cause.

        * Its declarers in the consumer's program (merge table entry `"mod"`) are
          exactly its declarers in the producer's program (`ambient_decl`).
        * The producer recorded no unresolved export under it.
        * Every export under it is declared by R or a lib file (no re-export of
          another release, whose names could differ), renders, and every
          namespace among them (producer's or consumer's merged kind) renders to
          the producer's declarations (version-substituted) with no merge
          additions, so the names walked under it are the producer's. A leaf
          export may merge differently (lib files); it takes the consumer's merge
          and merged kind.
        """
        cause = "ambient module export of a global"
        want = (prof.get("ambient_decl") or {}).get(mod)
        got = self.merge.get(json.dumps(mod))
        if want is None or got is None or set(got[0].split(" & ")) != set(want):
            return cause + " (declarers differ or unknown)"
        prefix = json.dumps(mod)
        for s in self._unresolved_at(prof, rid):
            if s.startswith(prefix):
                return cause + " (unresolved export)"
        name = split_release(rid)[0]
        for path, stores in by_path.items():
            if not (path == prefix or path.startswith(prefix + "::")):
                continue
            for st in stores:
                t = json.loads(st).get("target")
                if t is None:
                    continue  # a synthetic member (a class's `prototype`): fixed by its owner
                if not isinstance(t, str):
                    return cause
                expect = self._expected(t, ctx)
                v, c, kind = self._render(t, ctx)
                if v is None or expect is None:
                    return cause + " (merged differently)"
                walked = "module" in (json.loads(st).get("kind") or "") or \
                    "module" in (kind or "")
                if walked and set(v.split(" & ")) != expect:
                    # A namespace (walked to depth 4 by the extractor) merged with other
                    # declarations: its member names may differ. A leaf export may
                    # merge differently; its value is the consumer's merge.
                    return cause + " (namespace merged differently)"
                for comp in expect:
                    owner = comp.partition("|")[0]
                    if owner != "toolchain" and split_release(owner)[0] != name:
                        return cause + " (declared outside the release)"
        return None

    def _through_augmented(self, stored, ctx):
        """An export whose target is declared in a package or module augmented
        differently in the two programs: augmentation can add sibling names."""
        t = json.loads(stored).get("target")
        if not isinstance(t, str):
            return False
        if t.startswith("@global:"):
            t = t[len("@global:"):].partition("|")[2]
        for c in t.split(" & "):
            owner = c.partition("|")[0]
            name = owner[:-2] if owner.endswith("@*") else split_release(owner)[0]
            if name in ctx["aug_pkg"] or self.augmented(c, ctx):
                return True
        return False

    def _unresolved_at(self, prof, rid):
        pid = next((p for p, v in self.shard(rid)["profiles"].items() if v is prof), None)
        out = []
        for v, ps in self.shard(rid)["unresolved_exports"].get("*", []):
            if pid in ps:
                out.extend(json.loads(x).get("at", "") for x in v)
        return out

    def _expected(self, t, ctx):
        """The producer's declarations of a target, with the consumer's versions."""
        if t.startswith("@global:"):
            t = t[len("@global:"):].partition("|")[2]
        out = set()
        for c in t.split(" & "):
            owner, sep, rest = c.partition("|")
            if owner.endswith("@*"):
                name = owner[:-2]
                v = ctx["versions"].get(name)
                if v is None:
                    e = self.env.get(name)
                    v = e["version"] if e else None
                if v is None:
                    return None
                out.add(f"{name}@{v}{sep}{rest}")
            else:
                out.add(c)
        return out

    # -------------------------------------------------------------- targets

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

    def render_decl(self, stored, ctx):
        """A declaration fact with its links rendered, in the consumer's link order."""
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
        links = value.get("links")
        if links and len(links) > 1:
            keyed = []
            names = Counter(name for name, _ in links)
            for name, t in links:
                if names[name] == 1:
                    keyed.append(((name, ""), [name, t]))  # placed by its name alone
                    continue
                comps = []
                for c in t.split(" & "):
                    owner, sep, rest = c.partition("|")
                    ks = self.keys_of.get(owner)
                    if ks is None:
                        comps.append(c)
                    elif len(ks) == 1:
                        comps.append(next(iter(ks)) + sep + rest)
                    else:
                        return None, "link order depends on a duplicated install"
                keyed.append(((name, " & ".join(sorted(set(comps)))), [name, t]))
            if len({k for k, _ in keyed}) != len(keyed):
                return None, "link order depends on a duplicated install"
            value["links"] = [x for _, x in sorted(keyed)]
        return common.canonical(value), None

    def render_target(self, t, ctx):
        v, cause, _ = self._render(t, ctx)
        return v, cause

    def _env_comp(self, c):
        owner, sep, rest = c.partition("|")
        name = owner[:-2] if owner.endswith("@*") else split_release(owner)[0]
        e = self.env.get(name)
        return f"{name}@{e['version']}{sep}{rest}" if e else None

    def decl_exists(self, ident, rest):
        """The bound release declares `rest` (file::chain) under this condition class."""
        if ident not in self.decl_prefixes:
            sh = self.shard(ident)
            pid = f"ts{self.ts}-{self.family}"
            self.decl_prefixes[ident] = set() if sh is None else {
                k.rpartition("|")[0] for k, vals in sh["declarations"].items()
                if any(pid in ps for _, ps in vals)}
        return rest in self.decl_prefixes[ident]

    def render_global(self, t, ctx):
        """(value, cause, merged kind) for an ambient slot `@global:<chain>|<producer target>`.

        1. The merge table's symbol at the global access path, if every non-lib
           declaration of the producer's target is part of it.
        2. Else (round 3) the declaration index: every declaration of the
           producer's target belongs to one merged symbol in the table's program
           (files listed in the index; a declaration absent from `decls` is its
           own merged symbol). A changed release must still declare it.
        3. Else, if no declaration is in the consumer's global environment, the
           target is module-scoped there: `fallthrough` (rendered as a slot).
        """
        q, _, prod = t[len("@global:"):].partition("|")
        comps = prod.split(" & ")
        v = self.merge.get(q)
        if v is not None:
            merged = set(v[0].split(" & "))
            if all(c.startswith("toolchain|") or self._env_comp(c) in merged for c in comps):
                return v[0], None, v[1]
            # Round 3: a declaration in a lib file or inside `declare global` is
            # certainly global, so the producer's symbol is the global at `q`, merged
            # in the producer's environment. Here it is the consumer's merge at `q`,
            # whatever the producer's environment releases added. (A declaration
            # that is global only by the file-level test may be module-local and
            # keeps the strict rule.)
            if any(c.startswith("toolchain|") or "global." in c.partition("::")[2]
                   for c in comps):
                self.stats["global targets rendered from the consumer's merge"] += 1
                return v[0], None, v[1]
        if any(c.startswith("toolchain|") for c in comps):
            return None, ("global chain absent or ambiguous in the merge table" if v is None
                          else "declaration not part of the consumer's global merge"), None
        fulls = [self._env_comp(c) for c in comps]
        if all(f is None for f in fulls):
            return "fallthrough", None, None
        if any(f is None for f in fulls):
            return None, "declaration not part of the consumer's global merge", None
        got = None
        for full in fulls:
            owner, _, rest = full.partition("|")
            if rest.startswith("src:") or rest.partition("::")[0] not in \
                    self.decl_files.get(owner, ()):
                return None, "declaration not in the merge table's program", None
            if split_release(owner)[0] in ctx["changed"] and not self.decl_exists(owner, rest):
                return None, "dependency witness failed or unavailable", None
            if full in self.decls:
                e = self.decls[full]
                if e is None:
                    return None, "declaration ambiguous in the merge table", None
                m, kind = frozenset(e[0].split(" & ")), e[1]
            else:
                m, kind = frozenset([full]), None
            if got is None:
                got = (m, kind)
            elif got[0] != m:
                return None, "declarations of different merged symbols", None
        self.stats["targets bound through the declaration index"] += 1
        return merge_order(" & ".join(sorted(got[0]))), None, got[1]

    def _render(self, t, ctx):
        """(value, cause, merged kind or None)."""
        if t.startswith("@global:"):
            v, cause, kind = self.render_global(t, ctx)
            if v != "fallthrough":
                return v, cause, kind
            t = t[len("@global:"):].partition("|")[2]
        if t.startswith("@mixed:"):
            return None, "global merged with a non-global declaration", None
        if t.startswith("other|unresolved"):
            return None, "unresolved by the producer", None
        touched = ctx.get("touched")
        out, pkg_extra, mod_extra, indexed = [], set(), set(), set()
        for c in t.split(" & "):
            owner, sep, rest = c.partition("|")
            if ctx.get("refs") and owner.endswith("@*") and owner[:-2] in ctx["prod_augmenters"] \
                    and "::" + '"' in rest:
                if touched is not None:
                    touched.append(c)
                continue  # the producer program's augmentation of a package
            if ctx.get("refs") and owner.endswith("@*") and owner[:-2] in ctx["prod_augmenters"] \
                    and self._module_chain(rest) is not None:
                if touched is not None:
                    touched.append(c)
                continue  # the producer program's augmentation, absent from this program
            if owner.endswith("@*"):
                name = owner[:-2]
                if name in ctx["slot_cause"]:
                    return None, ctx["slot_cause"][name], None
                v = ctx["versions"].get(name)
                if v is None:
                    return None, "slot not in the producer's bindings", None
                full = f"{name}@{v}{sep}{rest}"
                if ctx.get("refs") and (name in ctx["aug_pkg"] or self.augmented(full, ctx)):
                    # Round 3: the declaration index holds TypeScript's own merge of
                    # this declaration with every augmentation in the environment.
                    got = self._indexed_merge(name, full, ctx)
                    if got is not None:
                        if isinstance(got, str):
                            return None, got, None
                        mod_extra.update(got - {full})
                        out.append(full)
                        indexed.add(full)
                        continue
                if ctx.get("refs") and name in ctx["aug_pkg"]:
                    got = self._pkg_augment(name, rest)
                    if got is None:
                        return None, "augmented in the consumer's program", None
                    pkg_extra.update(got)
                elif self.augmented(full, ctx):
                    return None, "augmented in the consumer's program", None
                if name in ctx["changed"] and not self.witness(name, v, rest):
                    return None, "dependency witness failed or unavailable", None
                out.append(f"{name}@{v}{sep}{rest}")
            else:
                out.append(c)
        # Augmentation edges, applied at link time: every augmenting release in
        # this program that declares the same chain inside the same module.
        extra = set()
        for c in (out if ctx.get("refs") else ()):
            if c in indexed:
                continue
            mc = self._module_chain(c.partition("|")[2])
            if mc is None or _bare(mc[0]) not in ctx["aug_mod"]:
                continue
            other = mc[0][len("node:"):] if mc[0].startswith("node:") else "node:" + mc[0]
            if self.aug_index.get((other, mc[1])):
                # An augmentation of the other spelling ("http" vs "node:http") merges
                # or not depending on the specifier the site imported through.
                return None, "augmentation through another module specifier", None
            extra |= self.aug_index.get(mc, set())
        extra |= pkg_extra | mod_extra
        if touched is not None and extra - set(out):
            touched.append("extra")
        if not out:
            return None, "only augmentations of the producer's program", None
        return merge_order(" & ".join(sorted(set(out) | extra))), None, None

    def _indexed_merge(self, name, full, ctx):
        """TypeScript's merge of an augmented declaration, from the declaration index.

        Returns the merged declaration targets, a cause (unbound), or None when
        the index cannot answer (the round 2 rules then apply). The index's
        program holds every augmenting release (they are environment releases),
        so a declaration in one of its files is merged exactly as in the
        consumer's program, including augmentations placed through `export *`
        (checker `mergeModuleAugmentation`). Conditions:

        * a package that is not itself an environment release has one entry
          file (the index's program resolves with NodeNext; one file means the
          augmented module is the consumer's);
        * at most one augmenting release contributes (with several, TypeScript's
          merge through re-exports depends on program file order);
        * a source range (no chain: type parameter, local, module symbol) is
          never merged by an augmentation unless it is in an entry file.
        """
        owner, _, rest = full.partition("|")
        entry_files = {e[2] for e in self.entries.get(name, ())}
        if rest.startswith("src:"):
            # A source range (type parameter, local, module symbol). An augmentation
            # merges a module's main symbol and declarations by name; a range is
            # merged only with its enclosing declaration (a merged interface's type
            # parameters merge). Unaffected if it is outside the entry files and its
            # innermost enclosing declaration has no augmented chain at, above or
            # below it.
            sfile, _, rng = rest[4:].partition("#")
            if sfile in entry_files:
                return None
            try:
                a, b = (int(x) for x in rng.split("-"))
            except ValueError:
                return None
            enc = self._enclosing_chain(owner, sfile, a, b)
            if enc is not None:
                for ch in self._augmented_chains(name, ctx):
                    if ch == enc or ch.startswith(enc + ".") or enc.startswith(ch + "."):
                        return None
            self.stats["source ranges outside augmented declarations"] += 1
            return {full}
        file = rest.partition("::")[0]
        if file not in self.decl_files.get(owner, ()):
            return None
        if name not in self.env and len(entry_files) != 1:
            return None
        if name in ctx["changed"] and not self.decl_exists(owner, rest):
            return "dependency witness failed or unavailable"
        e = self.decls.get(full, False)
        if e is None:
            return "declaration ambiguous in the merge table"
        if e is False:
            self.stats["augmented-package declarations unmerged in the index"] += 1
            return {full}
        merged = set(e[0].split(" & "))
        augmenters = {i for ids in list(self.aug_pkg.values()) + list(self.aug_mod.values())
                      for i in ids}
        if len({c.partition("|")[0] for c in merged} & augmenters - {owner}) > 1:
            return "several augmentations of one declaration"
        # An augmentation placed through a re-export (`declare module "http"` onto
        # "node:http"'s declaration, or a package augmentation onto a declaration
        # outside its entry file) merges into a clone of the symbol; 00's extractor
        # sees it from some sites and not others (an intermediate run bound 400 such
        # facts differently). Only the declaration's own module is accepted.
        own = self._module_chain(rest)
        for c in merged - {full}:
            if c.partition("|")[0] not in augmenters:
                continue
            mc = self._module_chain(c.partition("|")[2])
            if mc is None:
                return "augmentation through a re-export"
            if own is not None:
                if mc[0] != own[0]:
                    return "augmentation through a re-export"
            else:
                sub = "." + mc[0][len(name):] if mc[0] != name else "."
                if {e_[2] for e_ in self.entries.get(name, ()) if e_[0] == sub} != {file}:
                    return "augmentation through a re-export"
        self.stats["augmented declarations merged through the index"] += 1
        return merged

    def _augmented_chains(self, name, ctx):
        """Declaration chains (as named in the augmented release's files) that an
        augmentation in this program declares: package augmentations of `name`, and
        every augmented ambient module (both "m" and "node:m" spellings)."""
        out = {ch for (spec, ch), _ in self.pkg_aug_index.items() if _package_of(spec) == name}
        for spec, ch in self.aug_index:
            if _bare(spec) in ctx["aug_mod"]:
                for sp in (_bare(spec), "node:" + _bare(spec)):
                    out.add(json.dumps(sp) + (f".{ch}" if ch else ""))
        return out

    def _enclosing_chain(self, ident, file, a, b):
        """Chain of the innermost declaration of release `ident` whose span holds lines a-b."""
        if ident not in self.spans:
            sh = self.shard(ident)
            pid = f"ts{self.ts}-{self.family}"
            by_file = {}
            for key, vals in (sh or {}).get("declarations", {}).items():
                st = next((v for v, ps in vals if pid in ps), None)
                if st is None:
                    continue
                d = json.loads(st)
                path = d.get("path") or key.rpartition("|")[0]
                for sp in d.get("spans") or [d.get("span")]:
                    if sp:
                        by_file.setdefault(sp["file"], []).append(
                            (sp["begin"][0], sp["end"][0], path.partition("::")[2]))
            self.spans[ident] = by_file
        best = None
        for lo, hi, chain in self.spans[ident].get(file, ()):
            if lo <= a and b <= hi and (best is None or hi - lo < best[0]):
                best = (hi - lo, chain)
        return best[1] if best else None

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
        if not self.decl_exists(rid, rest):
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
    """Dependency witnesses still failing (what further pairwise tables would serve),
    round 3 producer variants and binder rule counts."""
    from . import ts_produce
    stats = Counter()
    for r in rows:
        stats.update(r.get("binder_stats") or {})
    waiting, keys = 0, set()
    for r in rows:
        for u in r["units"]:
            for p, res in u["parts"].items():
                n = res["unbound"].get("dependency witness failed or unavailable", 0)
                if n:
                    waiting += n
                    for d in (u.get("extra") or {}).get("changed") or ():
                        keys.add((u["release"], u["profile"], d))
    variants = ts_produce.stats()
    return {"pairwise_tables_needed_upper_bound": len(keys),
            "facts_waiting_on_pairwise_tables": waiting,
            "pairwise_tables_built": (variants.get("swap") or {}).get("variants", 0),
            "peer_variants_built": (variants.get("peer") or {}).get("variants", 0),
            "variants": variants, "binder_rules": dict(sorted(stats.items()))}
