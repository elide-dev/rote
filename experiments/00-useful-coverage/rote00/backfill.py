"""evaluation-v2 (Rust): the producer-backfill store, applicability and soundness.

The store holds what a registry-side producer extracted for every release in
the corpus closures (rote00/producer.py) under every producer profile. Nothing
in it comes from a consumer. A consumer unit is covered only where the
applicability rule `cargo-producer-apply-v1` holds (config/evaluation-v2.toml):
its interface-projected key (interface-projection-v1, computed by the client
over its own plan) equals the key the producer published for the same release
under some profile. Soundness is measured, not assumed: every dependency unit
of every configuration is compared, per fact part, with the producer's facts
under every profile, both named by release identity. Every difference is
attributed to the checks it fails; a difference where the rule holds is a
correctness failure.

Queries are v1's draw (same seed). Answers are computed over release-identity
facts on both sides, so a store answer is compared with the local answer of
the same configuration.
"""

import glob
import hashlib
import json
import os
import random
import re
import statistics
import time
from collections import Counter, defaultdict
from compression import zstd

from . import analyze, buildscripts, facts as factsmod, manifest, paths, producer, projection, v2

OPS = analyze.OPS
PARTS = ("declarations", "exports", "unresolved_exports", "references")
RULES = ("exact", "apply", "shallow")
CHECKS = ("A1 identity", "A2 toolchain", "A3 own inputs", "A3 env reads", "A4 features",
          "A5 build-script outputs", "A6 target", "A7 dependency versions",
          "A7 dependency contexts")
CAUSE = {
    "A1 identity": "identity",
    "A2 toolchain": "toolchain",
    "A3 own inputs": "own compiler inputs",
    "A3 env reads": "env reads (env!/option_env!)",
    "A4 features": "features (unification)",
    "A5 build-script outputs": "build-script outputs (cfgs, rustc-env, OUT_DIR)",
    "A6 target": "target (observed cfgs)",
    "A7 dependency versions": "dependency versions",
    "A7 dependency contexts": "dependency features/contexts",
}
FEATURE = 'feature="'


# ------------------------------------------------------------------ material split

def feature_cfgs(m):
    return sorted(c for c in m.get("cfgs", ()) if c.startswith(FEATURE))


def script_outputs(m):
    """What build scripts contribute: non-feature cfgs, rustc-env, OUT_DIR digest."""
    return {"cfgs": sorted(c for c in m.get("cfgs", ()) if not c.startswith(FEATURE)),
            "env": {k: v for k, v in sorted(m.get("env", {}).items())
                    if not k.startswith("CARGO_") and k != "OUT_DIR"},
            "out_dir_digest": m.get("out_dir_digest")}


def own_inputs(m):
    """Compiler inputs of the unit itself, other than features, scripts and target."""
    return {"tool": m.get("tool"), "crate_name": m.get("crate_name"),
            "crate_types": m.get("crate_types"), "edition": m.get("edition"),
            "codegen": m.get("codegen"), "other_args": m.get("other_args"),
            "sources": m.get("sources"),
            "env": {k: v for k, v in sorted(m.get("env", {}).items())
                    if k.startswith("CARGO_") or k == "OUT_DIR"}}


class Side:
    """One run's units with the lookups the checks need (consumer or producer)."""

    def __init__(self, rows, run, target_lines):
        self.rows = rows
        self.rustc = {r["key"]: r for r in rows if r["tool"] == "rustc"}
        self.toolchain = (run.get("toolchain") or {}).get("rustc")
        self.target_lines = target_lines
        self.names = frozenset(projection.cfg_name(l) for ls in target_lines.values()
                               for l in ls)
        self.ident = {r["key"]: factsmod.release_identity(r["package"], r["crate"])
                      for r in rows}

    def edges(self, row):
        names = row.get("extern_names") or [None] * len(row["externs"])
        return sorted([n or "", self.ident.get(k, k)] for n, k in zip(names, row["externs"]))

    def extern_pks(self, row):
        names = row.get("extern_names") or [None] * len(row["externs"])
        return sorted([n or "", self.ident.get(k, k),
                       (self.rustc[k]["projected_key"] if k in self.rustc else k)]
                      for n, k in zip(names, row["externs"]))

    def observed_target(self, row):
        m = row["material"]
        lines = self.target_lines.get(m["target"])
        pkg_dir = package_dir(row["package"])
        if lines is None or pkg_dir is None:
            return {"full": m["target"]}
        referenced = projection.scan_package(pkg_dir, self.names)
        return projection.project_material(m, lines, referenced)["target_projection"]


_REGISTRY_SRC = None


def package_dir(package):
    """Unpacked registry source of a release (shared by consumers and producer)."""
    global _REGISTRY_SRC
    if package.get("kind") != "registry":
        return None
    if _REGISTRY_SRC is None:
        _REGISTRY_SRC = sorted(glob.glob(str(paths.CARGO_HOME / "registry" / "src" / "*")))
    for root in _REGISTRY_SRC:
        d = os.path.join(root, f"{package['name']}-{package['version']}")
        if os.path.isdir(d):
            return d
    return None


def failing_checks(u, cs, p, ps):
    """Checks of cargo-producer-apply-v1 that consumer unit `u` fails against producer `p`.

    The rule itself is projected-key equality; this decomposition says which of
    its inputs differ. A7 versions and contexts are mutually exclusive.
    """
    mu, mp = u["material"], p["material"]
    fails = []
    if mu.get("package") != mp.get("package"):
        fails.append("A1 identity")
    if cs.toolchain != ps.toolchain:
        fails.append("A2 toolchain")
    if own_inputs(mu) != own_inputs(mp):
        fails.append("A3 own inputs")
    if sorted(mu.get("env_deps", ())) != sorted(mp.get("env_deps", ())):
        fails.append("A3 env reads")
    if feature_cfgs(mu) != feature_cfgs(mp):
        fails.append("A4 features")
    if script_outputs(mu) != script_outputs(mp):
        fails.append("A5 build-script outputs")
    if cs.observed_target(u) != ps.observed_target(p):
        fails.append("A6 target")
    if cs.edges(u) != ps.edges(p):
        fails.append("A7 dependency versions")
    elif cs.extern_pks(u) != ps.extern_pks(p):
        fails.append("A7 dependency contexts")
    return fails


def rules(u, p, fails):
    """Which rules admit producer unit `p` for consumer unit `u`.

    exact: equal exact keys. apply (cargo-producer-apply-v1): equal projected
    keys. shallow (reported only, not a candidate): every check but
    `A7 dependency contexts` holds.
    """
    return {"exact": u["key"] == p["key"],
            "apply": u["projected_key"] == p["projected_key"],
            "shallow": not [f for f in fails if f != "A7 dependency contexts"]}


def first_cause(fails):
    return next((c for c in CHECKS if c in fails), None)


# ------------------------------------------------------------------ store

class Store:
    """Producer outputs: plan, per (release, profile) run records, units, facts."""

    def __init__(self):
        self.plan = json.loads(producer.PLAN.read_text())
        self.profiles = [tuple(p) for p in self.plan["profiles"]]
        self.runs = {}
        self.units = {}
        self.sides = {}
        self._facts = {}
        for rid in self.plan["releases"]:
            for pid, _, _ in self.profiles:
                rpath = producer.run_dir(rid, pid) / "run.json"
                rec = json.loads(rpath.read_text()) if rpath.is_file() else \
                    {"status": "failed", "reason": "failed: not produced"}
                self.runs[(rid, pid)] = rec
                upath = producer.facts_dir(rid, pid) / "units.json"
                if upath.is_file():
                    self.units[(rid, pid)] = json.loads(upath.read_text())["units"]

    def unit(self, rid, pid):
        """The release's documented unit, when the run produced its facts."""
        if self.runs[(rid, pid)].get("status") != "ok":
            return None
        for u in self.units.get((rid, pid), ()):
            if u["tool"] == "rustdoc" and u.get("release_facts") \
                    and u["package"].get("kind") == "registry" \
                    and producer.release_id(u["package"]["name"],
                                            u["package"]["version"]) == rid:
                return u
        return None

    def side(self, rid, pid):
        k = (rid, pid)
        if k not in self.sides:
            rec = self.runs[k]
            self.sides[k] = Side(self.units.get(k, []), rec, rec.get("target_cfgs") or {})
        return self.sides[k]

    def facts_path(self, rid, pid):
        return producer.facts_dir(rid, pid) / self.unit(rid, pid)["release_facts"]

    def facts(self, rid, pid):
        k = (rid, pid)
        if k not in self._facts:
            self._facts[k] = json.loads(zstd.decompress(self.facts_path(rid, pid).read_bytes()))
        return self._facts[k]

    def manifest_bytes(self, rid):
        return sum(self.runs[(rid, pid)].get("manifest_zst_bytes") or 0
                   for pid, _, _ in self.profiles)


def load_release(run, unit):
    path = factsmod.FACTS / run["project"] / run["config"] / unit["release_facts"]
    return json.loads(zstd.decompress(path.read_bytes()))


def rid_of(u):
    return producer.release_id(u["package"]["name"], u["package"]["version"])


# ------------------------------------------------------------------ per run

def evaluate_run(r, graph, store, ev, bk_store, projects, configs, throughput, sound):
    rid = f"{r['project']}/{r['config']}"
    closures = v2.Closures(graph)
    rows = graph.units
    deps = closures.deps
    admitted = [u for u in deps if u["package"].get("kind") == "registry"]
    cside = Side(rows, r["run"], factsmod.target_cfgs(r["run"], sorted({x["target"]
                                                                          for x in rows})))
    # Applicability for every admitted unit under every profile; soundness rows.
    t0 = time.process_time()
    covered, chosen, uncovered_first = {}, {}, Counter()
    unit_status = Counter()
    for u in admitted:
        if not u.get("release_facts"):
            unit_status["no local facts"] += 1
            continue
        release = rid_of(u)
        if release not in store.plan["releases"]:
            unit_status["release not in the producer inventory"] += 1
            continue
        best = None
        for pid, _, target in store.profiles:
            p = store.unit(release, pid)
            if p is None:
                continue
            fails = failing_checks(u, cside, p, store.side(release, pid))
            ok = rules(u, p, fails)
            parts = {part: u["release_part_digests"][part] == p["release_part_digests"][part]
                     for part in PARTS}
            sound.append({"run": rid, "release": release, "profile": pid, "rules": ok,
                          "fails": fails, "parts": parts,
                          # The decomposition must agree with the key: equal
                          # projected keys exactly when no check fails.
                          "inconsistent": bool(ok["apply"]) == bool(fails)})
            if ok["apply"] and u["key"] not in covered:
                covered[u["key"]] = (release, pid)
            same_target = target == u["target"]
            rank = (not same_target, len(fails))
            if best is None or rank < best[0]:
                best = (rank, fails)
        if u["key"] in covered:
            unit_status["covered"] += 1
        elif best is None:
            unit_status["no producer facts (every profile failed)"] += 1
        else:
            unit_status["inapplicable"] += 1
            uncovered_first[first_cause(best[1])] += 1
    check_cpu = time.process_time() - t0
    for u in deps:
        if u["package"].get("kind") != "registry":
            unit_status["refused at admission"] += 1

    # Build-script runs: covered by a producer run with an equal BK.
    run_dir = paths.RUNS / r["project"] / r["config"]
    ugraph = v2.unit_graph(run_dir)
    records = buildscripts.runs(ugraph, rows, v2.timing_units(run_dir)) if ugraph else []
    covered_bks, bk_mismatch = set(), []
    for rec in records:
        if rec["bk"] in bk_store:
            src = bk_store[rec["bk"]]
            if rec["outputs"] is not None and rec["outputs"] != src[1]["outputs"]:
                bk_mismatch.append({"run": rid, "package": rec["package"], "producer": src[0]})
            covered_bks.add(rec["bk"])
    out_dir_bytes = sum(rec["out_dir_bytes"] or 0 for rec in records if rec["bk"] in covered_bks)

    # Client charges.
    ug = r["run"].get("unit_graph")
    planning = (ug["user_s"] + ug["sys_s"]) if ug else None
    keys_exact, keys_proj = v2.key_computation(projects[r["project"]],
                                               configs[(r["project"], r["config"])],
                                               r["run"], rows)
    bs_wall = r["build_script_wall_s"] or 0.0
    manifests = sum(store.manifest_bytes(rid_of(u)) for u in admitted
                    if rid_of(u) in store.plan["releases"])
    facts_bytes = sum(store.unit(*covered[k])["release_zst_bytes"] for k in covered)
    fetched = manifests + facts_bytes + out_dir_bytes
    ctx_keys, bs_cpu, run_wall = v2.build_script_context(graph, closures, bs_wall, records,
                                                         covered_bks)
    verify = fetched / throughput
    ctx_cpu = {"build_script_rustc_cpu_s": bs_cpu, "build_script_run_wall_s": run_wall,
               "planning_cpu_s": planning, "key_computation_cpu_s": keys_exact + (keys_proj or 0),
               "applicability_cpu_s": check_cpu, "verification_cpu_s": verify,
               "bs_wall_total": bs_wall}
    ctx_cpu["total"] = bs_cpu + run_wall + (planning or 0.0) + ctx_cpu["key_computation_cpu_s"] \
        + check_cpu + verify
    cov = set(covered)
    w = v2.work(graph, closures, deps, cov, cov, ctx_keys, ctx_cpu)

    # Queries: v1's draw, answered over release-identity facts.
    qcfg = ev["queries"]
    rng = random.Random(f"{qcfg['seed']}:{rid}")
    local_exact, local_rel = {}, {}
    for u in rows:
        if u["tool"] == "rustdoc" and u.get("facts"):
            local_exact[u["key"]] = analyze.load_facts(r, u)
            if u.get("release_facts"):
                local_rel[u["key"]] = load_release(r, u)
    queries = analyze.sample_queries(r, graph, qcfg, rng, local_exact)
    del local_exact
    direct = analyze.direct_dep_docs(graph)

    def store_facts(key):
        return store.facts(*covered[key])

    candidates = {}
    for name, c in backfill_candidates(ev).items():
        op_full, op_served, op_local, refusals, mism = {}, {}, {}, Counter(), 0
        for op in OPS:
            full, served, shares = 0, [], []
            for q in queries[op]:
                if op == "declaration":
                    scope = [graph.by_key[q[0]]]
                    qi = q
                elif op == "prefix":
                    scope = direct
                    qi = q
                else:
                    scope = closures.dependents_scope(q.split("|", 1)[0])
                    qi = projection.rewrite(q, cside.ident)
                if not scope:
                    full += 1
                    served.append(1.0)
                    shares.append(0.0)
                    continue
                unc = [u for u in scope if u["key"] not in cov]
                if c["partial_answers"]:
                    share = closures.cost(unc, op) / (closures.cost(scope, op) or 1.0) \
                        if unc else 0.0
                else:
                    share = 1.0 if unc else 0.0
                if unc and not c["partial_answers"]:
                    served.append(0.0)
                    shares.append(1.0)
                    continue
                expected = analyze.answer(op, qi, scope, local_rel.get)
                got = analyze.answer(op, qi, scope,
                                     lambda k: store_facts(k) if k in cov else local_rel.get(k))
                if expected != got:
                    mism += 1
                if analyze.is_refused(got):
                    refusals[op] += 1
                    served.append(0.0)
                    shares.append(1.0)
                    continue
                if not unc:
                    full += 1
                served.append(1.0 - share)
                shares.append(share)
            n = len(queries[op])
            op_full[op] = full / n if n else None
            op_served[op] = statistics.fmean(served) if served else None
            op_local[op] = statistics.median(shares) if shares else None
        candidates[name] = {
            "unit_coverage": len(cov) / len(deps) if deps else None,
            "query_coverage_all_or_nothing": op_full,
            "query_coverage": op_served if c["partial_answers"] else op_full,
            "median_query_local_work_share": op_local,
            "refused_answers": dict(refusals), "answer_mismatches": mism,
            "work": w, "fetched_bytes": fetched}
    mismatches = [{"run": rid, "release": rel, "profile": pid}
                  for k, (rel, pid) in covered.items()
                  if graph.by_key[k]["release_digest"] != store.unit(rel, pid)["release_digest"]]
    row = {"run": rid, "status": "ok", "target": r["target"],
           "dependency_doc_units": len(deps), "admitted": len(admitted),
           "covered": len(cov), "unit_status": dict(unit_status),
           "uncovered_first_check": dict(uncovered_first),
           "covered_by_profile": dict(Counter(pid for _, pid in covered.values())),
           "build_script_runs": len(records),
           "build_script_runs_registry": sum(1 for x in records
                                             if x["package"]["kind"] == "registry"),
           "build_script_runs_covered": sum(1 for x in records if x["bk"] in covered_bks),
           "out_dir_bytes_fetched": out_dir_bytes, "manifest_bytes": manifests,
           "facts_bytes": facts_bytes, "planning_cpu_s": planning,
           "key_cpu_s": keys_exact, "projected_key_cpu_s": keys_proj,
           "applicability_cpu_s": check_cpu, "candidates": candidates,
           "_queries": queries, "_direct": [u["key"] for u in direct],
           "_covered": {k: list(v) for k, v in covered.items()},
           "_local_paths": {u["key"]: str(factsmod.FACTS / r["project"] / r["config"] /
                                          u["release_facts"])
                            for u in rows if u["tool"] == "rustdoc" and u.get("release_facts")}}
    return row, mismatches, bk_mismatch


def backfill_candidates(ev):
    return {n: c for n, c in ev["candidates"].items() if c.get("store") == "producer-backfill"}


# ------------------------------------------------------------------ latency

def measure_latency(good, graphs, rows, store, ev):
    """v1's latency method: covered units served from producer facts, the rest
    from local release-identity facts (same format)."""
    reps = ev["simulation"]["repetitions"]
    by_run = {row["run"]: row for row in rows if row["status"] == "ok"}
    samples = {op: {"warm": [], "cold": []} for op in OPS}
    for r in good:
        rid = f"{r['project']}/{r['config']}"
        row = by_run[rid]
        graph = graphs[(r["project"], r["config"])]
        closures = v2.Closures(graph)
        ident = {u["key"]: factsmod.release_identity(u["package"], u["crate"])
                 for u in graph.units}
        direct = [graph.by_key[k] for k in row["_direct"]]
        path_of = dict(row["_local_paths"])
        for k, (rel, pid) in row["_covered"].items():
            path_of[k] = str(store.facts_path(rel, pid))
        warm = {}

        def cold_load(key):
            with open(path_of[key], "rb") as handle:
                return json.loads(zstd.decompress(handle.read()))

        def warm_load(key):
            if key not in warm:
                warm[key] = cold_load(key)
            return warm[key]

        for op in OPS:
            for q in row["_queries"][op][:50]:
                if op == "declaration":
                    scope, qi = [graph.by_key[q[0]]], q
                elif op == "prefix":
                    scope, qi = direct, q
                else:
                    scope = closures.dependents_scope(q.split("|", 1)[0])
                    qi = projection.rewrite(q, ident)
                if any(u["key"] not in path_of for u in scope):
                    continue
                analyze.answer(op, qi, scope, warm_load)
                for _ in range(reps):
                    t0 = time.perf_counter()
                    analyze.answer(op, qi, scope, warm_load)
                    samples[op]["warm"].append((time.perf_counter() - t0) * 1000)
                t0 = time.perf_counter()
                analyze.answer(op, qi, scope, cold_load)
                samples[op]["cold"].append((time.perf_counter() - t0) * 1000)
    return {op: {m: {"n": len(v), "p50_ms": analyze.pct(v, 0.5), "p95_ms": analyze.pct(v, 0.95),
                     "p99_ms": analyze.pct(v, 0.99), "max_ms": max(v) if v else None}
                 for m, v in modes.items()} for op, modes in samples.items()}


# ------------------------------------------------------------------ summaries

def summarize_soundness(sound, profiles):
    """Per rule and fact part: applicable/inapplicable x equal/different."""
    table = {}
    for rule in RULES:
        table[rule] = {}
        for part in PARTS:
            c = Counter()
            for s in sound:
                a = "applicable" if s["rules"][rule] else "inapplicable"
                e = "equal" if s["parts"][part] else "different"
                c[f"{a}_{e}"] += 1
            table[rule][part] = dict(c)
    failures = [s for s in sound if s["rules"]["apply"] and not all(s["parts"].values())]
    by_profile = {}
    for pid, _, _ in profiles:
        ss = [s for s in sound if s["profile"] == pid]
        by_profile[pid] = {"comparisons": len(ss),
                           "all_parts_equal": sum(1 for s in ss if all(s["parts"].values())),
                           "applicable": sum(1 for s in ss if s["rules"]["apply"]),
                           "exact_equal_keys": sum(1 for s in ss if s["rules"]["exact"])}
    # Why producer facts differ: failing checks of differing comparisons.
    causes = {}
    for scope, pick in (("any part", lambda s: not all(s["parts"].values())),
                        ("declarations", lambda s: not s["parts"]["declarations"]),
                        ("exports", lambda s: not s["parts"]["exports"])):
        involved, sole = Counter(), Counter()
        differing = [s for s in sound if pick(s)]
        for s in differing:
            names = {CAUSE[f] for f in s["fails"]}
            for n in names:
                involved[n] += 1
            if len(names) == 1:
                sole[next(iter(names))] += 1
        unexplained = sum(1 for s in differing if not s["fails"])
        causes[scope] = {"differing": len(differing), "involved": dict(involved.most_common()),
                         "sole": dict(sole.most_common()), "unexplained": unexplained}
    # How often each check fails among equal comparisons (looseness).
    loose = Counter()
    for s in sound:
        if all(s["parts"].values()):
            for f in s["fails"]:
                loose[f] += 1
    return {"comparisons": len(sound), "table": table, "failures": failures[:50],
            "failure_count": len(failures),
            "inconsistent": sum(1 for s in sound if s["inconsistent"]),
            "by_profile": by_profile, "causes": causes,
            "checks_failing_on_equal_facts": dict(loose.most_common())}


def producer_cost(store):
    """CPU and bytes per release and profile, as measured on the producer runs."""
    per_run = []
    for (rid, pid), rec in sorted(store.runs.items()):
        units = store.units.get((rid, pid), [])
        compiler = sum(u["cpu_s"] for u in units) + \
            sum(u.get("refs_cpu_s") or 0 for u in units if u["tool"] == "rustdoc")
        run_dir = producer.run_dir(rid, pid)
        bs = analyze.build_script_wall(run_dir) if (run_dir / "cargo-timing.html").is_file() \
            else 0.0
        rd = rec.get("rustdoc") or {}
        ug = rec.get("unit_graph") or {}
        unit = store.unit(rid, pid)
        per_run.append({
            "release": rid, "profile": pid, "status": rec.get("status"),
            "reason": rec.get("reason"),
            "compiler_cpu_s": compiler, "build_script_wall_s": bs,
            "cpu_s": compiler + bs,
            "cargo_cpu_s": (rd.get("user_s") or 0) + (rd.get("sys_s") or 0)
            + (ug.get("user_s") or 0) + (ug.get("sys_s") or 0),
            "wall_s": (rd.get("wall_s") or 0) + (ug.get("wall_s") or 0),
            "units": sum(1 for u in units if u["tool"] == "rustc"),
            "facts_zst_bytes": unit["release_zst_bytes"] if unit else 0,
            "manifest_zst_bytes": rec.get("manifest_zst_bytes") or 0})
    per_release = defaultdict(lambda: {"cpu_s": 0.0, "bytes": 0, "ok": 0})
    for x in per_run:
        pr = per_release[x["release"]]
        pr["cpu_s"] += x["cpu_s"]
        pr["bytes"] += x["facts_zst_bytes"] + x["manifest_zst_bytes"]
        pr["ok"] += x["status"] == "ok"
    status = Counter((x["profile"], x["reason"] or "ok") for x in per_run)
    med = analyze.median
    ok_runs = [x for x in per_run if x["status"] == "ok"]
    return {
        "runs": len(per_run), "ok_runs": len(ok_runs),
        "releases": len(per_release),
        "releases_with_facts": sum(1 for v in per_release.values() if v["ok"]),
        "status": {f"{p} | {s}": n for (p, s), n in sorted(status.items())},
        "cpu_s_total": sum(x["cpu_s"] for x in per_run),
        "cargo_cpu_s_total": sum(x["cargo_cpu_s"] for x in per_run),
        "wall_s_total": sum(x["wall_s"] for x in per_run),
        "per_run_cpu_s": {"median": med(x["cpu_s"] for x in ok_runs),
                          "p95": analyze.pct([x["cpu_s"] for x in ok_runs], 0.95),
                          "max": max((x["cpu_s"] for x in ok_runs), default=None)},
        "per_release_cpu_s": {"median": med(v["cpu_s"] for v in per_release.values()),
                              "mean": statistics.fmean([v["cpu_s"] for v in per_release.values()])
                              if per_release else None,
                              "max": max((v["cpu_s"] for v in per_release.values()),
                                         default=None)},
        "per_profile_cpu_s": {pid: sum(x["cpu_s"] for x in per_run if x["profile"] == pid)
                              for pid, _, _ in store.profiles},
        "facts_zst_bytes_total": sum(x["facts_zst_bytes"] for x in per_run),
        "manifest_zst_bytes_total": sum(x["manifest_zst_bytes"] for x in per_run),
        "facts_zst_bytes_per_ok_run": {"median": med(x["facts_zst_bytes"] for x in ok_runs),
                                       "mean": statistics.fmean([x["facts_zst_bytes"]
                                                                 for x in ok_runs])
                                       if ok_runs else None},
        "manifest_zst_bytes_median": med(x["manifest_zst_bytes"] for x in per_run),
        "_per_release": dict(per_release),
        "_per_run": per_run,
    }


def extrapolate(store, cost):
    """Every published version of the closure crates, from the sparse-index files."""
    per_name = defaultdict(list)
    for rid, v in cost["_per_release"].items():
        per_name[rid.rpartition("@")[0]].append(v)
    versions = nonyanked = 0
    cpu = nbytes = 0.0
    biggest = []
    missing = []
    for name, measured in sorted(per_name.items()):
        try:
            entries = producer.index_entries(name)
        except OSError:
            missing.append(name)
            continue
        n = len(entries)
        versions += n
        nonyanked += sum(1 for e in entries if not e.get("yanked"))
        c = statistics.fmean(m["cpu_s"] for m in measured)
        b = statistics.fmean(m["bytes"] for m in measured)
        cpu += n * c
        nbytes += n * b
        biggest.append((n * c, name, n))
    biggest.sort(reverse=True)
    return {"crates": len(per_name), "crates_without_index": missing,
            "measured_releases": len(cost["_per_release"]), "published_versions": versions,
            "non_yanked_versions": nonyanked, "cpu_s": cpu, "core_hours": cpu / 3600,
            "store_bytes": nbytes,
            "largest": [{"crate": name, "versions": n, "cpu_s": c} for c, name, n in biggest[:5]],
            "basis": "per crate: published versions x that crate's measured mean CPU and bytes "
                     "per release (all producer profiles, failures included)"}


def docsrs_notes(store):
    """Releases whose docs.rs build would differ from a consumer's build of them."""
    cfg_docsrs, metadata = [], []
    pattern = re.compile(r"\bdocsrs\b")
    for rid in store.plan["releases"]:
        name, _, version = rid.rpartition("@")
        d = package_dir({"kind": "registry", "name": name, "version": version})
        if d is None:
            continue
        try:
            with open(os.path.join(d, "Cargo.toml"), encoding="utf-8") as handle:
                if "package.metadata.docs.rs" in handle.read():
                    metadata.append(rid)
        except OSError:
            pass
        for path in glob.glob(os.path.join(d, "src", "**", "*.rs"), recursive=True):
            with open(path, encoding="utf-8", errors="replace") as handle:
                if pattern.search(handle.read()):
                    cfg_docsrs.append(rid)
                    break
    return {"releases": len(store.plan["releases"]), "cfg_docsrs": len(cfg_docsrs),
            "metadata_docs_rs": len(metadata)}


# ------------------------------------------------------------------ main

def verdict(result, ev, name):
    b = ev["budgets"]
    rows = [r for r in result["runs"] if r["status"] == "ok"]
    cand = [r["candidates"][name] for r in rows]
    failed_share = 1 - len(rows) / len(result["runs"])
    lat = result["latency"]
    med = analyze.median
    conflicts = result["soundness"]["failure_count"] + len(result["mismatches"]) + \
        len(result["build_script_mismatches"])
    checks = {
        "min_unit_coverage": (med(x["unit_coverage"] for x in cand), ">=", b["min_unit_coverage"]),
        **{f"min_query_coverage_{op}": (med(x["query_coverage"][op] for x in cand), ">=",
                                        b[f"min_query_coverage_{op}"]) for op in OPS},
        "min_avoided_extraction_share": (med(x["work"]["declaration"]["avoided_share"]
                                             for x in cand), ">=",
                                         b["min_avoided_extraction_share"]),
        "max_context_establishment_share": (med(x["work"]["context_establishment_share"]
                                                for x in cand), "<=",
                                            b["max_context_establishment_share"]),
        "max_warm_query_p95_ms": (max(v["warm"]["p95_ms"] or 0 for v in lat.values()), "<=",
                                  b["max_warm_query_p95_ms"]),
        "max_cold_query_p95_ms": (max(v["cold"]["p95_ms"] or 0 for v in lat.values()), "<=",
                                  b["max_cold_query_p95_ms"]),
        "max_fetched_bytes_per_run_mib": (max(x["fetched_bytes"] for x in cand) / 2**20, "<=",
                                          b["max_fetched_bytes_per_run_mib"]),
        "max_failed_run_share": (failed_share, "<=", b["max_failed_run_share"]),
        "required_answer_mismatches": (sum(x["answer_mismatches"] for x in cand) + conflicts,
                                       "<=", b["required_answer_mismatches"]),
    }
    out = {}
    for check, (value, op, threshold) in checks.items():
        passed = value is not None and (value >= threshold if op == ">=" else value <= threshold)
        out[check] = {"value": value, "op": op, "threshold": threshold, "pass": passed}
    return out


def analyze_backfill(corpus, ev):
    runs = analyze.load_runs(corpus)
    good = [r for r in runs if analyze.ok(r)]
    graphs = {(r["project"], r["config"]): analyze.RunGraph(r) for r in good}
    projects = {p.id: p for p in corpus.projects}
    configs = {(p.id, c.id): c for p, c in corpus.runs()}
    store = Store()
    throughput = v2.sha256_throughput()

    # Producer build-script runs, keyed like the consumers' (build-script-run-v1).
    bk_store, bk_conflicts = {}, []
    for (rid, pid), rec in sorted(store.runs.items()):
        if rec.get("status") != "ok" or (rid, pid) not in store.units:
            continue
        rdir = producer.run_dir(rid, pid)
        ug = v2.unit_graph(rdir)
        if not ug:
            continue
        for b in buildscripts.runs(ug, store.units[(rid, pid)], v2.timing_units(rdir)):
            if b["bk"] and b["outputs"] is not None:
                first = bk_store.setdefault(b["bk"], (f"{rid}/{pid}", b))
                if first[1]["outputs"] != b["outputs"]:
                    bk_conflicts.append({"bk": b["bk"], "package": b["package"],
                                         "runs": [first[0], f"{rid}/{pid}"]})

    sound, rows, mismatches, bk_mismatches = [], [], [], []
    for r in runs:
        rid = f"{r['project']}/{r['config']}"
        if not analyze.ok(r):
            rows.append({"run": rid, "status": "failed"})
            continue
        row, mm, bkm = evaluate_run(r, graphs[(r["project"], r["config"])], store, ev, bk_store,
                                    projects, configs, throughput, sound)
        rows.append(row)
        mismatches += mm
        bk_mismatches += bkm
        store._facts.clear()
    latency = measure_latency(good, graphs, rows, store, ev)
    for row in rows:
        for k in ("_queries", "_direct", "_covered", "_local_paths"):
            row.pop(k, None)
    cost = producer_cost(store)
    scale = extrapolate(store, cost)
    for k in ("_per_release", "_per_run"):
        cost.pop(k)
    return {"runs": rows, "soundness": summarize_soundness(sound, store.profiles),
            "mismatches": mismatches, "build_script_mismatches": bk_mismatches + bk_conflicts,
            "latency": latency, "producer": cost, "scale": scale,
            "docsrs": docsrs_notes(store),
            "plan": {"releases": len(store.plan["releases"]),
                     "lock_only": len(store.plan["lock_only"]),
                     "profiles": [p[0] for p in store.profiles],
                     "policy": store.plan["policy"],
                     "plan_status": dict(Counter(f"{m}: {v['status']}"
                                                 for rec in store.plan["releases"].values()
                                                 for m, v in rec["modes"].items()))},
            "producer_bk_runs": len(bk_store)}


def run(corpus, v1_result, v2_result, out_dir):
    ev = manifest.load_evaluation(manifest.EVALUATION_V2)
    if not producer.PLAN.is_file() or not producer.RUNS.is_dir():
        reason = "no producer outputs under build/producer (run `make build` and `make run`)"
        result = {"unmeasured": reason}
    else:
        result = analyze_backfill(corpus, ev)
        result["verdicts"] = {n: verdict(result, ev, n) for n in backfill_candidates(ev)}
    result["environment"] = dict(v1_result["environment"], evaluation=ev["revision"],
                                 status=ev["status"],
                                 config_sha256=hashlib.sha256(manifest.EVALUATION_V2
                                                              .read_bytes()).hexdigest())
    result["comparison"] = {"v1 exact (LOO)": v1_result["verdict"],
                            **{f"v2 {n} (LOO)": v for n, v in v2_result["verdicts"].items()}}
    (out_dir / "backfill-summary.json").write_text(json.dumps(result, indent=1, sort_keys=True,
                                                              default=list))
    from . import report_backfill
    (out_dir / "backfill-report.md").write_text(report_backfill.render(result, ev))
    return result
