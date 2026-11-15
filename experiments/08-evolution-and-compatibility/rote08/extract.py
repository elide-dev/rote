"""Extract the toolchain-axis subset under every pinned toolchain with 00's own code.

For each toolchain and subset configuration, one cold, offline `cargo doc`
routes every rustc/rustdoc call through experiment 00's recording wrapper
(`rote00/wrapper.py`, executed read-only). Keys and facts are then derived with
00's `rote00.keys` and `rote00.facts` functions, into a 00-shaped tree:

  build/extract/<toolchain>/runs/<project>/<config>/...    raw records
  build/extract/<toolchain>/facts/<project>/<config>/units.json + <key>.json.zst

Only the toolchain differs between the two trees, so any key or fact
difference is caused by the compiler version (and its Cargo). The baseline
tree must reproduce 00's own keys and facts for the same configurations; that
is checked in `make run` (rote08/churn.py).
"""

import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from compression import zstd

from . import config, fetch, paths, toolchain

sys.path.insert(0, str(paths.EXP00))
from rote00 import facts as f00, keys as k00  # noqa: E402  (read-only import of experiment 00)

HOST = "aarch64-apple-darwin"


def tree(tc_name):
    return paths.EXTRACT / tc_name


def _shims():
    shim_dir = paths.BUILD / "shims"
    shim_dir.mkdir(parents=True, exist_ok=True)
    shims = {}
    for tool in ("rustc", "rustdoc"):
        shim = shim_dir / f"{tool}-wrapper"
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{paths.EXP00_WRAPPER}" '
                        f'{tool} "$@"\n')
        shim.chmod(0o755)
        shims[tool] = shim
    return shims


def _base_env(tc):
    env = fetch.cargo_env()
    env["RUSTUP_TOOLCHAIN"] = tc.name
    env["RUSTC"] = tc.rustc
    env["CARGO_TERM_COLOR"] = "never"
    env["CARGO_INCREMENTAL"] = "0"
    return env


def _normalization(tc, project_dir, target_dir, run_dir):
    sysroot = subprocess.run([tc.rustc, "--print", "sysroot"], capture_output=True, text=True,
                             check=True).stdout.strip()
    pairs = [(str(target_dir), "$TARGET"), (str(run_dir), "$RUN"), (str(project_dir), "$PROJECT"),
             (str(paths.CARGO_HOME / "registry" / "src"), "$REGISTRY"),
             (str(paths.CARGO_HOME), "$CARGO_HOME"), (sysroot, "$SYSROOT")]
    return sorted(pairs, key=lambda p: len(p[0]), reverse=True)


def _cargo_args(cfg):
    args = ["--target", cfg["target"]]
    if cfg.get("no_default_features"):
        args.append("--no-default-features")
    if cfg.get("features"):
        args += ["--features", ",".join(cfg["features"])]
    return args


def run_one(tc, shims, project, cfg, jobs):
    """Mirror of 00's rote00/extract.py run_rustdoc, with this experiment's paths."""
    project_dir = paths.PROJECTS / project
    run_dir = tree(tc.name) / "runs" / project / cfg["id"]
    target_dir = run_dir / "target-doc"
    log_dir, doc_out, refs_out = run_dir / "invocations", run_dir / "rustdoc-json", \
        run_dir / "rustdoc-html"
    shutil.rmtree(run_dir, ignore_errors=True)
    for d in (log_dir, doc_out, refs_out):
        d.mkdir(parents=True)
    env = _base_env(tc)
    env.update({
        "CARGO_TARGET_DIR": str(target_dir),
        "RUSTC_WRAPPER": str(shims["rustc"]),
        "RUSTDOC": str(shims["rustdoc"]),
        "ROTE00_LOG": str(log_dir),
        "ROTE00_DOC_OUT": str(doc_out),
        "ROTE00_REFS_OUT": str(refs_out),
        "ROTE00_REAL_RUSTDOC": tc.rustdoc,
        "ROTE00_NORMALIZE": json.dumps(_normalization(tc, project_dir, target_dir, run_dir)),
    })
    cmd = [tc.cargo, "doc", "--locked", "--offline", "-j", str(jobs), *_cargo_args(cfg)]
    t0 = time.perf_counter()
    with open(run_dir / "cargo-doc.log", "wb") as log:
        child = subprocess.Popen(cmd, cwd=project_dir, env=env, stdout=log,
                                 stderr=subprocess.STDOUT)
        _, status, usage = os.wait4(child.pid, 0)
    result = {"cmd": [str(c) for c in cmd], "exit": os.waitstatus_to_exitcode(status),
              "wall_s": time.perf_counter() - t0, "user_s": usage.ru_utime,
              "sys_s": usage.ru_stime, "maxrss_bytes": usage.ru_maxrss, "base_env": env}
    for raw in doc_out.rglob("*.json"):
        raw.with_suffix(".json.zst").write_bytes(zstd.compress(raw.read_bytes(), level=9))
        raw.unlink()
    env_deps = {}
    for dep_info in target_dir.rglob("*.d"):
        lines = [l[len("# env-dep:"):] for l in dep_info.read_text(errors="replace").splitlines()
                 if l.startswith("# env-dep:")]
        if lines:
            env_deps[str(dep_info)] = lines
    (run_dir / "env-deps.json").write_text(json.dumps(env_deps, indent=1, sort_keys=True))
    for unit in refs_out.iterdir():
        for child in unit.iterdir():
            if child.name != "src":
                shutil.rmtree(child) if child.is_dir() else child.unlink()
    shutil.rmtree(target_dir, ignore_errors=True)
    record = {"project": project, "config": cfg["id"], "target": cfg["target"],
              "toolchain": {"toolchain": tc.name, "rustc": tc.rustc_vv}, "rustdoc": result}
    (run_dir / "run.json").write_text(json.dumps(record, indent=1))
    return run_dir, record


# Variables the /bin/sh shim and macOS inject into every compiler invocation.
# 00's original (full-environment) run saw them in its base environment, so its
# keys treated them as ambient; with an allowlisted base environment they become
# key material. `repro` re-derives keys with exactly these dropped, to check that
# nothing else separates this harness from 00's recorded keys and facts.
SHIM_INJECTED = ("SHLVL", "__CF_USER_TEXT_ENCODING")


def derive_facts(tc, project, cfg, run_dir, run, out_name="facts", drop_env=()):
    """Mirror of 00's rote00/facts.py load_run + extract_run, with this experiment's paths."""
    base_env = run["rustdoc"]["base_env"]
    norm = k00.normalizer(json.loads(base_env["ROTE00_NORMALIZE"]))
    checksums = k00.lock_checksums(str(paths.PROJECTS / project))
    records = [json.load(open(f)) for f in sorted(glob.glob(str(run_dir / "invocations" / "*.json")))]
    for r in records:
        for var in drop_env:
            r["env"].pop(var, None)
    units = [k00.parse(r, norm, checksums, project, HOST, base_env) for r in records]
    units = [u for u in units if u.crate_name and u.crate_name != "___"]
    env_deps = json.loads((run_dir / "env-deps.json").read_text())
    unmatched = k00.attach_env_deps(units, env_deps, norm)
    producers = k00.compute(units, run["toolchain"]["rustc"])
    artifact_keys = {os.path.basename(p): u.key for p, u in producers.items()}
    abs_keys = {p: u.key for p, u in producers.items()}
    out_dir = tree(tc.name) / out_name / project / cfg["id"]
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True)
    rustc_by_ident = {}
    for u in units:
        if u.tool == "rustc":
            rustc_by_ident.setdefault(k00.unit_ident(u), []).append(u)
    rows = []
    for u in units:
        rec = u.record
        row = {"unit": u.id, "tool": u.tool, "crate": u.crate_name, "package": u.package,
               "key": u.key, "target": u.material["target"],
               "crate_types": u.material["crate_types"], "exit": rec["exit"],
               "wall_s": rec["wall_s"], "cpu_s": rec["user_s"] + rec["sys_s"],
               "maxrss_bytes": rec["maxrss_bytes"],
               "externs": [abs_keys.get(p, "builtin" if p is None else "unproduced")
                           for _, p in u.externs],
               "material": u.material}
        if u.tool == "rustdoc" and rec.get("doc_out"):
            refs = rec.get("refs") or {}
            row["refs_exit"] = refs.get("exit")
            row["refs_cpu_s"] = (refs.get("user_s") or 0) + (refs.get("sys_s") or 0)
            json_files = glob.glob(os.path.join(run_dir, "rustdoc-json", u.id, "*.json.zst"))
            if rec["exit"] != 0 or len(json_files) != 1:
                row["facts"] = None
                row["facts_error"] = "rustdoc failed or produced no JSON"
                rows.append(row)
                continue
            data = json.loads(zstd.decompress(open(json_files[0], "rb").read()))
            ext = {abs_keys.get(p, p) for _, p in u.externs if p}
            matches = [m for m in rustc_by_ident.get(k00.unit_ident(u), [])
                       if {abs_keys.get(p, p) for _, p in m.externs if p} == ext]
            if len(matches) != 1 and u.package.get("kind") == "private":
                matches = [u]
            if len({m.key for m in matches}) != 1:
                raise SystemExit(f"{tc.name} {project}/{cfg['id']}: {u.crate_name} matches "
                                 f"{len(matches)} rustc units; cannot name local targets")
            self_key = matches[0].key
            out_dir_env = rec["env"].get("OUT_DIR")
            unit_norm = norm if not out_dir_env else \
                (lambda t, o=out_dir_env: norm(t.replace(o, "$OUT_DIR")))
            doc = f00.Doc(data, unit_norm, abs_keys)
            src_dir = os.path.dirname(u.material["sources"][0])
            decl = f00.declarations(doc)
            names, unresolved = f00.exports(doc)
            occ = []
            if refs.get("exit") == 0:
                occ, _ = f00.references(refs["out"], u.crate_name, self_key, artifact_keys,
                                        f00.local_targets(doc), unit_norm, src_dir)
            facts = {"declarations": decl, "exports": names, "unresolved_exports": unresolved,
                     "references": occ if refs.get("exit") == 0 else None}
            blob = f00.canonical_bytes(facts)
            name = f"{u.key}.json.zst"
            (out_dir / name).write_bytes(zstd.compress(blob, level=19))
            row.update({"self_key": self_key, "facts": name,
                        "facts_digest": hashlib.sha256(blob).hexdigest(),
                        "facts_part_digests": {k: f00.digest(v) for k, v in facts.items()},
                        "facts_bytes": len(blob),
                        "rustdoc_format_version": data.get("format_version"),
                        "counts": {"declarations": len(decl), "exports": len(names),
                                   "references": len(occ)}})
        rows.append(row)
    summary = {"project": project, "config": cfg["id"], "target": cfg["target"],
               "toolchain": tc.name,
               "cargo": {k: run["rustdoc"][k] for k in ("exit", "wall_s", "user_s", "sys_s",
                                                       "maxrss_bytes")},
               "env_dep_findings": f00.env_dep_audit(unmatched, norm), "units": rows}
    (out_dir / "units.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    return summary


def main():
    paths.require_00()
    tcs = toolchain.require_all()
    cfg = config.evaluation()["toolchain_subset"]
    shims = _shims()
    for tc in tcs:
        for project, _, pcfg in fetch.subset():
            if not (paths.PROJECTS / project / "Cargo.toml").is_file():
                raise SystemExit(f"{project} is not staged; run `make build` first")
            done = [tree(tc.name) / name / project / pcfg["id"] / "units.json"
                    for name in (("facts", "repro-facts") if tc.role == "baseline" else ("facts",))]
            if all(p.is_file() for p in done):
                print(f"extract {tc.name} {project}/{pcfg['id']}: already complete", flush=True)
                continue
            print(f"extract {tc.name} {project}/{pcfg['id']}: cargo doc -j {cfg['jobs']}",
                  flush=True)
            run_dir, run = run_one(tc, shims, project, pcfg, cfg["jobs"])
            print(f"extract {tc.name} {project}/{pcfg['id']}: exit {run['rustdoc']['exit']} "
                  f"in {run['rustdoc']['wall_s']:.0f}s", flush=True)
            summary = derive_facts(tc, project, pcfg, run_dir, run)
            docs = [u for u in summary["units"] if u["tool"] == "rustdoc"]
            print(f"facts {tc.name} {project}/{pcfg['id']}: "
                  f"{sum(1 for u in docs if u.get('facts'))}/{len(docs)} documented units",
                  flush=True)
            if tc.role == "baseline":
                derive_facts(tc, project, pcfg, run_dir, run, "repro-facts", SHIM_INJECTED)
