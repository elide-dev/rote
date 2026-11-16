"""Run the local baselines for each project configuration from a cold target directory.

One cold `cargo doc` per configuration drives both baselines through wrapper.py:
  * declaration/prefix: each rustdoc invocation with JSON output;
  * references: the identical invocation replayed immediately as HTML with
    --generate-link-to-definition (compiler-resolved source links).
Every rustc/rustdoc invocation is recorded with its exact inputs and timings.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from compression import zstd

from . import fetch, manifest, paths, toolchain

WRAPPER = paths.HERE / "rote00" / "wrapper.py"
HOST = "aarch64-apple-darwin"


def target_cfgs(tc, triples):
    """`rustc --print cfg --target <triple>`: what a crate's cfgs can observe per target."""
    return {t: subprocess.run([tc.rustc, "--print", "cfg", "--target", t], capture_output=True,
                              text=True, check=True).stdout.splitlines() for t in triples}


def _shims(tc):
    shim_dir = paths.BUILD / "shims"
    shim_dir.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    shims = {}
    for tool in ("rustc", "rustdoc"):
        shim = shim_dir / f"{tool}-wrapper"
        shim.write_text(f'#!/bin/sh\nexec "{python}" -I "{WRAPPER}" {tool} "$@"\n')
        shim.chmod(0o755)
        shims[tool] = shim
    return shims


def _timed(cmd, cwd, env, log_path, stderr_path=None):
    t0 = time.perf_counter()
    with open(log_path, "wb") as log, open(stderr_path or os.devnull, "wb") as err:
        child = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=log,
                                 stderr=err if stderr_path else subprocess.STDOUT)
        _, status, usage = os.wait4(child.pid, 0)
    return {
        "cmd": [str(c) for c in cmd],
        "exit": os.waitstatus_to_exitcode(status),
        "wall_s": time.perf_counter() - t0,
        "user_s": usage.ru_utime,
        "sys_s": usage.ru_stime,
        "maxrss_bytes": usage.ru_maxrss,
        "log": str(log_path.relative_to(paths.BUILD)),
    }


def _base_env(tc):
    env = fetch.cargo_env()
    env["RUSTUP_TOOLCHAIN"] = tc.name
    env["RUSTC"] = tc.rustc
    env["CARGO_TERM_COLOR"] = "never"
    env["CARGO_INCREMENTAL"] = "0"
    return env


def normalization(tc, project, target_dir, run_dir, src=None):
    """Machine-specific prefixes and their placeholders, longest first."""
    sysroot = subprocess.run([tc.rustc, "--print", "sysroot"], capture_output=True, text=True,
                             check=True).stdout.strip()
    registry_src = paths.CARGO_HOME / "registry" / "src"
    pairs = [(str(target_dir), "$TARGET"), (str(run_dir), "$RUN"),
             (str(src or paths.PROJECTS / project.id), "$PROJECT"),
             (str(registry_src), "$REGISTRY"),
             (str(paths.CARGO_HOME), "$CARGO_HOME"), (sysroot, "$SYSROOT")]
    return sorted(pairs, key=lambda p: len(p[0]), reverse=True)


def run_rustdoc(tc, shims, project, config, run_dir, src=None, doc_args=()):
    """One cold `cargo doc` of `src` (default: the project) through the wrappers.

    `doc_args` are added to the `cargo doc` and unit-graph commands only (the
    producer passes `-p <release> --no-deps`); consumers pass none.
    """
    target_dir = run_dir / "target-doc"
    log_dir = run_dir / "invocations"
    doc_out = run_dir / "rustdoc-json"
    refs_out = run_dir / "rustdoc-html"
    for d in (target_dir, log_dir, doc_out, refs_out):
        shutil.rmtree(d, ignore_errors=True)
    log_dir.mkdir(parents=True)
    doc_out.mkdir(parents=True)
    refs_out.mkdir(parents=True)
    env = _base_env(tc)
    env.update({
        "CARGO_TARGET_DIR": str(target_dir),
        "RUSTC_WRAPPER": str(shims["rustc"]),
        "RUSTDOC": str(shims["rustdoc"]),
        "ROTE00_LOG": str(log_dir),
        "ROTE00_DOC_OUT": str(doc_out),
        "ROTE00_REFS_OUT": str(refs_out),
        "ROTE00_REAL_RUSTDOC": tc.rustdoc,
        "ROTE00_NORMALIZE": json.dumps(normalization(tc, project, target_dir, run_dir, src)),
    })
    src = src or paths.PROJECTS / project.id
    # Cargo's unit graph: resolution and invocation planning without building.
    # Timed because evaluation-v2 charges a client for planning its build.
    graph_out = run_dir / "unit-graph.json"
    planning = _timed([tc.cargo, "-Zunstable-options", "doc", "--locked", "--offline",
                       "--unit-graph", *doc_args, *config.cargo_args()], src, _base_env(tc), graph_out,
                      run_dir / "unit-graph.log")
    result = _timed([tc.cargo, "doc", "--locked", "--offline", "--timings",
                     *doc_args, *config.cargo_args()], src, env, run_dir / "cargo-doc.log")
    # Cargo runs build scripts itself (not through the wrapper); its timing
    # report is the only record of their execution time.
    timing = sorted(target_dir.rglob("cargo-timing*.html"))
    if timing:
        shutil.copyfile(timing[-1], run_dir / "cargo-timing.html")
    # Keep raw rustdoc JSON for audit, compressed; facts are derived from it later.
    for raw in doc_out.rglob("*.json"):
        raw.with_suffix(".json.zst").write_bytes(zstd.compress(raw.read_bytes(), level=9))
        raw.unlink()
    # rustc records env vars read through env!/option_env! as `# env-dep:` lines.
    env_deps = {}
    for dep_info in target_dir.rglob("*.d"):
        if not dep_info.is_file():
            continue  # e.g. a `.ctags.d` directory inside a vendored C build
        lines = [l[len("# env-dep:"):] for l in dep_info.read_text(errors="replace").splitlines()
                 if l.startswith("# env-dep:")]
        if lines:
            env_deps[str(dep_info)] = lines
    (run_dir / "env-deps.json").write_text(json.dumps(env_deps, indent=1, sort_keys=True))
    # The references baseline needs only rendered source pages; drop the rest.
    for unit in refs_out.iterdir():
        for child in unit.iterdir():
            if child.name != "src":
                shutil.rmtree(child) if child.is_dir() else child.unlink()
    shutil.rmtree(target_dir, ignore_errors=True)
    result["base_env"] = env
    result["planning"] = planning
    return result


def main(only=None):
    tc = toolchain.require()
    corpus = manifest.load_corpus()
    shims = _shims(tc)
    for project, config in corpus.runs():
        key = f"{project.id}/{config.id}"
        if only and project.id not in only and key not in only:
            continue
        run_dir = paths.RUNS / project.id / config.id
        if (run_dir / "run.json").is_file():
            print(f"extract {key}: already complete", flush=True)
            continue
        run_dir.mkdir(parents=True, exist_ok=True)
        print(f"extract {key}: rustdoc", flush=True)
        record = {"project": project.id, "config": config.id, "target": config.target,
                  "features": list(config.features),
                  "no_default_features": config.no_default_features,
                  "toolchain": tc.identity(), "cpu_count": os.cpu_count(),
                  "paths": {"cargo_home": str(paths.CARGO_HOME),
                            "project": str(paths.PROJECTS / project.id),
                            "run": str(run_dir)}}
        record["target_cfgs"] = target_cfgs(tc, sorted({config.target, HOST}))
        record["rustdoc"] = run_rustdoc(tc, shims, project, config, run_dir)
        record["unit_graph"] = record["rustdoc"].pop("planning")
        print(f"extract {key}: exit {record['rustdoc']['exit']}", flush=True)
        (run_dir / "run.json").write_text(json.dumps(record, indent=1))
