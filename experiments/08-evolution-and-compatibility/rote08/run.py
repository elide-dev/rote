"""`make run`: the compatibility matrix on 00's real facts, toolchain churn, cost model.

Writes results/<utc>-<commit>/{summary.json, report.md, inventory.json, raw.json.zst}.
Exits nonzero after writing the report if a non-control client gave a wrong
answer, a false completeness claim, an unexpected refusal or a wrong reason; if
the discovery index diverged from a clean rebuild; if the inventory's refusals
differed from the policy's; or if a known-unsound control was not caught.
"""

import json
import os
import platform
import random
import resource
import subprocess
import sys
import time
import unittest
from collections import Counter
from compression import zstd
from datetime import datetime, timezone

from . import churn, config, cost, extract, paths, queries, report, toolchain_axis
from .matrix import Run
from .model import Refusal, SPECS, open_object
from .oracle import FAILURES, load_matrix
from .sources import SCHEME, load_00
from .support import POLICY, Policy

UNMEASURED = [
    ("Embedding generations (incompatible vectors)",
     "no search projection or embedding profile is enabled at launch; 07 owns projections"),
    ("Native IDE adapters (INTEROP-2/4/7, .ijx)",
     "no consumer identified; the briefing admits adapters only with a consumer"),
    ("A second context-key scheme on real data",
     "no successor to invocation-closure-v1 is specified (00's evaluation-v2 projection "
     "is a candidate only); key-scheme isolation is covered by fixtures"),
    ("Codec and hash decisions (DEC-1, DEC-2)",
     "encoding is placeholder-json-v0 and the algorithm migration uses sha256 -> "
     "blake2b-256 as stand-ins; byte figures are placeholder bytes"),
    ("Real version bumps of a package between releases",
     "00 pins one lockfile per project; the evolution here is of schemas, resolver, "
     "algorithm and toolchain over fixed package versions (04 covers update convergence)"),
    ("New type forms on real data",
     "rust.decl@3 (new type form) and its lossy downconversion are fixture-only; every real "
     "kind is already in decl@1's enumeration"),
    ("Unknown required extensions and descriptors on real data",
     "fixture-only; no real fact needs an extension today"),
    ("Proof-coverage changes (PROOF-7 machine-checked claims)",
     "no machine-checked proofs exist; the inventory lists executable references, "
     "conformance vectors and differential checks only"),
    ("Toolchain axis beyond the bounded subset",
     "3 host configurations (118 paired units) of 00's 24; full-corpus CPU is extrapolated "
     "from the subset ratio"),
    ("Wall-clock migration time under load",
     "CPU is measured per stage in one process at nice 10 on a shared machine; no "
     "concurrent foreground queries"),
]


def environment(cfg, policy_digest, matrix_digest):
    def sh(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, check=True,
                                  cwd=paths.HERE).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    return {"commit": sh(["git", "rev-parse", "HEAD"]),
            "dirty": bool(sh(["git", "status", "--porcelain", "--", "."])),
            "os": platform.platform(), "machine": platform.machine(),
            "cpu": sh(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor(),
            "cpu_count": os.cpu_count(), "python": platform.python_version(),
            "config": cfg["_path"], "config_sha256": cfg["_sha256"],
            "policy_sha256": policy_digest, "matrix_sha256": matrix_digest,
            "nice": os.nice(0), "threads": 1, "loadavg_start": os.getloadavg(),
            "command": "make -C experiments/08-evolution-and-compatibility run"}


def choose_sets(units, cfg, seed):
    rng = random.Random(seed)
    per_pkg = Counter(u.pkg for u in units.values())
    pkgs = sorted(per_pkg)
    A = max(pkgs, key=lambda p: (per_pkg[p], p))
    rest = [p for p in pkgs if p != A]
    B = rng.choice(rest)
    shuffled = sorted(pkgs)
    rng.shuffle(shuffled)
    H = sorted(shuffled[:int(len(shuffled) * cfg["sets"]["upgraded_first_share"])])
    H1 = sorted(H[:int(len(H) * cfg["sets"]["annotated_first_share"])])
    return {"H": H, "H1": H1, "A": A, "B": B,
            "A_units": per_pkg[A], "B_units": per_pkg[B]}


def validation_pass(run):
    """Strictly open every served object of the replaced/new schemas; CPU per schema."""
    spec_of = run.spec_of()
    out = {}
    served = set(run.disc.refs)
    for oid in sorted(served):
        name = spec_of.get(oid)
        if name not in ("rust.decl@1", "rust.decl@2", "rust.deprecation@1", "rust.bindings@2"):
            continue
        data = run.inv.store.get(oid)
        t0 = time.process_time()
        try:
            open_object(oid, data, frozenset({"sha256", "blake2b-256"}), frozenset(SPECS))
            ok = True
        except Refusal:
            ok = False
        entry = out.setdefault(name, {"objects": 0, "raw_bytes": 0, "cpu_s": 0.0, "invalid": 0})
        entry["objects"] += 1
        entry["raw_bytes"] += len(data)
        entry["cpu_s"] += time.process_time() - t0
        entry["invalid"] += not ok
    return out


def conformance_vectors():
    suite = unittest.defaultTestLoader.discover(str(paths.HERE / "tests"),
                                                top_level_dir=str(paths.HERE))
    ids = []

    def walk(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                ids.append(t.id())
    walk(suite)
    return sorted(ids)


def main():
    paths.require_00()
    cfg = config.evaluation()
    policy = Policy.load()
    matrix = load_matrix()
    env = environment(cfg, config.digest_of(POLICY), config.digest_of(paths.CONFIG / "matrix-v1.toml"))
    started = time.time()
    tcs = {t["role"]: t["rustup"] for t in cfg["toolchains"]}
    base, prev = tcs["baseline"], tcs["previous"]

    # ---------------------------------------------------------------- real matrix
    units, views, inputs, rows = load_00(base)
    by_self = {u.self_key: u for u in units.values()}
    exp00_total_cpu = 0.0
    for uj in sorted(paths.EXP00_FACTS.glob("*/*/units.json")):
        data = json.loads(uj.read_bytes())
        exp00_total_cpu += sum(r["cpu_s"] for r in data["units"]) + \
            sum(r.get("refs_cpu_s") or 0 for r in data["units"])
    units_cpu = {"declarations": sum(u.cpu["declarations"] for u in units.values()),
                 "references": sum(u.cpu["references"] for u in units.values())}
    seed = cfg["matrix"]["seed"]
    sets = choose_sets(units, cfg, seed)
    print(f"matrix: {len(units)} units, {len(views)} views; A={sets['A']} "
          f"({sets['A_units']} units), B={sets['B']}", flush=True)
    t0 = time.process_time()
    qs, prof = queries.make(units, views, cfg["queries"], seed, by_self)
    query_cpu = time.process_time() - t0
    print(f"matrix: {len(qs)} queries ({query_cpu:.0f}s CPU to sample)", flush=True)
    run = Run(units, by_self, matrix, policy, qs, SCHEME, base,
              cfg["matrix"]["decoder_cache_objects"])
    validation = {}

    def on_snapshot(name, res):
        if name == "S3":
            validation.update(validation_pass(run))
        fails = {c: r["failures"] for c, r in res["clients"].items()}
        caught = {c: r["caught"] for c, r in res["controls"].items()}
        print(f"snapshot {name}: failures {fails} controls caught {caught} "
              f"({res['eval_wall_s']:.0f}s)", flush=True)

    run.drive({k: sets[k] for k in ("H", "H1", "A", "B")}, cfg["matrix"]["batch"], on_snapshot)
    run.prod.reports["old_algorithm_links"] = run.prod.reports.get("old_algorithm_links", 0)

    # ---------------------------------------------------------------- toolchain axis
    configs = cfg["toolchain_subset"]["configs"]
    have = all((extract.tree(t) / "facts" / c / "units.json").is_file()
               for t in (base, prev) for c in configs)
    if have:
        repro = churn.reproduction(extract.tree(base) / "repro-facts", configs)
        repro_raw = churn.reproduction(extract.tree(base) / "facts", configs)
        ch = churn.compare(extract.tree(base) / "facts", extract.tree(prev) / "facts", configs)
        tc_matrix = toolchain_axis.run(matrix, policy, base, prev, configs,
                                       cfg["toolchain_queries"], seed)
        print(f"toolchain: {ch['pairs']} paired units; facts equal {ch['share']['facts_equal']:.3f} "
              f"(modulo keys {ch['share_modulo_keys']['facts_equal']:.3f}); reproduction of 00 "
              f"exact={repro['exact']}", flush=True)
    else:
        repro = repro_raw = ch = tc_matrix = None
        print("toolchain: subset not extracted; axis reported unmeasured", flush=True)

    # ---------------------------------------------------------------- verdicts
    correctness = Counter()
    for res in run.snapshots.values():
        for r in res["clients"].values():
            for c in r["verdicts"].values():
                for v, n in c.items():
                    correctness[v] += n
    controls = {"naive": sum(r["controls"]["naive"]["caught"] for r in run.snapshots.values())}
    tc_index = 0
    if tc_matrix:
        for dep in tc_matrix["deployments"].values():
            tc_index += dep["index_mismatches"]
            for r in dep["clients"].values():
                for c in r["verdicts"].values():
                    for v, n in c.items():
                        correctness[v] += n
        controls["nearby"] = tc_matrix["deployments"]["PT1"]["controls"]["nearby"]["caught"]
    correctness["index_mismatches"] = sum(t["index_mismatches"] for t in run.transitions) + tc_index
    correctness["policy_violations"] = sum(1 for m in run.integrity
                                           if "incremental index" not in m)
    correctness["controls_detected"] = all(n > 0 for n in controls.values()) and \
        len(controls) == (2 if tc_matrix else 1)
    invalid = sum(v["invalid"] for v in validation.values())
    cm = cost.model(cfg, matrix, run.snapshots, run.prod.cpu, validation, units_cpu,
                    exp00_total_cpu, ch)
    cm["candidates"]["E3"]["old_algorithm_links_left"] = run.prod.reports["old_algorithm_links"]
    size = {"combinations": max(cm["active_combinations_by_snapshot"].values())
            * max(1, len(policy.toolchains)),
            "variants_per_unit": max(cm["max_active_variants_per_unit_by_snapshot"].values())}
    verdicts = cost.budgets(cfg, cm, correctness, size)
    decisions = cost.decide(cfg, cm, verdicts)

    env["elapsed_s"] = time.time() - started
    env["loadavg_end"] = os.getloadavg()
    env["peak_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    env["queries"] = len(qs)
    env["query_sampling_cpu_s"] = query_cpu
    env["toolchains"] = cfg["toolchains"]
    integrity = list(run.integrity)
    if invalid:
        integrity.append(f"{invalid} served objects failed strict validation")
    if tc_matrix and tc_matrix["deployments"]["PT1"]["refused"]:
        integrity.append("toolchain deployment refused a publication")
    for k in FAILURES:
        if correctness[k]:
            integrity.append(f"{correctness[k]} {k} verdicts from non-control clients")
    if not correctness["controls_detected"]:
        integrity.append(f"a known-unsound control was not caught: {controls}")

    summary = {
        "experiment": "08-evolution-and-compatibility",
        "contract": {"revision": cfg["revision"], "status": cfg["status"],
                     "scored": cfg["status"] == "frozen"},
        "environment": env,
        "inputs": {"exp00_facts_sha256": inputs, "units": len(units), "views": len(views),
                   "policy": policy.revision, "matrix": matrix["revision"],
                   "spec_ids": SPECS},
        "sets": sets,
        "transitions": run.transitions,
        "snapshots": run.snapshots,
        "controls_caught": controls,
        "correctness": dict(correctness),
        "producer": {"cpu_s": dict(run.prod.cpu), "counts": dict(run.prod.counts),
                     "reports": dict(run.prod.reports)},
        "decoder": {"opened": run.evaluator.decoder.opened,
                    "opened_bytes": run.evaluator.decoder.opened_bytes},
        "validation": validation,
        "toolchain": {"reproduction_of_00": repro, "reproduction_of_00_as_extracted": repro_raw,
                      "shim_injected_env": list(extract.SHIM_INJECTED),
                      "churn": ch, "matrix": tc_matrix} if ch else None,
        "cost": cm,
        "budgets": verdicts,
        "decisions": decisions,
        "unmeasured": [{"item": a, "reason": b} for a, b in UNMEASURED],
        "integrity_failures": integrity,
    }
    inventory = report.inventory(summary, cfg, policy, matrix, conformance_vectors())
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True, exist_ok=True)
    raw = {"churn_units": ch["units"] if ch else None}
    if ch:
        ch = dict(ch)
        summary["toolchain"]["churn"] = {k: v for k, v in ch.items() if k != "units"}
    (out / "raw.json.zst").write_bytes(zstd.compress(json.dumps(raw, default=str).encode(), 10))
    (out / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True, default=str) + "\n")
    (out / "inventory.json").write_text(json.dumps(inventory, indent=1, sort_keys=True) + "\n")
    (out / "report.md").write_text(report.render(summary))
    print(f"wrote {out.relative_to(paths.HERE)}/report.md", flush=True)
    if integrity:
        print("integrity/correctness failures (recorded in the report):", file=sys.stderr)
        for m in integrity:
            print(f"  {m}", file=sys.stderr)
        raise SystemExit(1)
