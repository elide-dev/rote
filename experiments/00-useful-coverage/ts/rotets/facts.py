"""Canonical, machine-independent facts per unit, in rote00's on-disk format.

Reads build/runs/<project>/<config>/extract.json and units/<n>.json, computes
npm-context-v1 keys, replaces every install-path placeholder with the named
unit's key, and writes build/facts/<project>/<config>/:

  * <key>.json.zst: {"declarations", "exports", "unresolved_exports",
    "references"}, canonical JSON (rote00.facts.canonical_bytes);
  * units.json: one row per unit and role, shaped like rote00's rows.

Roles (additive to rote00's format, documented in README): `tsc` rows stand
for the program work on a package's files (parse + bind; rote00's `rustc`),
`tsdoc` rows for fact extraction (rote00's `rustdoc`). Both carry the unit's
key. Reference and link targets are `<key>|<file>::<qualified name>`,
`<key>|src:<file>#<lines>` (locals), `toolchain|<lib file>::<name>`, or
`other|unresolved:<name>`; a merged symbol declared in several places is the
sorted targets joined by " & " (the first names the defining unit).
"""

import hashlib
import json
import re
import sys
from compression import zstd

from rote00 import facts as rote_facts

from . import keys, manifest, paths

PLACEHOLDER = re.compile(r"@@rote-unit:(node_modules/.*?)@@")
canonical_bytes = rote_facts.canonical_bytes
digest = rote_facts.digest


def substitute(value, key_of):
    if isinstance(value, str):
        return PLACEHOLDER.sub(lambda m: key_of(m.group(1)), value)
    if isinstance(value, list):
        return [substitute(v, key_of) for v in value]
    if isinstance(value, dict):
        return {k: substitute(v, key_of) for k, v in value.items()}
    return value


def join_targets(targets):
    return " & ".join(sorted(set(targets))) if targets else None


def canonical_facts(raw, key_of):
    raw = substitute(raw, key_of)
    decl = {}
    for k, f in raw["declarations"].items():
        f = dict(f)
        f["links"] = sorted({(name, join_targets(t)) for name, t in f["links"]})
        f["links"] = [list(x) for x in f["links"]]
        decl[k] = f
    exports = {k: dict(v, target=join_targets(v["target"])) for k, v in raw["exports"].items()}
    refs = [dict(o, target=join_targets(o["target"])) for o in raw["references"]]
    refs.sort(key=lambda o: (o["file"], o["line"], o["col"], o["len"], o["target"]))
    return {"declarations": decl, "exports": exports,
            "unresolved_exports": raw["unresolved_exports"], "references": refs}


def config_target(ex):
    return f"ts{ex['typescript']}/{ex['module_resolution']}/{'+'.join(ex['modes'])}"


def extract_run(project, config):
    run_dir = paths.RUNS / project.id / config.id
    ex = json.loads((run_dir / "extract.json").read_text())
    install = json.loads((paths.PROJECTS / project.id / "install.json").read_text())
    packages = {r["path"]: r for r in install["packages"]}
    root = str(paths.PROJECTS / project.id)
    options = keys.semantic_options(ex["resolved_options"], root)
    units = {u["unit"]: {"externs": [(label, targets) for label, targets in u["externs"]],
                         "ambient": u["ambient"]} for u in ex["units"]}
    for u in ex["units"]:
        for e in u["entries"]:
            m = e["file"] and PLACEHOLDER.match(e["file"])
            if m:  # an entry point that resolves into another package
                units[u["unit"]]["externs"].append((f"entry:{e['subpath']}", [m.group(1)]))
    computed, env, env_material = keys.compute(units, packages, ex["typescript"], options,
                                               ex["lib_files"])

    def key_of(path):
        return computed[path]["key"] if path in computed else \
            "unproduced:" + path.rsplit("node_modules/", 1)[-1]

    out_dir = paths.FACTS / project.id / config.id
    out_dir.mkdir(parents=True, exist_ok=True)
    target = config_target(ex)
    direct_paths = set(install["roots"].values())
    # Direct dependencies the consumer can name, through their own types or @types.
    direct_owner = {}
    refused_direct = []
    for name, d in sorted(ex["direct"].items()):
        owners = sorted({e["owner"] for e in d["entries"] if e["owner"]})
        if owners:
            for o in owners:
                direct_owner.setdefault(o, []).append(name)
        elif not name.startswith("@types/"):
            refused_direct.append((name, d))
    rows = []
    lib_cpu = ex["lib_parse_cpu_s"] + ex["lib_bind_cpu_s"]
    for u in ex["units"]:
        pkg = packages[u["unit"]]
        c = computed[u["unit"]]
        kind = pkg["kind"] if pkg["kind"] == "registry" else "refused"
        package = {"kind": kind, "name": pkg["name"], "version": pkg["version"],
                   "integrity": pkg.get("integrity"), "admission": pkg["kind"],
                   "refused": pkg.get("refused"), "path": u["unit"]}
        ext_keys, ext_names = [], []
        for label, targets in sorted(units[u["unit"]]["externs"]):
            for t in targets:
                if t != u["unit"]:
                    ext_keys.append(key_of(t))
                    ext_names.append(label)
        parse = sum(f["parse_cpu_s"] for f in u["files"])
        bind = sum(f["bind_cpu_s"] for f in u["files"])
        common = {"crate": pkg["name"], "package": package, "key": c["key"], "target": target,
                  "crate_types": ["npm"], "exit": 0, "wall_s": None, "maxrss_bytes": None,
                  "externs": ext_keys, "extern_names": ext_names, "out_dir_bytes": None,
                  "skey": c["skey"], "component_size": c["component_size"],
                  "ambient": u["ambient"], "direct": u["unit"] in direct_owner,
                  "direct_names": direct_owner.get(u["unit"], []),
                  "installed_as_root": u["unit"] in direct_paths}
        rows.append(dict(common, unit="tsc:" + u["unit"], tool="tsc", cpu_s=parse + bind,
                         parse_cpu_s=parse, bind_cpu_s=bind,
                         bytes=sum(f["bytes"] for f in u["files"]),
                         files=len(u["files"]), material=c["material"]))
        raw = json.loads((run_dir / "units" / f"{u['index']}.json").read_text())
        facts = canonical_facts(raw, key_of)
        blob = canonical_bytes(facts)
        name = f"{c['key']}.json.zst"
        (out_dir / name).write_bytes(zstd.compress(blob, level=19))
        rows.append(dict(common, unit="tsdoc:" + u["unit"], tool="tsdoc", cpu_s=u["decl_cpu_s"],
                         refs_exit=0, refs_cpu_s=u["refs_cpu_s"], refs_wall_s=None,
                         refs_maxrss_bytes=None, self_key=c["key"], facts=name,
                         facts_digest=hashlib.sha256(blob).hexdigest(),
                         facts_part_digests={k: digest(v) for k, v in facts.items()},
                         facts_bytes=len(blob), facts_zst_bytes=(out_dir / name).stat().st_size,
                         counts=dict(u["counts"], pages=u["counts"]["entry_files"]),
                         entries=u["entries"], untyped_imports=u["untyped_imports"],
                         entry_patterns_not_enumerated=u["entry_patterns_not_enumerated"],
                         planned=u["planned"],
                         deep_import_only_files=sum(1 for f in u["files"]
                                                    if not f["entry_reachable"]),
                         material=c["material"]))
    for name, d in refused_direct:
        path = install["roots"][name]
        pkg = packages.get(path, {"name": name, "version": None, "kind": "unknown"})
        rows.append({"unit": "tsdoc:" + path, "tool": "tsdoc", "crate": name,
                     "package": {"kind": "refused", "name": name, "version": pkg.get("version"),
                                 "integrity": pkg.get("integrity"),
                                 "admission": pkg.get("kind"), "path": path,
                                 "refused": "untyped: no declarations resolve; the consumer's "
                                            "compiler sees `any`"},
                     "key": None, "target": target, "crate_types": ["npm"], "exit": 0,
                     "cpu_s": 0.0, "externs": [], "extern_names": [], "facts": None,
                     "facts_error": "untyped", "direct": True, "direct_names": [name],
                     "entries": d["entries"], "material": None})
    summary = {"project": project.id, "config": config.id, "target": target,
               "scheme": keys.SCHEME, "typescript": ex["typescript"],
               "options": config.options_dict, "semantic_options": options,
               "env": env, "env_material": env_material,
               "lib_files": ex["lib_files"], "lib_cpu_s": lib_cpu,
               "plan": ex["plan"], "program": ex["program"], "facts_cpu_s": ex["facts_cpu_s"],
               "max_rss_bytes": ex["max_rss_bytes"],
               "install": {k: install[k] for k in ("lock_packages", "selected", "tarball_bytes",
                                                   "download_wall_s", "unpack_cpu_s")},
               "env_dep_findings": [], "units": rows}
    (out_dir / "units.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    return summary


def main(only=None):
    corpus = manifest.load_corpus()
    for project, config in corpus.runs():
        key = f"{project.id}/{config.id}"
        if only and project.id not in only and key not in only:
            continue
        run = paths.RUNS / project.id / config.id
        if not (run / "run.json").is_file():
            print(f"facts {key}: not extracted", file=sys.stderr)
            continue
        if json.loads((run / "run.json").read_text())["exit"] != 0:
            print(f"facts {key}: extraction failed; no facts", flush=True)
            continue
        s = extract_run(project, config)
        docs = [u for u in s["units"] if u["tool"] == "tsdoc"]
        ok = sum(1 for u in docs if u.get("facts"))
        amb = sum(1 for u in docs if u.get("ambient"))
        print(f"facts {key}: {ok}/{len(docs)} units with facts; {amb} env contributors; "
              f"env {s['env'][:12]}", flush=True)
