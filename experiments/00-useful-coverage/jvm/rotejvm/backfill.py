"""The producer-backfill store (config/evaluation-v2.toml): applicability, soundness, coverage, cost.

Every release in the corpus closures was backfilled by the producer
(producer.py) without seeing any consumer. A consumer unit may use producer
facts for a fact part only when an applicability rule says the part cannot
differ from its own extraction:

  exact       the consumer's jvm-producer-v1 key (content_keys over its own
              closure at its own release) equals a producer variant's key:
              every input the tools observe is equal. All parts apply.
  interface   same jar bytes, same sources bytes, same multi-release selection
              and same tools: declarations, exports and unresolved_exports
              apply (v1's interface projection, found sound between
              consumers). References do not. When the variant joined javadoc
              (Java sources, so its declarations depend on the classpath),
              every type a declaration or export names, and the supertypes and
              outer classes of its class, must resolve on the consumer's
              closure exactly when they resolved on the producer's classpath
              (class lists from producer facts and producer classpath tables;
              a jar with neither leaves the unit undetermined). Same check as
              11's binder, applied per unit.

Soundness is measured, not assumed: for every consumer unit of every run, each
applied part is compared with the consumer's own local extraction (references
after naming defining units by content, `rel:<jar sha256>`). A difference in an
applied part is a correctness failure. The unclaimed candidate
`backfill-refs-projected` additionally applies references from the producer
variant at the consumer's release whenever the bytes match, and reports how
often and why they differ.
"""

import hashlib
import json
import random
import re
import statistics
import time
from collections import Counter, defaultdict
from compression import zstd

from rote00 import analyze as rote_analyze

from . import analyze as v1, extract, facts as factsmod, paths, producer

OPS = rote_analyze.OPS
answer = rote_analyze.answer
CANDIDATES = ("leave-one-out", "backfill", "backfill-partial", "backfill-refs-projected")


def real_path(p):
    for ph, real in (("$M2", str(paths.M2)), ("$ELIDE_M2", str(paths.ELIDE_M2))):
        if p.startswith(ph):
            return real + p[len(ph):]
    return p


# ------------------------------------------------------------------ applicability

def choose_variants(cu, jvm, ckey, rec):
    """Producer variants a consumer unit may use, per rule.

    cu: consumer unit (run.json); ckey: its jvm-producer-v1 key; rec: the
    producer record of the release with the same jar bytes. Returns
    (status, exact, interface, at_release): `exact` applies to every part,
    `interface` to declarations and exports, `at_release` is the variant at the
    consumer's release (for the unclaimed references projection).
    """
    if rec is None:
        return "not backfilled", None, None, None
    if rec["status"] != "ok":
        return f"producer: {rec['status']}", None, None, None
    csrc = cu["sources"]["sha256"] if cu["sources"] else None
    if rec.get("sources_sha256") != csrc:
        return "sources jar differs from the release's own", None, None, None
    variants = [v for v in rec["variants"] if v.get("iface")]
    exact = next((v for v in variants if v["key"] == ckey), None)
    same_mr = [v for v in variants if v["mr_selected"] == cu.get("mr_selected")]
    at_release = next((v for v in variants if v["release"] == jvm), None)
    if exact is not None:
        iface = exact
    elif same_mr:
        iface = next((v for v in same_mr if v["release"] in (jvm, None)), None) or \
            min(same_mr, key=lambda v: (abs(v["profile_release"] - jvm), v["profile_release"]))
    else:
        iface = None
    status = "exact" if exact else ("interface" if iface else "multi-release selection not produced")
    return status, exact, iface, at_release


TYPE_KINDS = {"class", "interface", "enum", "annotation", "record"}
DESC_CLASS = re.compile(r"L([A-Za-z0-9_/$]+)[;<]")


def class_table(decls, jvm_names):
    """JVM classes of one jar: path -> [superclass, interfaces] (types from ClassFacts)."""
    out = {}
    for key, fact in decls.items():
        path, _, kind = key.rpartition("|")
        if kind in TYPE_KINDS and "#" not in path:
            sig = fact.get("signature") or {}
            out[path] = [sig.get("superclass"), sorted(sig.get("interfaces") or ())]
    for key, v in (jvm_names or {}).items():
        path = key.rpartition("|")[0]
        if "#" not in path:
            out.setdefault(path, [v.get("superclass"), sorted(v.get("interfaces") or ())])
    return out


class ClassTables:
    """Class lists of jars by sha256 and multi-release selection: a produced release's own
    facts, else the producer's classpath table (producer.tables_main), else unknown."""

    def __init__(self, prod):
        self.by_sha = {r["jar_sha256"]: r for r in prod["releases"] if r["status"] == "ok"}
        idx = producer.TABLES / "index.json"
        self.tables = set(json.loads(idx.read_text())["tables"]) if idx.is_file() else set()
        lock = json.loads(paths.producer_lock().read_text())["releases"]
        self.coords_sha = {}
        for comps in lock.values():
            for coords, files in comps.items():
                for fname, sha in files.items():
                    if fname.endswith(".jar") and not fname.endswith("-sources.jar"):
                        self.coords_sha.setdefault(coords, sha)
        self.cache, self.tcache = {}, {}

    def _table(self, sha):
        if sha not in self.tcache:
            self.tcache[sha] = json.loads(zstd.decompress((producer.TABLES / f"{sha}.json.zst").read_bytes()))
        return self.tcache[sha]

    def mr_at(self, sha, release):
        """Multi-release selection the producer used for this jar at --release `release`."""
        rec = self.by_sha.get(sha)
        if rec is not None:
            v = next((v for v in rec["variants"] if v["profile_release"] == release), None) or \
                next(iter(rec["variants"]), None)
            return None if v is None else v["mr_selected"]
        if sha in self.tables:
            return self._table(sha)["variants"].get(str(release), "?")
        return "?"

    def classes(self, sha, mr):
        key = (sha, str(mr))
        if key not in self.cache:
            out = None
            rec = self.by_sha.get(sha)
            if rec is not None:
                v = next((v for v in rec["variants"] if v.get("iface") and v["mr_selected"] == mr), None)
                if v is not None:
                    f = producer.load_part(rec["release"], v["iface"])
                    out = class_table(f["declarations"], f.get("jvm_names"))
            elif sha in self.tables:
                it = self._table(sha)["iface"].get(str(mr))
                if it is not None:
                    out = class_table(it["declarations"], it.get("jvm_names"))
            self.cache[key] = out
        return self.cache[key]


def javadoc_classpath_ok(tables, cu, cunits, rec, iface, jvm):
    """Whether a javadoc-joined variant's declarations and exports carry over to this consumer
    (see the module docstring). Returns None when they do, else the reason."""
    if iface["release"] is None:
        return None  # class files only: no classpath dependence
    cons = [(cunits[d]["artifact"]["sha256"], cunits[d].get("mr_selected")) for d in cu["closure"]
            if cunits[d].get("artifact")]
    pshas = [tables.coords_sha.get(c) for c in iface.get("classpath") or ()]
    if None not in pshas and {s for s, _ in cons} == set(pshas):
        return None  # byte-identical classpath
    prod = [(s, tables.mr_at(s, iface["release"])) for s in pshas if s]
    c_its = [tables.classes(s, m) for s, m in cons]
    p_its = [tables.classes(s, m) for s, m in prod]
    c_unknown = any(it is None for it in c_its)
    p_unknown = any(it is None for it in p_its) or None in pshas
    cset = set().union(*(it for it in c_its if it is not None))
    pset = set().union(*(it for it in p_its if it is not None))
    f = producer.load_part(rec["release"], iface["iface"])
    own = class_table(f["declarations"], f.get("jvm_names"))
    cache = {}

    def same(t):
        if t in own or t.startswith("java.") or "." not in t:
            return True  # own class, JDK at the same --release, primitive or type variable
        if t not in cache:
            ic, ip = t in cset, t in pset
            cache[t] = ic == ip and not (not ic and c_unknown) and not (not ip and p_unknown)
        return cache[t]

    def supers_ok(cls):
        seen, stack = set(), [cls]
        while stack:
            c = stack.pop()
            if c in seen:
                continue
            seen.add(c)
            if not same(c):
                return False
            if c in own:
                sup, ifs = own[c]
                stack.extend(x for x in [sup, *ifs] if x)
                if "$" in c:
                    stack.append(c.rsplit("$", 1)[0])
        return True

    for part in ("declarations", "exports"):
        for key, fact in (f.get(part) or {}).items():
            path = key.rpartition("|")[0]
            cls, _, mem = path.partition("#")
            if not supers_ok(cls):
                return f"{part}: {cls} or a supertype resolves differently"
            types = []
            if "(" in mem:
                params = mem.split("(", 1)[1].rstrip(")")
                types += [t.split("<", 1)[0].rstrip("[]. ") for t in params.split(",") if t]
            sig = json.dumps((fact or {}).get("signature"))
            types += [m.replace("/", ".") for m in DESC_CLASS.findall(sig)]
            for t in types:
                if not same(t):
                    return f"{part}: {t} resolves differently"
    return None


def classify_ref_diffs(local, prod):
    """Why two identity-named reference lists differ, counted per source position."""
    def by_pos(refs):
        d = defaultdict(list)
        for o in refs:
            d[(o["file"], o["line"], o["col"], o["len"])].append(o["target"])
        return d
    a, b = by_pos(local), by_pos(prod)
    out = Counter()
    for pos in set(a) | set(b):
        ta, tb = sorted(a.get(pos, ())), sorted(b.get(pos, ()))
        if ta == tb:
            continue
        if not ta:
            out["occurrence only in producer facts"] += 1
            continue
        if not tb:
            out["occurrence only in consumer facts"] += 1
            continue
        for x, y in zip(ta, tb):
            if x == y:
                continue
            hx, _, sx = x.partition("|")
            hy, _, sy = y.partition("|")
            if hx == "unresolved" or hy == "unresolved":
                out["resolved on one side only (" + ("consumer" if hy == "unresolved" else "producer")
                    + " classpath resolves it)"] += 1
            elif sx == sy and hx.startswith("rel:") and hy.startswith("rel:"):
                out["same symbol, different defining jar (another version on the classpath)"] += 1
            elif sx == sy:
                out["same symbol, defining unit named differently (JDK vs jar)"] += 1
            else:
                out["different symbol (overload or member resolved differently)"] += 1
        if len(ta) != len(tb):
            out["different number of targets at one position"] += 1
    return out


def closure_diff(consumer_cids, producer_cids):
    """Module-level comparison of two classpaths: same, other versions, missing or extra modules."""
    def ga(cid):
        p = cid.split(":")
        return ":".join(p[:2] + p[3:]), p[2]
    c = dict(ga(x) for x in consumer_cids)
    p = dict(ga(x) for x in producer_cids)
    other = sorted(m for m in set(c) & set(p) if c[m] != p[m])
    return {"other_versions": other, "only_consumer": sorted(set(c) - set(p)),
            "only_producer": sorted(set(p) - set(c))}


def translate(refs, rel_to_key):
    """Producer references with `rel:<sha>` replaced by the consumer's own unit keys."""
    out = []
    for o in refs:
        head, sep, rest = o["target"].partition("|")
        if head.startswith("rel:") and head in rel_to_key:
            head = rel_to_key[head]
        out.append({**o, "target": f"{head}{sep}{rest}"})
    out.sort(key=lambda r: (r["file"], r["line"], r["col"], r["len"], r["target"]))
    return out


# ------------------------------------------------------------------ analysis

def analyze(corpus, evaluation, ev2, v1_result):
    prod = producer.load_producer()
    if prod is None:
        return {"status": "unmeasured", "reason": "no producer facts (run `python -m rotejvm producer`)"}
    releases_by_sha = {r["jar_sha256"]: r for r in prod["releases"]}
    tables = ClassTables(prod)
    cp_type_reasons = Counter()
    runs = v1.load_runs(corpus)
    good = [r for r in runs if v1.ok(r)]
    qcfg = evaluation["queries"]
    v1_rows = {row["run"]: row for row in v1_result["runs"]}
    part_checks = {p: Counter() for p in ("declarations", "exports", "unresolved_exports", "references")}
    by_language = defaultdict(Counter)   # dependency source language -> unit/reference counts
    target_check = defaultdict(Counter)  # referencing unit's language -> cross-unit target verdicts
    target_missing = defaultdict(Counter)
    failures = []
    ref_reasons, ref_units = Counter(), Counter()
    cp_diffs = Counter()
    status_counts = Counter()
    decl_diff_fields = Counter()
    per_run, lat_samples = [], new_samples()
    for r in runs:
        rid = f"{r['project']}/{r['config']}"
        if not v1.ok(r):
            per_run.append({"run": rid, "status": "failed"})
            continue
        summary = r["summary"]
        run_json = json.loads((paths.RUNS / r["project"] / r["config"] / "run.json").read_text())
        cunits = {u["id"]: u for u in run_json["units"]}
        rows = {u["unit"]: u for u in summary["units"]}
        jvm = summary["jvm"]
        toolchain = factsmod.toolchain_identity(run_json, evaluation)
        # Client key computation, measured: read each dependency jar's layout (multi-release
        # selection) and compute every jvm-producer-v1 key. Java-file counts come from the
        # producer's release record; checksums from the client's lock.
        t0 = time.process_time()
        for u in cunits.values():
            if u["kind"] != "private":
                mr, versions, _ = extract.jar_layout(real_path(u["artifact"]["file"]))
                assert extract.mr_selection(mr, versions, jvm) == u.get("mr_selected")
        ckeys = producer.content_keys(cunits, jvm, toolchain)
        key_cpu = time.process_time() - t0
        key_to_rel = {row["key"]: f"rel:{row['package']['checksum']}" for row in rows.values()}
        rel_to_key = defaultdict(set)
        for row in rows.values():
            rel_to_key[f"rel:{row['package']['checksum']}"].add(row["key"])
        rel_to_key = {k: next(iter(v)) for k, v in rel_to_key.items() if len(v) == 1}
        graph = v1.RunGraph(r)
        deps = [u for u in graph.units if v1.is_dep(u)]
        local = {u["key"]: v1.load_facts(r, u) for u in deps if u.get("facts")}
        served_iface, served_refs, served_refs_proj = {}, {}, {}
        fetched_files = []
        unit_rows = []
        for row in deps:
            cu = cunits[row["unit"]]
            rec = releases_by_sha.get(row["package"]["checksum"])
            if row["package"]["kind"] == "refused":
                status, exact, iface, at_rel = "refused", None, None, None
            elif not row.get("facts"):
                status, exact, iface, at_rel = "no local facts", None, None, None
            else:
                status, exact, iface, at_rel = choose_variants(cu, jvm, ckeys[row["unit"]], rec)
                if status == "interface":
                    why = javadoc_classpath_ok(tables, cu, cunits, rec, iface, jvm)
                    if why is not None:
                        status, iface = "interface: a named type resolves differently on the classpath", None
                        cp_type_reasons[why.split(":")[0]] += 1
            status_counts[status] += 1
            has_refs = bool(row.get("facts")) and local[row["key"]]["references"] is not None
            info = {"unit": row["unit"], "status": status, "has_refs": has_refs,
                    "decl": iface is not None, "refs": exact is not None and has_refs}
            if iface is not None:
                for part in ("declarations", "exports", "unresolved_exports"):
                    same = iface["part_digests"][part] == row["facts_part_digests"][part]
                    part_checks[part]["applied"] += 1
                    part_checks[part]["equal" if same else "different"] += 1
                    if not same:
                        failures.append({"run": rid, "unit": row["unit"], "part": part, "rule": status,
                                         "release": rec["release"], "variant_release": iface["release"]})
                        if part == "declarations":
                            pd = producer.load_part(rec["release"], iface["iface"])["declarations"]
                            ld = local[row["key"]]["declarations"]
                            for k in set(pd) | set(ld):
                                if pd.get(k) != ld.get(k):
                                    if k not in pd or k not in ld:
                                        decl_diff_fields["entry present on one side"] += 1
                                    else:
                                        for f in ld[k]:
                                            if ld[k][f] != pd[k].get(f):
                                                decl_diff_fields[f] += 1
                served_iface[row["key"]] = (rec["release"], iface)
                fetched_files.append(producer.PFACTS / extract.safe_id(rec["release"]) / iface["iface"])
            if has_refs:
                lrefs = producer.identity_refs(local[row["key"]]["references"], key_to_rel)
                ldig = factsmod.digest(lrefs)
                if exact is not None:
                    same = exact["part_digests"]["references"] == ldig
                    part_checks["references"]["applied"] += 1
                    part_checks["references"]["equal" if same else "different"] += 1
                    if not same:
                        failures.append({"run": rid, "unit": row["unit"], "part": "references", "rule": "exact",
                                         "release": rec["release"], "variant_release": exact["release"]})
                    served_refs[row["key"]] = (rec["release"], exact)
                    fetched_files.append(producer.PFACTS / extract.safe_id(rec["release"]) / exact["refs"])
                if at_rel is not None and at_rel.get("refs") and iface is not None:
                    # Unclaimed measurement: producer references at the consumer's release.
                    same = at_rel["part_digests"]["references"] == ldig
                    ref_units["equal" if same else "different"] += 1
                    ref_units["exact key" if exact is not None else "key differs"] += 1
                    if not same:
                        prefs = producer.load_part(rec["release"], at_rel["refs"])["references"]
                        ref_reasons.update(classify_ref_diffs(lrefs, prefs))
                        info["refs_differ"] = True
                    served_refs_proj[row["key"]] = (rec["release"], at_rel)
                    if exact is None:
                        cons = [cunits[d]["component"] for d in cu["closure"]]
                        d = closure_diff(cons, (rec.get("closure") or []))
                        kind = ("same classpath modules and versions" if not any(d.values()) else
                                "+".join(k for k in ("other_versions", "only_consumer", "only_producer")
                                         if d[k]))
                        cp_diffs[kind] += 1
                        cp_diffs["refs differ when " + kind] += 0 if same else 1
                elif has_refs:
                    ref_units["no producer variant at the consumer's release"] += 1
            lang = row.get("language") or "unknown"
            bl = by_language[lang]
            bl["unit_pairs"] += 1
            bl["unit_pairs_with_references"] += has_refs
            bl["references_null"] += bool(row.get("facts")) and not has_refs
            bl["declarations_applied"] += iface is not None
            if has_refs:
                bl["references_local"] += len(local[row["key"]]["references"])
                if exact is not None:
                    bl["references_applied_units"] += 1
                    bl["references_applied"] += len(local[row["key"]]["references"])
                    bl["references_applied_equal_units"] += exact["part_digests"]["references"] == ldig
            unit_rows.append(info)
        check_targets(deps, local, target_check, target_missing)
        # Verification: SHA-256 over every fetched object, measured.
        t0 = time.process_time()
        fetched = 0
        for f in fetched_files:
            data = f.read_bytes()
            fetched += len(data)
            hashlib.sha256(data).digest()
        verify_cpu = time.process_time() - t0

        served = Served(served_iface, {"exact": served_refs, "projected": served_refs_proj}, rel_to_key)

        rng = random.Random(f"{qcfg['seed']}:{rid}")
        queries = v1.sample_queries(graph, qcfg, rng, local)
        direct = graph.direct()
        applicable = {
            "declaration": {k for k in served_iface},
            "prefix": {k for k in served_iface},
            "references": {k for k in served_refs},
            "references-projected": {k for k in served_refs_proj},
        }
        work_of = {"declaration": lambda u: u.get("cpu_s") or 0.0, "prefix": lambda u: u.get("cpu_s") or 0.0,
                   "references": lambda u: u.get("refs_cpu_s") or 0.0}
        cov = {c: {} for c in ("backfill", "backfill-partial", "backfill-refs-projected")}
        mism = Counter()
        for op in OPS:
            full, partial_scores, full_proj = 0, [], 0
            for q in queries[op]:
                scope = v1.scope_of(op, q, graph, direct)
                want = answer(op, q, scope, lambda k: local[k])
                app = applicable[op]
                covered = [u for u in scope if u["key"] in app]
                total_w = sum(work_of[op](u) for u in scope)
                local_w = sum(work_of[op](u) for u in scope if u["key"] not in app)
                if not scope or len(covered) == len(scope):
                    full += 1
                    if scope and answer(op, q, scope, lambda k: served.get(k, "exact")) != want:
                        mism["backfill"] += 1
                partial_scores.append(1.0 if not scope else
                                      (1 - local_w / total_w) if total_w else len(covered) / len(scope))
                merged = answer(op, q, scope, lambda k: served.get(k, "exact") if k in app else local[k])
                if merged != want:
                    mism["backfill-partial"] += 1
                if op == "references":
                    papp = applicable["references-projected"]
                    if not scope or all(u["key"] in papp for u in scope):
                        full_proj += 1
                        if scope and answer(op, q, scope, lambda k: served.get(k, "projected")) != want:
                            mism["backfill-refs-projected"] += 1
            n = len(queries[op])
            cov["backfill"][op] = full / n if n else None
            cov["backfill-partial"][op] = statistics.fmean(partial_scores) if partial_scores else None
            cov["backfill-refs-projected"][op] = (full_proj / n if n else None) if op == "references" \
                else cov["backfill"][op]
        ctx = summary["context"]["user_s"] + summary["context"]["sys_s"]
        client = key_cpu + verify_cpu
        base_d = ctx + sum(u.get("cpu_s") or 0 for u in deps)
        base_r = ctx + sum(u.get("refs_cpu_s") or 0 for u in deps)
        reuse_d = ctx + client + sum(u.get("cpu_s") or 0 for u in deps if u["key"] not in served_iface)
        reuse_r = ctx + client + sum(u.get("refs_cpu_s") or 0 for u in deps if u["key"] not in served_refs)
        reuse_rp = ctx + client + sum(u.get("refs_cpu_s") or 0 for u in deps if u["key"] not in served_refs_proj)
        extraction = sum((u.get("cpu_s") or 0) + (u.get("refs_cpu_s") or 0) for u in deps)
        avoided_extraction = sum((u.get("cpu_s") or 0) for u in deps if u["key"] in served_iface) + \
            sum((u.get("refs_cpu_s") or 0) for u in deps if u["key"] in served_refs)
        n = len(deps)
        all_facets = sum(1 for i in unit_rows if i["decl"] and (i["refs"] or not i["has_refs"]))
        refs_units = [i for i in unit_rows if i["has_refs"]]
        v1row = v1_rows.get(rid, {})
        per_run.append({
            "run": rid, "status": "ok", "resolver": r["resolver"], "language": r["language"], "jvm": jvm,
            "dependency_doc_units": n,
            "unit_coverage": all_facets / n if n else None,
            "facet_coverage": {"declarations_exports": sum(1 for i in unit_rows if i["decl"]) / n if n else None,
                               "references": (sum(1 for i in refs_units if i["refs"]) / len(refs_units))
                               if refs_units else None,
                               "references_units": len(refs_units)},
            "applicability": dict(Counter(i["status"] for i in unit_rows)),
            "query_coverage": cov["backfill"], "partial_query_coverage": cov["backfill-partial"],
            "refs_projected_query_coverage": cov["backfill-refs-projected"]["references"],
            "answer_mismatches": mism["backfill"], "partial_answer_mismatches": mism["backfill-partial"],
            "refs_projected_answer_mismatches": mism["backfill-refs-projected"],
            "query_counts": {op: len(queries[op]) for op in OPS},
            "work": {
                "context_establishment_cpu_s": ctx, "context_establishment_wall_s": summary["context"]["wall_s"],
                "key_computation_cpu_s": key_cpu, "verification_cpu_s": verify_cpu,
                "context_establishment_share": (ctx + client) / base_d if base_d else 0.0,
                "declaration": {"base_cpu_s": base_d, "reuse_cpu_s": reuse_d,
                                "avoided_share": (base_d - reuse_d) / base_d if base_d else 0.0},
                "references": {"base_cpu_s": base_r, "reuse_cpu_s": reuse_r,
                               "avoided_share": (base_r - reuse_r) / base_r if base_r else 0.0},
                "references_projected": {"reuse_cpu_s": reuse_rp,
                                         "avoided_share": (base_r - reuse_rp) / base_r if base_r else 0.0},
                "extraction_only_avoided_share": avoided_extraction / extraction if extraction else 0.0},
            "fetched_facts_bytes": fetched,
            "leave_one_out": {"unit_coverage": v1row.get("unit_coverage"),
                              "query_coverage": v1row.get("query_coverage"),
                              "avoided_share": ((v1row.get("work") or {}).get("declaration") or {}).get("avoided_share"),
                              "context_establishment_share": (v1row.get("work") or {}).get("context_establishment_share"),
                              "fetched_facts_bytes": v1row.get("fetched_facts_bytes")},
        })
        # The latency pass runs per run: keeping every run's decoded local and served facts
        # until one pass at the end took over 20 GiB on this corpus (2026-12-04).
        measure_latency([(queries, graph, direct, served, local, applicable, r)], ev2, lat_samples)
        served.cache.clear()
        local = None
    latency = latency_summary(lat_samples)
    return {"status": "ok", "runs": per_run,
            "by_language": {k: dict(v) for k, v in sorted(by_language.items())},
            "reference_targets": {k: {**dict(v), "missing_top": dict(target_missing[k].most_common(12))}
                                  for k, v in sorted(target_check.items())},
            "soundness": {
                "parts": {p: dict(c) for p, c in part_checks.items()}, "failures": failures,
                "declaration_difference_fields": dict(decl_diff_fields)},
            "applicability": dict(status_counts),
            "interface_type_check_refusals": dict(cp_type_reasons),
            "references_at_consumer_release": {"units": dict(ref_units), "reasons": dict(ref_reasons.most_common()),
                                               "classpath": dict(cp_diffs)},
            "latency": latency, "producer": producer_summary(prod),
            "ecosystem": ecosystem(prod)}


def check_targets(deps, local, verdicts, missing):
    """Independent cross-check of reference naming: does each target that names another
    dependency unit name a declaration (or a JVM name of a Kotlin class) of that unit?

    The two sides are produced by different tools: javac / kotlinc plugins name
    targets from compiler symbols; ClassFacts names declarations from class files
    and Kotlin metadata. A target that names no declaration is either non-API
    (internal, private, package-private, synthetic) or a naming disagreement."""
    names = {}
    for u in deps:
        f = local.get(u["key"])
        if f is not None:
            names[u["key"]] = set(f["declarations"]) | set(f.get("jvm_names") or ())
    for u in deps:
        f = local.get(u["key"])
        if f is None or f["references"] is None:
            continue
        lang = u.get("language") or "unknown"
        for r in f["references"]:
            head, _, rest = r["target"].partition("|")
            if head == u["key"] or head not in names or rest.startswith("src:"):
                continue
            kotlin = rest.startswith("kotlin:")
            tag = "kotlin_target" if kotlin else "jvm_target"
            ok = rest in names[head]
            verdicts[lang][f"{tag}:{'declared' if ok else 'not_declared'}"] += 1
            if not ok:
                sym, _, kind = rest.rpartition("|")
                missing[lang][kind + (" (class literal)" if sym.endswith("#class") else "")] += 1


class Served:
    """Producer facts as a consumer serves them: interface parts from one variant, references
    (when applicable) from another, translated to the consumer's own unit keys."""

    def __init__(self, iface, refs_by_mode, rel_to_key):
        self.iface, self.refs_by_mode, self.rel_to_key = iface, refs_by_mode, rel_to_key
        self.cache = {}

    def load(self, key, mode):
        if key not in self.iface:
            return None
        rel, iv = self.iface[key]
        f = dict(producer.load_part(rel, iv["iface"]))
        src = self.refs_by_mode[mode].get(key)
        f["references"] = translate(producer.load_part(src[0], src[1]["refs"])["references"],
                                    self.rel_to_key) if src else None
        return f

    def get(self, key, mode):
        if (key, mode) not in self.cache:
            self.cache[(key, mode)] = self.load(key, mode)
        return self.cache[(key, mode)]


def new_samples():
    return {op: {"warm": [], "cold": []} for op in OPS}


def measure_latency(inputs, ev2, samples=None):
    """Warm (decoded in memory) and cold (decompress, merge, translate per query) answers.

    Units the store does not serve for the operation are answered from the
    client's own local facts (partial answers), decompressed per query when cold.
    With `samples` (from `new_samples`) the timings are added to it and the
    summary is left to `latency_summary`, so the caller can pass one run at a time."""
    reps = ev2["simulation"]["repetitions"]
    own = samples is None
    if own:
        samples = new_samples()
    for queries, graph, direct, served, local, applicable, run in inputs:
        warm = {}

        def warm_load(key, op):
            if key not in applicable[op]:
                return local[key]
            if key not in warm:
                warm[key] = served.load(key, "exact")
            return warm[key]

        def cold_load(key, op):
            # Uncovered units come from the client's own compressed local facts.
            return served.load(key, "exact") if key in applicable[op] else v1.load_facts(run, graph.by_key[key])
        for op in OPS:
            for q in queries[op][:50]:
                scope = v1.scope_of(op, q, graph, direct)
                answer(op, q, scope, lambda k: warm_load(k, op))
                for _ in range(reps):
                    t0 = time.perf_counter()
                    answer(op, q, scope, lambda k: warm_load(k, op))
                    samples[op]["warm"].append((time.perf_counter() - t0) * 1000)
                t0 = time.perf_counter()
                answer(op, q, scope, lambda k: cold_load(k, op))
                samples[op]["cold"].append((time.perf_counter() - t0) * 1000)
    return latency_summary(samples) if own else None


def latency_summary(samples):
    out = {}
    for op in OPS:
        out[op] = {}
        for mode in ("warm", "cold"):
            v = samples[op][mode]
            out[op][mode] = {"n": len(v), "p50_ms": v1.pct(v, 0.5), "p95_ms": v1.pct(v, 0.95),
                             "p99_ms": v1.pct(v, 0.99), "max_ms": max(v) if v else None}
    return out


# ------------------------------------------------------------------ producer and ecosystem cost

def producer_summary(prod):
    recs = prod["releases"]
    ok = [r for r in recs if r["status"] == "ok"]
    ctx = prod["context"]
    res_cpu = ctx["user_s"] + ctx["sys_s"]
    per_release_res = res_cpu / max(1, ctx["resolved"])
    cpu = [r["cpu_s"] + per_release_res for r in ok]
    size = [r["facts_zst_bytes"] for r in ok]
    variants = [v for r in ok for v in r["variants"]]
    return {"releases": len(recs), "ok": len(ok), "status": dict(Counter(r["status"] for r in recs)),
            "variants": len(variants), "indexed_variants": sum(1 for v in variants if v["release"] is not None),
            "resolution_cpu_s": res_cpu, "resolution_wall_s": ctx["wall_s"],
            "resolution_cpu_s_per_release": per_release_res,
            "extraction_cpu_s": sum(r["cpu_s"] for r in ok), "extraction_wall_s": prod["wall_s"],
            "workers": prod["workers"],
            "cpu_s_per_release": {"mean": statistics.fmean(cpu) if cpu else None,
                                  "median": statistics.median(cpu) if cpu else None,
                                  "max": max(cpu, default=None)},
            "facts_zst_bytes_per_release": {"mean": statistics.fmean(size) if size else None,
                                            "median": statistics.median(size) if size else None,
                                            "total": sum(size)},
            "input_bytes": sum((r.get("jar_bytes") or 0) + (r.get("sources_bytes") or 0) for r in ok),
            "javac_errors": sum(1 for v in variants if (v.get("refs_errors") or 0) > 0),
            "kotlinc_errors": sum(1 for v in variants if (v.get("kotlin_refs_errors") or 0) > 0),
            "kotlin_indexed_variants": sum(1 for v in variants if v.get("kotlin_refs_exit") is not None),
            "kotlin_refs_cpu_s": sum(v.get("kotlin_refs_cpu_s") or 0 for v in variants),
            "facts_errors": sum(1 for v in variants if v.get("facts") is None and not v.get("iface"))}


def ecosystem(prod):
    """Extrapolate producer cost to every published version of the corpus modules, and to Central."""
    path = producer.CENTRAL_DIR / "metadata.json"
    if not path.is_file():
        return {"status": "unmeasured", "reason": "Central metadata not fetched (`make build`)"}
    meta = json.loads(path.read_text())
    ctx = prod["context"]
    per_res = (ctx["user_s"] + ctx["sys_s"]) / max(1, ctx["resolved"])
    by_module = defaultdict(list)
    for r in prod["releases"]:
        if r["status"] == "ok":
            g, a, _, _ = producer.coordinates_of(
                next(e["central_path"] for e in json.loads(paths.producer_inventory().read_text())["releases"]
                     if e["release"] == r["release"]))
            by_module[f"{g}:{a}"].append(r)
    modules, missing = {}, []
    cpu_total = bytes_total = 0.0
    versions_total = measured_total = 0
    for ga, m in sorted(meta["modules"].items()):
        if "versions" not in m:
            missing.append(ga)
            continue
        recs = by_module.get(ga)
        n = len(m["versions"])
        versions_total += n
        if not recs:
            missing.append(ga)
            continue
        c = statistics.fmean(r["cpu_s"] + per_res for r in recs)
        b = statistics.fmean(r["facts_zst_bytes"] for r in recs)
        modules[ga] = {"versions": n, "measured_releases": len(recs), "cpu_s_per_release": c,
                       "facts_zst_bytes_per_release": b}
        cpu_total += n * c
        bytes_total += n * b
        measured_total += n
    ok = [r for r in prod["releases"] if r["status"] == "ok"]
    cpu = [r["cpu_s"] + per_res for r in ok]
    size = [r["facts_zst_bytes"] for r in ok]
    search = meta.get("central_search") or {}
    broader = {"status": "unmeasured", "reason": search.get("gav_error") or "no Central search count"}
    if search.get("gav"):
        broader = {"status": "rough", "gav": search["gav"], "ga": search.get("ga"),
                   "cpu_s_median_basis": search["gav"] * statistics.median(cpu),
                   "cpu_s_mean_basis": search["gav"] * statistics.fmean(cpu),
                   "bytes_median_basis": search["gav"] * statistics.median(size),
                   "bytes_mean_basis": search["gav"] * statistics.fmean(size),
                   "basis": "Central search index count of group:artifact:version entries (any packaging) "
                            "times the corpus per-release median/mean; the share of versions with a jar and "
                            "sources jar, and how representative the corpus releases are, are unmeasured"}
    return {"status": "ok", "fetched_at": meta["fetched_at"], "modules": modules,
            "modules_without_metadata_or_measurement": missing,
            "all_versions": {"modules": len(modules), "versions": measured_total,
                             "versions_listed_all_modules": versions_total,
                             "cpu_s": cpu_total, "facts_zst_bytes": bytes_total,
                             "basis": "per module: every version listed in its maven-metadata.xml times the mean "
                                      "measured producer CPU and facts bytes of that module's backfilled "
                                      "release(s) in this corpus"},
            "central": broader}
