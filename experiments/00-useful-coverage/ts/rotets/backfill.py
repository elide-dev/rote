"""evaluation-v2 (npm): the producer-backfill store, applicability and soundness.

The store holds what a registry-side producer extracted for every release in
the corpus closures (rotets/produce.py), under every producer profile. Nothing
in it comes from a consumer. Coverage is decided per consumer unit by the
applicability rule npm-producer-apply-v1 (config/evaluation-v2.toml, checks
A1-A6), evaluated over the consumer's own program and the producer's published
manifest. Soundness is measured: every dependency unit of every configuration
is compared, per fact part, with the producer's facts under every profile,
both named by release identity, and every difference is explained by the
checks it fails. A difference where all checks pass is a correctness failure.

Queries are the v1 draw (same seed). Answers are computed over identity-named
facts on both sides (local and store), so a store answer is compared with the
local answer of the same configuration.
"""

import hashlib
import json
import random
import re
import statistics
import time
from collections import Counter, defaultdict
from compression import zstd

from rote00 import analyze as rote

from . import analyze, lockfile, manifest, paths, registry
from . import facts as factsmod
from . import produce

OPS = rote.OPS
PARTS = ("declarations", "exports", "unresolved_exports", "references")
OP_PART = {"declaration": "declarations", "prefix": "exports", "references": "references"}
HEX = re.compile(r"[0-9a-f]{64}")
CHECKS = ("A1 identity", "A2 compiler version", "A2 resolution family", "A3 entries",
          "A3 files", "A3 edges", "A3 unresolved specifiers", "A4 dependency binding",
          "A4 environment binding", "A5 lib globals", "A5 environment globals",
          "A5 unknown environment unit", "A6 ambient modules", "A6 augmentations")
CAUSE = {
    "A1 identity": "identity",
    "A2 compiler version": "TS version",
    "A2 resolution family": "module resolution",
    "A3 entries": "module resolution", "A3 files": "module resolution",
    "A3 unresolved specifiers": "module resolution",
    "A3 edges": "resolved dependency versions",
    "A4 dependency binding": "resolved dependency versions",
    "A4 environment binding": "globals (environment packages)",
    "A5 environment globals": "globals (environment packages)",
    "A5 unknown environment unit": "globals (environment packages)",
    "A6 ambient modules": "globals (environment packages)",
    "A6 augmentations": "globals (environment packages)",
    "A5 lib globals": "compiler options (lib)",
}


# ------------------------------------------------------------------ store

class Store:
    """Producer outputs, read lazily: release records, manifests, facts."""

    def __init__(self):
        self.plan = json.loads((paths.PRODUCER / "plan.json").read_text())
        self.profiles = manifest.load_evaluation_v2()["producer"]["profiles"]
        self.records = {}
        for rid in self.plan["releases"]:
            p = produce.rid_dir(rid) / "release.json"
            self.records[rid] = json.loads(p.read_text()) if p.is_file() else None
        self._man = {}
        self._facts = {}

    def manifest(self, rid, pid):
        k = (rid, pid)
        if k not in self._man:
            p = produce.rid_dir(rid) / f"{pid}.manifest.json"
            self._man[k] = json.loads(p.read_text()) if p.is_file() else None
        return self._man[k]

    def facts_path(self, rid, pid):
        return produce.rid_dir(rid) / f"{pid}.json.zst"

    def facts(self, rid, pid):
        k = (rid, pid)
        if k not in self._facts:
            self._facts[k] = json.loads(zstd.decompress(self.facts_path(rid, pid).read_bytes()))
        return self._facts[k]

    def drop_facts(self):
        self._facts.clear()


def choose_profile(store, typescript, module_resolution):
    family = "nodenext" if module_resolution in ("Node16", "NodeNext") else "bundler"
    for pid, prof in store.profiles.items():
        if prof["typescript_version"] == typescript and pid.endswith(family):
            return pid
    return None


# ------------------------------------------------------------------ consumer view

def consumer_view(run):
    ex = json.loads((paths.RUNS / run["project"] / run["config"] / "extract.json").read_text())
    install = json.loads((paths.PROJECTS / run["project"] / "install.json").read_text())
    pkgs = {r["path"]: r for r in install["packages"]}
    loaded = {u["unit"] for u in ex["units"]}

    def ident_of(p):
        if p in loaded and p in pkgs:
            return f"{pkgs[p]['name']}@{pkgs[p]['version']}"
        return "unproduced:" + p.rsplit("node_modules/", 1)[-1]

    view = prepare(produce.program_view(ex, ident_of))
    view["ex"] = ex
    view["pkgs"] = pkgs
    view["install"] = install
    return view


def prepare(view):
    """Client-side indexes over its own program for checks A5/A6."""
    view["sites"] = site_index(view)
    view["ambient_decls"] = [(view["ident_of"](p), file, pat) for p, u in view["rows"].items()
                             for pat, file in (u.get("globals") or {}).get("ambient_modules", ())]
    return view


def site_index(view):
    idx = defaultdict(set)
    for f in view["lib_files"]:
        for n in view["lib_globals"].get(f, ()):
            idx[n].add(f"lib:{f}")
    for p, u in view["rows"].items():
        for n, file in (u.get("globals") or {}).get("names", ()):
            idx[n].add(f"{view['ident_of'](p)}:{file}")
    return idx


def local_facts(run, view, path):
    row = view["rows"][path]
    raw = json.loads((paths.RUNS / run["project"] / run["config"] / "units" /
                      f"{row['index']}.json").read_text())
    return factsmod.canonical_facts(raw, view["ident_of"])


# ------------------------------------------------------------------ applicability

def split_sites(sites):
    lib = sorted(s for s in sites if s.startswith("lib:"))
    env = sorted(s for s in sites if not s.startswith("lib:"))
    return lib, env


def project_edges(edges, observed_names):
    """A3 projection: drop edges into environment units whose package P never observes."""
    return sorted((label, ident) for label, ident, env in edges
                  if not (env and ident.rsplit("@", 1)[0] not in observed_names))


def check(m, view, path, produced_env_ok=None):
    """Failed checks (A3-A6) of producer manifest `m` for consumer unit `path`."""
    fails = []
    uv = produce.unit_view(view, path)
    observed_names = {o.rsplit("@", 1)[0] for o in m["observed"]}
    if uv["entries"] != m["entries"]:
        fails.append("A3 entries")
    if uv["files"] != m["files"]:
        fails.append("A3 files")
    if project_edges(uv["edges"], observed_names) != project_edges(m["edges"], observed_names):
        fails.append("A3 edges")
    if uv["unresolved_specs"] != m["unresolved_specs"]:
        fails.append("A3 unresolved specifiers")
    env_idents = sorted({view["ident_of"](p) for p in view["env"]})
    for o, labels in m["bindings"].items():
        if labels == ["<env>"]:
            same_name = [e for e in env_idents if e.rsplit("@", 1)[0] == o.rsplit("@", 1)[0]]
            if same_name != [o]:
                fails.append("A4 environment binding")
        elif produce.follow(view, path, labels) != [o]:
            fails.append("A4 dependency binding")
    for h, sites in m["global_sites"].items():
        got = sorted(view["sites"].get(h, ()))
        if got == sites:
            continue
        gl, ge = split_sites(got)
        pl, pe = split_sites(sites)
        if gl != pl:
            fails.append("A5 lib globals")
        if ge != pe:
            fails.append("A5 environment globals")
    if produced_env_ok is not None and m["heads"] and not produced_env_ok:
        fails.append("A5 unknown environment unit")
    for spec, sites in m["ambient_sites"].items():
        s = spec.split(":", 1)[1]
        got = sorted({f"{i}:{f}:{pat}" for i, f, pat in view["ambient_decls"]
                      if produce.ambient_match(pat, s)})
        if got != sites:
            fails.append("A6 ambient modules")
    for name, sites in m["augment_sites"].items():
        if produce.augment_sites(view, name) != sites:
            fails.append("A6 augmentations")
    return sorted(set(fails))


def env_known(view, store):
    """Every consumer environment unit with global declarations is a produced release.

    A client learns an environment unit's global names from that release's
    published manifest; an unpublished one (refused, bundled) is unknown.
    """
    for p in view["env"]:
        rid = view["ident_of"](p)
        rec = store.records.get(rid)
        if rec is None or rec.get("status") != "produced":
            return False
    return True


def a1(store, view, path, u):
    rid = view["ident_of"](path)
    if u["package"].get("kind") != "registry" or u["package"].get("admission") != "registry":
        return rid, "refused at admission"
    rec = store.records.get(rid)
    if rec is None:
        return rid, "release not in the producer inventory"
    if not (rec.get("identity") or {}).get("same_bytes"):
        return rid, "lockfile and packument bytes differ"
    if rec["status"] == "untyped":
        return rid, "untyped release"
    return rid, None


def first_cause(fails):
    for c in CHECKS:
        if c in fails:
            return c
    return None


# ------------------------------------------------------------------ per run

def evaluate_run(run, graph, store, evaluation, glob):
    rid_run = f"{run['project']}/{run['config']}"
    view = consumer_view(run)
    ex = view["ex"]
    chosen = choose_profile(store, ex["typescript"], ex["module_resolution"])
    deps = graph.deps
    env_ok = env_known(view, store)
    key_ident = {}
    for u in graph.units:
        if u["tool"] == "tsdoc" and u.get("key"):
            key_ident[u["key"]] = view["ident_of"](u["package"]["path"])

    # Applicability (timed: the client's check over its program, chosen profile).
    t0 = time.process_time()
    decisions = {}
    manifest_bytes = 0
    for u in deps:
        if not u.get("facts"):
            continue
        path = u["package"]["path"]
        rid, refused = a1(store, view, path, u)
        if refused:
            decisions[u["key"]] = {"rid": rid, "fails": ["A1 identity"], "a1": refused}
            continue
        pr = (store.records[rid]["profiles"] or {}).get(chosen) if chosen else None
        if chosen is None or not pr or pr.get("status") != "ok":
            decisions[u["key"]] = {"rid": rid, "fails": ["A1 identity"],
                                   "a1": "no producer facts under the chosen profile"}
            continue
        m = store.manifest(rid, chosen)
        manifest_bytes += pr["manifest_zst_bytes"]
        decisions[u["key"]] = {"rid": rid, "fails": check(m, view, path, env_ok), "a1": None}
    check_cpu = time.process_time() - t0

    # Lockfile closure selection (client's first step), timed.
    lock = json.loads((paths.INPUTS / run["project"] / "package-lock.json").read_text())
    t0 = time.process_time()
    lockfile.closure(lock, manifest.load_corpus().roots)
    lock_cpu = time.process_time() - t0

    # Soundness: every unit x every profile, per part.
    soundness = []
    local = {}
    for u in deps:
        if not u.get("facts"):
            continue
        path = u["package"]["path"]
        lf = local_facts(run, view, path)
        local[u["key"]] = lf
        ld = {p: factsmod.digest(lf[p]) for p in PARTS}
        d = decisions[u["key"]]
        rid = d["rid"]
        rec = store.records.get(rid)
        for pid, prof in store.profiles.items():
            if d["a1"] or rec is None or (rec["profiles"].get(pid) or {}).get("status") != "ok":
                continue
            m = store.manifest(rid, pid)
            fails = set(check(m, view, path, env_ok)) if pid != chosen else set(d["fails"])
            if prof["typescript_version"] != ex["typescript"]:
                fails.add("A2 compiler version")
            fam = "nodenext" if ex["module_resolution"] in ("Node16", "NodeNext") else "bundler"
            if not pid.endswith(fam):
                fails.add("A2 resolution family")
            soundness.append({"run": rid_run, "unit": rid, "profile": pid,
                              "chosen": pid == chosen, "fails": sorted(fails),
                              "differs": {p: ld[p] != m["part_digests"][p] for p in PARTS}})
    covered = {k for k, d in decisions.items() if not d["fails"]}
    failures = [s for s in soundness if s["chosen"] and not s["fails"] and any(
        s["differs"].values())]
    for s in failures:
        if len(glob["failure_samples"]) < 10:
            glob["failure_samples"].append(dict(s, sample=diff_sample(
                local[next(k for k, d in decisions.items() if d["rid"] == s["unit"])],
                store.facts(s["unit"], s["profile"]))))

    # Queries: v1 draw, answered in identity space.
    qcfg = evaluation["queries"]
    rng = random.Random(f"{qcfg['seed']}:{rid_run}")
    local_key_facts = {u["key"]: analyze.load_facts(run, u) for u in deps if u.get("facts")}
    queries = analyze.sample_queries(graph, qcfg, rng, local_key_facts)
    del local_key_facts
    direct = analyze.direct_dep_docs(graph)
    to_ident = HEX

    def ident_query(op, q):
        if op == "references":
            return to_ident.sub(lambda m: key_ident.get(m.group(0), m.group(0)), q)
        return q

    def store_of(key):
        return store.facts(decisions[key]["rid"], chosen)

    out = {"run": rid_run, "status": "ok", "profile": chosen,
           "typescript": ex["typescript"], "module_resolution": ex["module_resolution"],
           "lib_files": len(ex["lib_files"]), "dependency_doc_units": len(deps),
           "typed_units": sum(1 for u in deps if u.get("facts")),
           "untyped_direct": sum(1 for u in deps if u.get("facts_error") == "untyped"),
           "covered": len(covered), "unit_coverage": len(covered) / len(deps) if deps else None,
           "first_failing_check": dict(Counter(first_cause(d["fails"]) for d in
                                               decisions.values() if d["fails"])),
           "a1_reasons": dict(Counter(d["a1"] for d in decisions.values() if d["a1"])),
           "candidates": {}}
    for name, partial in (("backfill", False), ("backfill-partial", True)):
        served, full, local_shares, refusals, bad = {}, {}, {}, Counter(), 0
        for op in OPS:
            vals, shares, nfull = [], [], 0
            for q in queries[op]:
                scope = analyze.scope_of(op, q, graph, direct)
                if not scope:
                    vals.append(1.0)
                    shares.append(0.0)
                    nfull += 1
                    continue
                uncovered = [u for u in scope if u["key"] not in covered]
                share = produce_share(graph, scope, covered, op, partial)
                if uncovered and not partial:
                    vals.append(0.0)
                    shares.append(1.0)
                    continue
                iq = ident_query(op, q)
                expected = analyze.answer(op, iq, scope, local.get)
                got = analyze.answer(op, iq, scope,
                                     lambda k: store_of(k) if k in covered else local.get(k))
                if expected != got:
                    bad += 1
                if rote.is_refused(got):
                    refusals[op] += 1
                    vals.append(0.0)
                    shares.append(1.0)
                    continue
                if not uncovered:
                    nfull += 1
                vals.append(1.0 - share)
                shares.append(share)
            n = len(queries[op])
            full[op] = nfull / n if n else None
            served[op] = statistics.fmean(vals) if vals else None
            local_shares[op] = statistics.median(shares) if shares else None
        out["candidates"][name] = {"query_coverage": served if partial else full,
                                   "query_coverage_all_or_nothing": full,
                                   "median_query_local_work_share": local_shares,
                                   "refused_answers": dict(refusals), "answer_mismatches": bad}
    analyze._REF_INDEX.clear()

    # Fetch and verification (real SHA-256 over the bytes a client fetches).
    fetched_facts = [store.facts_path(decisions[k]["rid"], chosen).read_bytes() for k in covered]
    facts_bytes = sum(len(b) for b in fetched_facts)
    t0 = time.process_time()
    for b in fetched_facts:
        hashlib.sha256(b).digest()
    hashlib.sha256(b"\0" * manifest_bytes).digest()
    verify_cpu = time.process_time() - t0
    plan_cpu = ex["plan"]["cpu_s"]
    ctx = {"lockfile_cpu_s": lock_cpu, "planning_cpu_s": plan_cpu,
           "applicability_check_cpu_s": check_cpu, "verification_cpu_s": verify_cpu}
    ctx["total"] = sum(ctx.values())
    w = analyze.work(graph, covered, ctx)
    out["work"] = w
    out["fetched_bytes"] = facts_bytes + manifest_bytes
    out["fetched_manifest_bytes"] = manifest_bytes
    out["fetched_facts_bytes"] = facts_bytes
    out["_queries"] = queries
    out["_covered"] = sorted(covered)
    out["_rid"] = {k: d["rid"] for k, d in decisions.items()}
    out["_direct"] = [u["key"] for u in direct]
    out["_key_ident"] = key_ident
    store.drop_facts()
    return out, soundness


def produce_share(graph, scope, covered, op, partial):
    uncovered = [u for u in scope if u["key"] not in covered]
    if not uncovered:
        return 0.0
    if not partial:
        return 1.0
    total = graph.cost(scope, op)
    return graph.cost(uncovered, op) / total if total else 1.0


def diff_sample(a, b):
    """First differing entry per part, for the report (truncated)."""
    out = {}
    for p in PARTS:
        x, y = a[p], b[p]
        if x == y:
            continue
        if isinstance(x, dict):
            ks = sorted(set(x) | set(y))
            k = next(k for k in ks if x.get(k) != y.get(k))
            out[p] = {"key": k, "local": json.dumps(x.get(k))[:300],
                      "producer": json.dumps(y.get(k))[:300]}
        else:
            i = next((i for i, (s, t) in enumerate(zip(x or [], y or [])) if s != t),
                     min(len(x or []), len(y or [])))
            out[p] = {"index": i, "local": json.dumps((x or [])[i:i + 1])[:300],
                      "producer": json.dumps((y or [])[i:i + 1])[:300]}
    return out


# ------------------------------------------------------------------ latency

def measure_latency(good, rows, store, evaluation, graphs):
    reps = evaluation["simulation"]["repetitions"]
    samples = {op: {"warm": [], "cold": []} for op in OPS}
    by_run = {r["run"]: r for r in rows}
    for run in good:
        rid_run = f"{run['project']}/{run['config']}"
        row = by_run[rid_run]
        graph = graphs[(run["project"], run["config"])]
        covered = set(row["_covered"])
        direct = [graph.by_key[k] for k in row["_direct"]]
        pid = row["profile"]
        warm = {}

        def cold_load(key):
            return json.loads(zstd.decompress(store.facts_path(row["_rid"][key], pid)
                                              .read_bytes()))

        def warm_load(key):
            if key not in warm:
                warm[key] = cold_load(key)
            return warm[key]

        for op in OPS:
            n = 0
            for q in row["_queries"][op]:
                scope = analyze.scope_of(op, q, graph, direct)
                if not scope or any(u["key"] not in covered for u in scope):
                    continue
                if n >= 50:
                    break
                n += 1
                iq = HEX.sub(lambda m: row["_key_ident"].get(m.group(0), m.group(0)), q) \
                    if op == "references" else q
                analyze.answer(op, iq, scope, warm_load)
                for _ in range(reps):
                    t0 = time.perf_counter()
                    analyze.answer(op, iq, scope, warm_load)
                    samples[op]["warm"].append((time.perf_counter() - t0) * 1000)
                t0 = time.perf_counter()
                rote.answer(op, iq, scope, cold_load)
                samples[op]["cold"].append((time.perf_counter() - t0) * 1000)
        analyze._REF_INDEX.clear()
    return {op: {mode: {"n": len(v), "p50_ms": rote.pct(v, 0.5), "p95_ms": rote.pct(v, 0.95),
                        "max_ms": max(v) if v else None}
                 for mode, v in samples[op].items()} for op in OPS}


# ------------------------------------------------------------------ soundness summary

def summarize_soundness(soundness):
    """Per part: applicable/inapplicable x equal/different, for the chosen profile;
    and the causes of difference across every profile."""
    chosen = [s for s in soundness if s["chosen"]]
    table = {}
    for p in PARTS:
        c = Counter()
        for s in chosen:
            app = not s["fails"]
            diff = s["differs"][p]
            c[("applicable" if app else "inapplicable") + "-" +
              ("different" if diff else "equal")] += 1
        table[p] = dict(c)
    causes = {}
    for scope_name, rows in (("chosen", chosen), ("all", soundness)):
        per = {}
        for p in PARTS:
            c = Counter()
            for s in rows:
                if not s["differs"][p]:
                    continue
                cs = sorted({CAUSE[f] for f in s["fails"]}) or ["unexplained (options or rule gap)"]
                for x in cs:
                    c[x] += 1
                if len(cs) == 1:
                    c["only: " + cs[0]] += 1
            per[p] = dict(c.most_common())
        causes[scope_name] = per
    profile_eq = defaultdict(Counter)
    for s in soundness:
        profile_eq[s["profile"]]["comparisons"] += 1
        profile_eq[s["profile"]]["all parts equal"] += not any(s["differs"].values())
        profile_eq[s["profile"]]["chosen"] += s["chosen"]
    return {"chosen_profile": table, "difference_causes": causes,
            "per_profile": {k: dict(v) for k, v in profile_eq.items()},
            "comparisons": len(soundness),
            "failures": sum(1 for s in chosen if not s["fails"] and any(s["differs"].values()))}


# ------------------------------------------------------------------ producer cost

def producer_cost(store):
    recs = [r for r in store.records.values() if r]
    typed = [r for r in recs if r["status"] == "produced"]
    per_release_cpu, per_release_bytes, per_release_manifest = {}, {}, {}
    profile_cpu = defaultdict(list)
    failed = Counter()
    for r in recs:
        cpu = r.get("probe_cpu_s", 0.0) + r.get("layout_cpu_s", 0.0)
        nbytes = mbytes = 0
        for pid, pr in r["profiles"].items():
            cpu += pr["cpu_s"] + pr.get("post_cpu_s", 0.0)
            profile_cpu[pid].append(pr["cpu_s"])
            if pr.get("status") == "ok":
                nbytes += pr["facts_zst_bytes"]
                mbytes += pr["manifest_zst_bytes"]
            else:
                failed[f"{pid}: {pr.get('status')}"] += 1
        per_release_cpu[r["release"]] = cpu
        per_release_bytes[r["release"]] = nbytes
        per_release_manifest[r["release"]] = mbytes
    tree_bytes = [r["tree_tarball_bytes"] for r in typed if r.get("tree_tarball_bytes")]
    out = {
        "releases": len(recs), "typed": len(typed),
        "untyped": sum(1 for r in recs if r["status"] == "untyped"),
        "profile_outcomes": dict(failed),
        "cpu_s_total": sum(per_release_cpu.values()),
        "cpu_s_per_typed_release": {"median": statistics.median(
            [per_release_cpu[r["release"]] for r in typed]) if typed else None,
            "mean": statistics.fmean([per_release_cpu[r["release"]] for r in typed])
            if typed else None,
            "max": max((per_release_cpu[r["release"]] for r in typed), default=None)},
        "cpu_s_per_profile_run": {pid: {"median": statistics.median(v), "p95": rote.pct(v, .95)}
                                  for pid, v in profile_cpu.items()},
        "store_bytes": sum(per_release_bytes.values()) + sum(per_release_manifest.values()),
        "facts_bytes_per_typed_release": {"median": statistics.median(
            [per_release_bytes[r["release"]] for r in typed]) if typed else None,
            "mean": statistics.fmean([per_release_bytes[r["release"]] for r in typed])
            if typed else None},
        "manifest_bytes_per_typed_release": statistics.median(
            [per_release_manifest[r["release"]] for r in typed]) if typed else None,
        "tree_tarball_bytes_per_typed_release": {
            "median": statistics.median(tree_bytes) if tree_bytes else None,
            "mean": statistics.fmean(tree_bytes) if tree_bytes else None},
        "tree_packages_per_typed_release": statistics.median(
            [r["tree_packages"] for r in typed]) if typed else None,
        "distinct_tarballs_admitted": store.plan["distinct_tarballs"],
        "packuments": store.plan["packuments"],
    }
    out["extrapolation"] = extrapolate(store, per_release_cpu, per_release_bytes,
                                       per_release_manifest)
    return out


def extrapolate(store, cpu, nbytes, mbytes):
    """(a) every published version of every package in the corpus closures.

    Per package name: (number of published versions) x (mean measured cost of
    that package's produced releases). Assumes a package's per-release cost and
    typedness are stable across its versions; old versions are usually smaller,
    so this leans high for long-lived packages. (b) the whole registry is not
    estimated: registry.npmjs.org/ no longer reports a document count, and the
    replication endpoint is outside this harness' allowed hosts.
    """
    by_name = defaultdict(list)
    for rid in cpu:
        by_name[rid.rsplit("@", 1)[0]].append(rid)
    versions, total_cpu, total_bytes, unpacked = {}, 0.0, 0.0, 0
    for name, rids in sorted(by_name.items()):
        doc = json.loads(registry.packument_path(name).read_text())
        n = len(doc["versions"])
        versions[name] = n
        total_cpu += n * statistics.fmean(cpu[r] for r in rids)
        total_bytes += n * statistics.fmean(nbytes[r] + mbytes[r] for r in rids)
        unpacked += sum((v.get("dist") or {}).get("unpackedSize") or 0
                        for v in doc["versions"].values())
    top = sorted(versions.items(), key=lambda kv: -kv[1])[:8]
    return {"packages": len(versions), "published_versions": sum(versions.values()),
            "cpu_s": total_cpu, "cpu_core_hours": total_cpu / 3600,
            "store_bytes": total_bytes,
            "published_unpacked_bytes": unpacked,
            "most_versions": top,
            "method": "per package: published versions x mean measured cost of its produced "
                      "releases (all four profiles, probe, layout, post-processing)",
            "registry_wide": "unmeasured: registry.npmjs.org/ returns {} (no document count) "
                             "and the replication endpoint is not an allowed host"}


# ------------------------------------------------------------------ main

def run(corpus, evaluation_v1, v1, good, graphs):
    ev2 = manifest.load_evaluation_v2()
    store = Store()
    rows, soundness = [], []
    glob = {"failure_samples": []}
    for r in good:
        row, s = evaluate_run(r, graphs[(r["project"], r["config"])], store, ev2, glob)
        rows.append(row)
        soundness.extend(s)
        print(f"backfill {row['run']}: {row['covered']}/{row['dependency_doc_units']} covered "
              f"({row['profile']}); first failing: {row['first_failing_check']}", flush=True)
    latency = measure_latency(good, rows, store, ev2, graphs)
    snd = summarize_soundness(soundness)
    failed = [x for x in v1["runs"] if x["status"] != "ok"]
    result = {"runs": rows + failed, "soundness": snd, "failure_samples": glob["failure_samples"],
              "latency": latency, "producer": producer_cost(store),
              "plan": {k: store.plan[k] for k in ("policy", "platform", "canonical_types",
                                                  "unplanned", "packument_errors",
                                                  "refused_tarballs")},
              "plan_notes": plan_notes(store)}
    result["verdicts"] = {name: verdict(result, ev2, name) for name in
                          ("backfill", "backfill-partial")}
    for row in rows:
        for k in [k for k in row if k.startswith("_")]:
            row.pop(k)
    return result


def plan_notes(store):
    c = Counter()
    types_node = Counter()
    for p in store.plan["releases"].values():
        for k, v in p["notes"].items():
            c[k] += len(v)
        c["layout violations"] += len(p["violations"])
        if p["canonical_types"]:
            c["canonical @types/node added"] += 1
        types_node[p["root_has_types"] or "none"] += 1
    return {"counts": dict(c), "top_level_types_node_versions": len(types_node)}


def verdict(result, ev, name):
    b = ev["budgets"]
    rows = [r for r in result["runs"] if r.get("status") == "ok"]
    cand = [r["candidates"][name] for r in rows]
    med = rote.median
    lat = result["latency"]
    checks = {
        "min_unit_coverage": (med(r["unit_coverage"] for r in rows), ">=", b["min_unit_coverage"]),
        **{f"min_query_coverage_{op}": (med(x["query_coverage"][op] for x in cand), ">=",
                                        b[f"min_query_coverage_{op}"]) for op in OPS},
        "min_avoided_extraction_share": (med(r["work"]["declaration"]["avoided_share"]
                                             for r in rows), ">=",
                                         b["min_avoided_extraction_share"]),
        "max_context_establishment_share": (med(r["work"]["context_establishment_share"]
                                                for r in rows), "<=",
                                            b["max_context_establishment_share"]),
        "max_warm_query_p95_ms": (max((v["warm"]["p95_ms"] or 0) for v in lat.values()), "<=",
                                  b["max_warm_query_p95_ms"]),
        "max_cold_query_p95_ms": (max((v["cold"]["p95_ms"] or 0) for v in lat.values()), "<=",
                                  b["max_cold_query_p95_ms"]),
        "max_fetched_bytes_per_run_mib": (max(r["fetched_bytes"] for r in rows) / 2**20, "<=",
                                          b["max_fetched_bytes_per_run_mib"]),
        "max_failed_run_share": (1 - len(rows) / len(result["runs"]), "<=",
                                 b["max_failed_run_share"]),
        "required_answer_mismatches": (sum(x["answer_mismatches"] for x in cand)
                                       + result["soundness"]["failures"], "<=",
                                       b["required_answer_mismatches"]),
    }
    return {k: {"value": v, "op": op, "threshold": t,
                "pass": v is not None and (v >= t if op == ">=" else v <= t)}
            for k, (v, op, t) in checks.items()}
