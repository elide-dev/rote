"""The serving path: per consumer configuration, select a lazy view and answer 00's queries.

For one 00 project configuration (a consumer):

1. Scope: 00's dependency doc units, direct dependencies and per-query scopes
   (00's RunGraph, read-only).
2. Store availability: layer records whose producer may serve this consumer.
   `lopo` (scored) admits only other projects' production, as 00 simulated;
   `diagnostic` admits every producer, to exercise the path on every query.
3. Trust: the consumer's 05 client has accepted its closure; `use(root)` gives
   fresh / stale / refused for every root in scope, at query time.
4. Selection: 03's `select` binds the admitted layers into a SelectionRoot.
   Layers whose root `use()` refuses are excluded with that reason (SEL-2);
   unsupported schemas are excluded by 03's rule. 03's `LazyView` serves decl.
5. Gating: a query is served only when every unit in its scope has an admitted
   layer and the facet it needs is produced and within the object cap.
   Otherwise it falls back to local extraction, with the first reason recorded.
   A not-analyzed references facet is `unsupported`, never an empty answer
   (00 and 06 both treat it as zero rows).
6. Answers: decl through `LazyView.decl` over the decl tree (verified reader);
   prefix and references are queued for 06's scalar engine (engine.py).
   Expected answers are 00's `answer()` over the consumer's own local facts.
"""

import random
import time
from collections import Counter

from . import engine, ext, inventory, paths, store

OPS = ("declaration", "prefix", "references")
FRESH, STALE = "fresh", "stale"


def modules():
    ext.install()
    from rote00 import analyze, manifest
    import rote03.select as select
    import rote03.query as query
    import rote03.tree as tree
    import rote03.model as model
    return analyze, manifest, select, query, tree, model


def project_of(run_id):
    return run_id.split("/", 1)[0]


class Pilot:
    def __init__(self, inv, st, evaluation, profile_cfg):
        (self.analyze, manifest, self.select, self.query, self.tree,
         self.model) = modules()
        self.inv, self.st, self.ev, self.pcfg = inv, st, evaluation, profile_cfg
        self.profile = store.tree_profile(profile_cfg)
        if self.profile.identity != st["profile"]:
            raise SystemExit("store was built under another layout profile: run `make clean build`")
        self.trees = store.tree_store()
        self.corpus = manifest.load_corpus()
        self.runs = {f"{r['project']}/{r['config']}": r
                     for r in self.analyze.load_runs(self.corpus)}
        import tomllib
        ev00 = tomllib.loads((paths.EXP["00"] / "config" / "evaluation-v1.toml").read_text())
        self.qcfg = ev00["queries"]
        self.catalog = st["catalog"]
        self.base_view = inventory.digest(sorted(r["layer"] for r in self.catalog))
        self.by_instance = {}
        for rec in self.catalog:
            self.by_instance.setdefault(rec["instance"], []).append(rec)

    # ----------------------------------------------------------------- consumer
    def prepare(self, rid, limit=None):
        """00's graph, local facts and sampled queries for one consumer."""
        r = self.runs[rid]
        a = self.analyze
        graph = a.RunGraph(r)
        local = {}
        for u in graph.units:
            if u["tool"] == "rustdoc" and u.get("facts"):
                local[u["key"]] = a.load_facts(r, u)
        rng = random.Random(f"{self.qcfg['seed']}:{rid}")
        queries = a.sample_queries(r, graph, self.qcfg, rng, local)
        if limit:
            queries = {op: qs[:limit] for op, qs in queries.items()}
        direct = a.direct_dep_docs(graph)
        deps = [u for u in graph.units if a.is_dep_doc(u)]
        return {"rid": rid, "r": r, "graph": graph, "local": local, "deps": deps,
                "direct": direct, "queries": {"declaration": queries["declaration"],
                                              "prefix": queries["prefix"],
                                              "references": queries["references"]}}

    def scope(self, c, op, q):
        """00's scope for a query (memoized per consumer: 00 recomputes closures per call)."""
        g = c["graph"]
        if op == "declaration":
            return [g.by_key[q[0]]]
        if op == "prefix":
            return c["direct"]
        cache = c.setdefault("scope_cache", {})
        head = q.split("|", 1)[0]
        if head not in cache:
            cache[head] = g.dependents_scope(head)
        return cache[head]

    def view(self, c, mode, client, catalog=None, extra_status=None):
        """Select a lazy view for consumer `c` under store `mode` and trust `client`."""
        rid = c["rid"]
        closure = sorted({u["key"] for u in c["deps"]
                          if u["package"].get("kind") == "registry" and u.get("facts")})
        t0 = time.perf_counter()
        decisions = {k: client.use(k) for k in closure}
        cat = catalog if catalog is not None else [
            rec for k in closure for rec in self.by_instance.get(k, ())
            if mode == "diagnostic" or project_of(rec["producer"]) != c["r"]["project"]]
        status = {}
        for rec in cat:
            d = decisions.get(rec["instance"])
            if d is not None and d.verdict not in (FRESH, STALE):
                status[rec["layer"]] = f"trust:{d.reason}"
        status.update(extra_status or {})
        sel = self.select.select(
            self.profile.hasher, cat, closure=closure, context=rid, scope="closure-v1",
            base_view=self.base_view,
            profiles={"layout": self.profile.identity, "leaves": self.st["leaf_identity"]},
            policy=self.pcfg["selection"]["policy"], trust=self.pcfg["selection"]["trust"],
            status=status)
        view = self.query.LazyView(sel)
        select_s = time.perf_counter() - t0
        stored = {rec["instance"] for rec in cat}
        excluded = {}
        for e in sel.excluded:
            excluded.setdefault(e["instance"], e["reason"])
        return {"selection": sel, "view": view, "decisions": decisions, "stored": stored,
                "excluded": excluded, "usable": set(view.inputs), "select_s": select_s,
                "catalog_size": len(cat)}

    def reason(self, v, u, op):
        """None when unit `u` can serve `op`, else the refusal/fallback reason."""
        if u["package"].get("kind") != "registry" or not u.get("facts"):
            return "refused-artifact"
        k = u["key"]
        if k not in v["stored"]:
            return "missing-variant"
        if k not in v["usable"]:
            return v["excluded"].get(k, "not-selected")
        su = self.st["units"][k]
        if op == "references" and su["ref_cov"] != self.model.COMPLETE:
            return ("unsupported:references-not-analyzed"
                    if su["ref_cov"] == self.model.NOT_ANALYZED else f"refused:{su['ref_cov']}")
        if op == "prefix" and su["export"] is None:
            return f"refused:{su['export_cov']}"
        return None

    def gate(self, c, v, client, op, q):
        """Serve-or-fallback decision for one query; timed including use() calls."""
        t0 = time.perf_counter_ns()
        scope = self.scope(c, op, q)
        reasons, stale = [], False
        for u in scope:
            if u["package"].get("kind") == "registry" and u.get("facts"):
                d = client.use(u["key"])
                if d.verdict == STALE:
                    stale = True
            r = self.reason(v, u, op)
            if r:
                reasons.append(r)
        ns = time.perf_counter_ns() - t0
        if reasons:
            return scope, "fallback", Counter(reasons).most_common(1)[0][0], ns
        return scope, ("served-stale" if stale else "served"), None, ns

    def serve_consumer(self, c, v, client, mode, answer=True, warm_reps=3):
        """Gate every query; answer decl now, queue prefix/references for the engine."""
        rid, local = c["rid"], c["local"]
        rows, engine_q = [], []
        session = self.tree.Reader(self.trees, self.profile)
        fetched_tree = {}
        fetched_leaves = set()
        for op in OPS:
            for i, q in enumerate(c["queries"][op]):
                scope, status, reason, gate_ns = self.gate(c, v, client, op, q)
                row = {"id": f"{mode}|{rid}|{op}|{i}", "run": rid, "op": op, "status": status,
                       "reason": reason, "gate_ns": gate_ns, "scope": len(scope),
                       "scope_keys": [u["key"] for u in scope]}
                rows.append(row)
                if not status.startswith("served") or not answer:
                    continue
                if op == "declaration":
                    key, name = q
                    expected = local[key]["declarations"].get(name)
                    reader = self.tree.Reader(self.trees, self.profile)
                    t0 = time.perf_counter_ns()
                    a = v["view"].decl(reader, key, name)
                    row["cold_ns"] = time.perf_counter_ns() - t0
                    row["objects"] = reader.objects - 1   # after the layer root
                    row["object_bytes"] = reader.bytes
                    for oid in reader.cache:
                        fetched_tree[oid] = len(self.trees.get(oid))
                    session_a = v["view"].decl(session, key, name)  # warm-up
                    warm = []
                    for _ in range(warm_reps):
                        t0 = time.perf_counter_ns()
                        session_a = v["view"].decl(session, key, name)
                        warm.append(time.perf_counter_ns() - t0)
                    row["warm_ns"] = warm
                    want = [expected] if expected is not None else []
                    row["ok"] = (a["rows"] == want and session_a["rows"] == want
                                 and a["complete"] and not a["conflict"]
                                 and a["view"] == v["selection"].root)
                    row["complete"] = a["complete"]
                else:
                    if not scope:
                        row["ok"], row["cold_ns"], row["warm_ns"] = True, 0, [0]
                        row["note"] = "empty scope (00 counts it covered)"
                        continue
                    expected = self.analyze.answer(op, q, scope, lambda k: local[k])
                    engine_q.append({"id": row["id"], "run": f"{mode}|{rid}", "op": op,
                                     "q": q, "scope": row["scope_keys"],
                                     "expected": [list(h) for h in expected]})
                    facet = "ref" if op == "references" else "export"
                    for u in scope:
                        fetched_leaves.update(self.st["units"][u["key"]][facet] or ())
        leaf_bytes = sum(self.st["objects"][i]["zlen"] for i in fetched_leaves)
        return rows, engine_q, {"tree_bytes": sum(fetched_tree.values()),
                                "tree_objects": len(fetched_tree),
                                "leaf_zst_bytes": leaf_bytes, "leaf_objects": len(fetched_leaves)}

    # ----------------------------------------------------------------- whole mode
    def run_mode(self, mode, trust, consumers=None, limit=None, timing=None):
        """Every consumer under one store mode; returns per-run rows and query rows."""
        timing = timing or self.ev["timing"]
        out_runs, all_rows, all_engine = [], [], []
        rids = consumers or [c["run"] for c in self.inv["consumers"]]
        for rid in rids:
            c = self.prepare(rid, limit)
            client = trust.client(rid)
            acc = trust.accept_closure(client, [u["key"] for u in c["deps"]])
            v = self.view(c, mode, client)
            rows, eq, fetched = self.serve_consumer(c, v, client, mode,
                                                    warm_reps=timing["decl_warm_repetitions"])
            covered = v["usable"] & {u["key"] for u in c["deps"]}
            w = self.analyze.work(c["r"], c["graph"], covered)
            n_deps = len(c["deps"])
            # 00 counts dependency doc units as a list (a key can occur twice in a graph).
            n_cov = sum(1 for u in c["deps"] if self.reason(v, u, "declaration") is None)
            out_runs.append({
                "run": rid, "mode": mode, "status": "ok",
                "dependency_doc_units": n_deps,
                "admitted": sum(1 for u in c["deps"] if u["package"].get("kind") == "registry"),
                "stored": len(v["stored"]), "usable": n_cov,
                "unit_coverage": n_cov / n_deps if n_deps else None,
                "selection_root": v["selection"].root, "selection_bytes": v["selection"].bytes,
                "catalog_layers": v["catalog_size"],
                "excluded": Counter(e["reason"] for e in v["selection"].excluded),
                "trust": {k: acc[k] for k in ("purls", "cpu_s", "bytes", "verify_ops")},
                "trust_refused": acc["refused"],
                "decisions": Counter(d.verdict for d in v["decisions"].values()),
                "select_s": v["select_s"], "work": w, "fetched": fetched,
                "query_counts": {op: len(c["queries"][op]) for op in OPS},
            })
            all_rows += rows
            all_engine += eq
            print(f"  {mode} {rid}: units {n_cov}/{n_deps} usable, served "
                  + ", ".join(f"{op} {sum(1 for x in rows if x['op'] == op and x['status'].startswith('served'))}"
                              f"/{len(c['queries'][op])}" for op in OPS), flush=True)
            del c
        bench, samples = engine.run(mode, all_engine, self.st, timing)
        for row in all_rows:
            s = samples.get(row["id"])
            if s:
                row["cold_ns"] = s["cold"][0]["total_ns"] if s["cold"] else None
                row["warm_ns"] = [x["total_ns"] for x in s["warm"]]
                row["engine"] = {"cold": s["cold"][0] if s["cold"] else None,
                                 "warm_peak_bytes": max((x["peak_bytes"] for x in s["warm"]),
                                                        default=0)}
        mism = sum(c["mismatch_count"] for c in bench.get("correctness", [])
                   if c.get("mode") == "warm")
        timed_mism = sum(c["mismatch_count"] for c in bench.get("correctness", [])
                         if c.get("mode") == "timed")
        for row in all_rows:
            if row["op"] != "declaration" and row["status"].startswith("served") \
                    and "ok" not in row:
                row["ok"] = None   # judged by the engine in aggregate (below)
        engine_summary = {k: bench.get(k) for k in ("failures", "max_rss_bytes", "wall_s",
                                                     "variants", "objects", "returncode",
                                                     "skipped")}
        engine_summary["answer_mismatches"] = mism + timed_mism
        engine_summary["queries"] = len(all_engine)
        engine_summary["mismatch_examples"] = [m for c in bench.get("correctness", [])
                                               for m in c.get("mismatches", [])][:10]
        return {"runs": out_runs, "rows": all_rows, "engine": engine_summary}
