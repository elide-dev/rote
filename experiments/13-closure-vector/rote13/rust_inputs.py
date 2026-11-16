"""Rust inputs (`build`, producer side and ground truth; never read by the client step).

Published tables (build/tables/rust/):
  releases.json.zst      per release (name@version): the registry index row
                         (deps, features, features2) and lib name / proc-macro /
                         build-script from the release's own published Cargo.toml
  cfgs.json              `rustc --print cfg` per triple (toolchain table)
  build-outputs.json.zst outputs of build-script runs observed in 00's producer
                         runs, keyed (release, platform, features)

Client files (build/clients/rust/<project>__<config>/): the consumer's own
Cargo.toml and Cargo.lock (from the published .crate 00 verified) and the
configuration request (target, features, no-default-features).

Ground truth (build/truth/rust/<project>__<config>.json): the units Cargo
planned in 00's consumer run (registry lib units: release, platform,
features, `--extern` releases, build-script outputs) and 00's baseline costs.
"""

import glob
import json
import os
import shutil
import sys
import tomllib

from . import cargo, common

ROOT = common.EXP00 / "build"
REG = ROOT / "cargo-home" / "registry"
OUT = common.TABLES / "rust"


def _import_00():
    sys.dont_write_bytecode = True
    if str(common.EXP00) not in sys.path:
        sys.path.insert(0, str(common.EXP00))
    from rote00 import buildscripts  # noqa: PLC0415
    return buildscripts


def require():
    common.require([ROOT / "facts", ROOT / "projects", ROOT / "producer" / "facts",
                    REG / "index", REG / "src"], common.MAKE_00["rust"])


def corpus():
    return tomllib.loads((common.EXP00 / "corpus" / "projects-v1.toml").read_text())


def configs():
    for p in corpus()["project"]:
        for c in p["config"]:
            yield p, c


def index_cache_path(name):
    n = name.lower()
    base = next(iter(glob.glob(str(REG / "index" / "*" / ".cache"))))
    if len(n) <= 2:
        return os.path.join(base, str(len(n)), n)
    if len(n) == 3:
        return os.path.join(base, "3", n[0], n)
    return os.path.join(base, n[:2], n[2:4], n)


def read_index_cache(name):
    """Cargo's index cache file: u8 version, u32 index version, revision NUL, (version NUL json NUL)*."""
    path = index_cache_path(name)
    if not os.path.isfile(path):
        return None
    data = open(path, "rb").read()
    parts = data[5:].split(b"\0")
    rows = {}
    for i in range(1, len(parts) - 1, 2):
        try:
            rows[parts[i].decode()] = json.loads(parts[i + 1])
        except (ValueError, UnicodeDecodeError):
            continue
    return rows


def crate_facts(name, version):
    srcs = glob.glob(str(REG / "src" / "*" / f"{name}-{version}" / "Cargo.toml"))
    if not srcs:
        return None
    d = os.path.dirname(srcs[0])
    m = tomllib.loads(open(srcs[0]).read())
    return cargo.manifest_facts(m, os.path.isfile(os.path.join(d, "build.rs")))


def build_tables(log=print):
    require()
    buildscripts = _import_00()
    OUT.mkdir(parents=True, exist_ok=True)
    # Every release any consumer lock names, plus every producer-plan lock.
    wanted = set()
    locks = glob.glob(str(ROOT / "projects" / "*" / "Cargo.lock"))
    locks += glob.glob(str(ROOT / "producer" / "plans" / "*" / "*" / "Cargo.lock"))
    for f in locks:
        _, pkgs = cargo.parse_lock(open(f).read())
        for (n, v), e in pkgs.items():
            if e["source"] == cargo.CRATES_IO:
                wanted.add((n, v))
    by_name = {}
    for n, _ in wanted:
        by_name.setdefault(n, None)
    releases, no_row, no_facts = {}, [], []
    for n in sorted(by_name):
        rows = read_index_cache(n) or {}
        for (nn, v) in sorted(x for x in wanted if x[0] == n):
            row = rows.get(v)
            if row is None:
                no_row.append(f"{nn}@{v}")
                continue
            facts = crate_facts(nn, v)
            if facts is None:
                # Not unpacked in 00 (never compiled there, e.g. other-OS crates):
                # published facts unknown here; marked so the client can count use.
                facts = {"lib_name": nn.replace("-", "_"), "proc_macro": False,
                         "build_script": False, "links": row.get("links"), "unknown": True}
                no_facts.append(f"{nn}@{v}")
            releases[f"{nn}@{v}"] = cargo.index_row_to_release(row, facts)
    sizes = {"releases": common.zsave(OUT / "releases.json.zst", releases)}
    # Toolchain table.
    cfgs = {}
    for f in sorted(glob.glob(str(ROOT / "runs" / "*" / "*" / "run.json"))):
        for t, lines in (json.loads(open(f).read()).get("target_cfgs") or {}).items():
            if t in cfgs and cfgs[t] != lines:
                raise SystemExit(f"target cfgs for {t} differ between runs")
            cfgs[t] = lines
    common.save_json(OUT / "cfgs.json", cfgs)
    # Build-script outputs from producer runs (00's own matcher).
    outputs, conflicts, n_runs = {}, 0, 0
    for uf in sorted(glob.glob(str(ROOT / "producer" / "facts" / "*" / "*" / "units.json"))):
        rid, pid = uf.split(os.sep)[-3:-1]
        ugf = ROOT / "producer" / "runs" / rid / pid / "unit-graph.json"
        if not ugf.is_file():
            continue
        rows = json.loads(open(uf).read()).get("units") or []
        graph = json.loads(ugf.read_text())
        for b in buildscripts.runs(graph, rows, None):
            if b["outputs"] is None or b["package"]["kind"] != "registry":
                continue
            n_runs += 1
            k = cargo.build_output_key(f"{b['package']['name']}@{b['package']['version']}",
                                       b["platform"], b["features"])
            if k in outputs and outputs[k] != b["outputs"]:
                conflicts += 1
                outputs[k] = "conflict"
            else:
                outputs.setdefault(k, b["outputs"])
    outputs = {k: v for k, v in outputs.items() if v != "conflict"}
    sizes["build_outputs"] = common.zsave(OUT / "build-outputs.json.zst", outputs)
    stats = {"releases": len(releases), "no_index_row": no_row, "no_manifest_facts": len(no_facts),
             "build_output_rows": len(outputs), "build_output_runs": n_runs,
             "build_output_conflicts_dropped": conflicts, "bytes": sizes,
             "triples": sorted(cfgs)}
    log(f"rust tables: {len(releases)} releases ({len(no_facts)} without unpacked manifest), "
        f"{len(outputs)} build-output rows ({conflicts} conflicting keys dropped)")
    return stats


def build_clients_and_truth(log=print):
    buildscripts = _import_00()
    base = baselines()
    n = 0
    for p, c in configs():
        pid = f"{p['name']}-{p['version']}"
        cid = f"{pid}__{c['id']}"
        facts = ROOT / "facts" / pid / c["id"] / "units.json"
        if not facts.is_file():
            continue
        d = json.loads(facts.read_text())
        if not d.get("units") or (base.get(f"{pid}/{c['id']}") or {}).get("status") != "ok":
            continue  # 00 could not build this configuration (no ground truth)
        cdir = common.CLIENTS / "rust" / cid
        cdir.mkdir(parents=True, exist_ok=True)
        for f in ("Cargo.toml", "Cargo.lock"):
            shutil.copyfile(ROOT / "projects" / pid / f, cdir / f)
        common.save_json(cdir / "request.json", {
            "target": c["target"], "features": c.get("features", []),
            "no_default_features": c.get("no_default_features", False)})
        rows = d["units"]
        by_key = {r["key"]: r for r in rows}
        units = []
        for r in rows:
            pkg = r.get("package") or {}
            if pkg.get("kind") != "registry" or r.get("tool") != "rustc":
                continue
            if (r.get("crate") or "").startswith("build_script_") or buildscripts.is_probe(r):
                continue
            if not set(r.get("crate_types") or ()) & {"lib", "rlib", "proc-macro"}:
                continue
            ext = sorted({(nm, f"{by_key[k]['package']['name']}@{by_key[k]['package']['version']}")
                          for nm, k in zip(r.get("extern_names") or [], r.get("externs") or [])
                          if k in by_key and (by_key[k].get("package") or {}).get("kind") == "registry"})
            units.append({"release": f"{pkg['name']}@{pkg['version']}", "platform": r["target"],
                          "features": buildscripts.features_of(r), "externs": ext,
                          "outputs": buildscripts.outputs_of(r)})
        docs = sorted({r["release_identity"] for r in rows if r.get("tool") == "rustdoc"
                       and (r.get("package") or {}).get("kind") == "registry"})
        common.save_json(common.TRUTH / "rust" / f"{cid}.json",
                         {"config": f"{pid}/{c['id']}", "units": units, "documented": docs,
                          "baseline": base.get(f"{pid}/{c['id']}")})
        n += 1
    log(f"rust clients: {n} configurations")
    return n


def baselines():
    """00's per-configuration baseline CPU and measured context establishment."""
    res = sorted(glob.glob(str(common.EXP00 / "results" / "*" / "backfill-summary.json")))
    if not res:
        return {}
    d = json.loads(open(res[-1]).read())
    out = {}
    for r in d["runs"]:
        w = ((r.get("candidates") or {}).get("backfill") or {}).get("work")
        if not w:
            out[r["run"]] = {"status": r.get("status")}
            continue
        out[r["run"]] = {"source": common.rel(res[-1]), "status": r.get("status"),
                         "baseline_cpu_s": w["declaration"]["base_cpu_s"],
                         "baseline_references_cpu_s": w["references"]["base_cpu_s"],
                         "context_establishment_cpu_s": w["context_establishment_cpu_s"],
                         "context_components": w["context_components"],
                         "planning_cpu_s": r.get("planning_cpu_s")}
    return out


def load_tables():
    return {"releases": common.zload(OUT / "releases.json.zst"),
            "cfgs": json.loads((OUT / "cfgs.json").read_text()),
            "build_outputs": common.zload(OUT / "build-outputs.json.zst")}
