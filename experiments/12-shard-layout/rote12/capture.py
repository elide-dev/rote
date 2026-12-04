"""Reproduce experiment 00's sampled queries, scopes and expected answers.

Each ecosystem harness of 00 (rote00, rotejvm, rotets) is imported read-only.
Its own producer-backfill analysis runs unchanged up to the point where it
measures latency; that function is replaced by one that captures its inputs
(queries, scopes, applicability, store bindings) and stops the analysis. So the
queries are exactly 00's: same seed, same sampler, same scopes.

Every scope unit is bound to one object of 00's store:

  applicable     00's applicability rule served the unit from producer facts
                 (Rust/TS: its covered set; JVM: served for the operation).
                 The binding is the one 00 used.
  release-bound  the rule refused the unit, so 00 answered it from local facts.
                 Here it is bound to the producer facts of its own release under
                 a fixed profile (rule per ecosystem below). The answer may then
                 differ from the consumer's local truth; that is 11's problem,
                 not the layout's, and it is reported separately.

A query is `applicable` when every scope unit is. Units whose release has no
producer facts at all cannot be bound and their queries are excluded (counted).

Expected answers are computed by 00's `answer()` over 00's whole-release
objects with these bindings (JVM: through 00's own `Served` loader, which
translates producer references to consumer keys). The query is also written in
the store's identity space (`qi`) for the layouts, which never see consumer
keys.
"""

import hashlib
import json
import sys
import time
from collections import Counter
from compression import zstd

from . import paths


class Captured(Exception):
    pass


def need(eco):
    h = paths.HARNESS[eco]
    probes = {
        "rust": [h / "build" / "producer" / "plan.json", h / "build" / "producer" / "facts"],
        "jvm": [h / "build" / "producer" / "facts", h / "build" / "facts"],
        "ts": [h / "build" / "producer" / "plan.json", h / "build" / "producer" / "out"],
    }[eco]
    facts = list((h / "build" / "facts").glob("*/*/units.json"))
    missing = [p for p in probes if not p.exists()] + ([] if facts else [h / "build" / "facts"])
    if missing:
        raise SystemExit(f"experiment 00 ({eco}) inputs are missing: "
                         f"{', '.join(str(m.relative_to(paths.HERE.parent)) for m in missing)}. "
                         f"Run: {paths.MAKE_00[eco]}")


def _import(eco):
    sys.dont_write_bytecode = True  # 00 is read-only
    for p in (paths.EXP00, paths.HARNESS[eco]):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))


def rel(p):
    return str(p.resolve().relative_to(paths.EXP00))


class Loader:
    """Whole-object loader over 00's files, bounded cache (memory)."""

    def __init__(self, limit=64):
        self.cache = {}
        self.limit = limit

    def __call__(self, path):
        f = self.cache.get(path)
        if f is None:
            if len(self.cache) >= self.limit:
                self.cache.clear()
            f = json.loads(zstd.decompress((paths.EXP00 / path).read_bytes()))
            self.cache[path] = f
        return f


def jsonable(x):
    return json.loads(json.dumps(x))


# ------------------------------------------------------------------ Rust

def capture_rust():
    _import("rust")
    from rote00 import analyze, backfill, manifest, projection, v2
    from rote00 import facts as factsmod
    got = {}

    def cap(good, graphs, rows, store, ev):
        got.update(good=good, graphs=graphs, rows=rows, store=store, ev=ev)
        raise Captured

    backfill.measure_latency = cap
    corpus = manifest.load_corpus()
    ev = manifest.load_evaluation(manifest.EVALUATION_V2)
    try:
        backfill.analyze_backfill(corpus, ev)
    except Captured:
        pass
    store = got["store"]
    by_run = {row["run"]: row for row in got["rows"] if row["status"] == "ok"}
    load = Loader()
    queries, excluded = [], Counter()
    for r in got["good"]:
        rid = f"{r['project']}/{r['config']}"
        row = by_run[rid]
        graph = got["graphs"][(r["project"], r["config"])]
        closures = v2.Closures(graph)
        ident = {u["key"]: factsmod.release_identity(u["package"], u["crate"])
                 for u in graph.units}
        direct = [graph.by_key[k] for k in row["_direct"]]
        covered = {k: tuple(v) for k, v in row["_covered"].items()}

        def bind(u):
            if u["key"] in covered:
                return rel(store.facts_path(*covered[u["key"]])), True
            if u["package"].get("kind") != "registry":
                return None, False
            release = backfill.rid_of(u)
            if release not in store.plan["releases"]:
                return None, False
            # Release-bound rule: the consumer's target first, then default features.
            order = sorted(store.profiles, key=lambda p: (p[2] != u["target"], p[1] != "default"))
            for pid, _, _ in order:
                if store.unit(release, pid) is not None:
                    return rel(store.facts_path(release, pid)), False
            return None, False

        for op in analyze.OPS:
            for i, q in enumerate(row["_queries"][op]):
                if op == "declaration":
                    scope, qi = [graph.by_key[q[0]]], q
                elif op == "prefix":
                    scope, qi = direct, q
                else:
                    scope = closures.dependents_scope(q.split("|", 1)[0])
                    qi = projection.rewrite(q, ident)
                emit(queries, excluded, rid, op, i, q, qi, scope, bind, load,
                     lambda q_, scope_, of: analyze.answer(op, q_, scope_, of))
        load.cache.clear()
    return queries, excluded, {"evaluation": ev["revision"], "seed": ev["queries"]["seed"]}


def emit(queries, excluded, rid, op, i, q, qi, scope, bind, load, answer):
    """Bind every scope unit; compute the expected answer with 00's answer()."""
    if not scope:
        excluded[f"{op}: empty scope"] += 1
        return
    bound, applicable = {}, True
    for u in scope:
        path, app = bind(u)
        if path is None:
            excluded[f"{op}: a scope unit has no producer facts"] += 1
            return
        bound[u["key"]] = path
        applicable &= app
    expected = answer(qi, scope,
                      lambda k: load(bound[k]) if bound[k] else None)
    queries.append({"run": rid, "op": op, "i": i, "q": jsonable(q), "qi": jsonable(qi),
                    "class": "applicable" if applicable else "release-bound",
                    "scope": [[u["crate"], bound[u["key"]]] for u in scope],
                    "expected": jsonable(expected)})


# ------------------------------------------------------------------ TS

def capture_ts():
    _import("ts")
    from rotets import analyze, backfill, manifest
    got = {}

    def cap(good, rows, store, evaluation, graphs):
        got.update(good=good, rows=rows, store=store, ev=evaluation, graphs=graphs)
        raise Captured

    backfill.measure_latency = cap
    evaluation = manifest.load_evaluation()
    corpus = manifest.load_corpus()
    runs = analyze.load_runs(corpus)
    good = [r for r in runs if analyze.ok(r)]
    graphs = {(r["project"], r["config"]): analyze.RunGraph(r) for r in good}
    try:
        backfill.run(corpus, evaluation, {"runs": []}, good, graphs)
    except Captured:
        pass
    store = got["store"]
    by_run = {row["run"]: row for row in got["rows"]}
    load = Loader()
    queries, excluded = [], Counter()
    for r in got["good"]:
        rid = f"{r['project']}/{r['config']}"
        row = by_run[rid]
        graph = graphs[(r["project"], r["config"])]
        covered = set(row["_covered"])
        direct = [graph.by_key[k] for k in row["_direct"]]
        pid = row["profile"]

        def bind(u):
            release = row["_rid"].get(u["key"])
            if pid is None or release is None:
                return None, False
            if u["key"] in covered:
                return rel(store.facts_path(release, pid)), True
            rec = store.records.get(release)
            if rec is None or ((rec.get("profiles") or {}).get(pid) or {}).get("status") != "ok":
                return None, False
            p = store.facts_path(release, pid)
            return (rel(p), False) if p.is_file() else (None, False)

        for op in backfill.OPS:
            for i, q in enumerate(row["_queries"][op]):
                scope = analyze.scope_of(op, q, graph, direct)
                qi = backfill.HEX.sub(lambda m: row["_key_ident"].get(m.group(0), m.group(0)), q) \
                    if op == "references" else q
                emit(queries, excluded, rid, op, i, q, qi, scope, bind, load,
                     lambda q_, scope_, of: analyze.answer(op, q_, scope_, of))
        analyze._REF_INDEX.clear()
        load.cache.clear()
    ev2 = got["ev"]
    return queries, excluded, {"evaluation": ev2["revision"], "seed": evaluation["queries"]["seed"]}


# ------------------------------------------------------------------ JVM

def capture_jvm():
    _import("jvm")
    import dataclasses
    from rotejvm import analyze as v1, backfill, extract, manifest, producer
    got = {}

    def cap(inputs, ev2, *_):   # 00's analysis now passes a samples accumulator too
        got.update(inputs=inputs, ev2=ev2)
        raise Captured

    backfill.measure_latency = cap
    evaluation = manifest.load_evaluation()
    ev2 = manifest.load_evaluation(manifest.EVALUATION_V2)
    corpus = manifest.load_corpus()

    def captured_runs():
        # One configuration per analyze call: 00's analysis keeps every run's decoded
        # local and served facts until its latency pass, which is several GB for the
        # whole corpus. Queries are sampled per run (seeded by the run id), so the
        # per-run inputs are the same as in one whole-corpus call.
        for project, config in corpus.runs():
            one = manifest.Corpus(corpus.revision,
                                  (dataclasses.replace(project, configs=(config,)),))
            got.clear()
            try:
                backfill.analyze(one, evaluation, ev2, {"runs": []})
            except Captured:
                pass
            for inputs in got.get("inputs", ()):
                yield inputs
            got.clear()

    prod = producer.load_producer()
    by_sha = {x["jar_sha256"]: x for x in prod["releases"]}
    queries, excluded = [], Counter()
    parts = Loader()

    def part_path(release, fname):
        return rel(producer.PFACTS / extract.safe_id(release) / fname)

    for queries_, graph, direct, served, local, applicable, r in captured_runs():
        rid = f"{r['project']}/{r['config']}"
        jvm = r["summary"]["jvm"]
        key_to_rel = {row["key"]: f"rel:{row['package']['checksum']}"
                      for row in r["summary"]["units"]}

        def fallback(u, field):
            rec = by_sha.get(u["package"].get("checksum"))
            if rec is None or rec.get("status") != "ok":
                return None
            vs = [v for v in rec["variants"] if v.get(field)]
            v = next((v for v in vs if v["release"] in (jvm, None)), None) or \
                (vs[0] if vs else None)
            return None if v is None else (rec["release"], v)

        # Bindings per operation family: iface objects (declarations, exports)
        # or refs objects (references), exactly as 00's Served splits them.
        def binder(op):
            field = "refs" if op == "references" else "iface"
            table = served.refs_by_mode["exact"] if op == "references" else served.iface

            def bind(u):
                k = u["key"]
                src = table.get(k)
                app = k in applicable[op]
                if src is None:
                    src = fallback(u, field)
                    app = False
                if src is None:
                    if op == "references" and k in served.iface:
                        return None, False  # no references produced: refused, as in 00
                    return "UNBOUND", False
                return part_path(src[0], src[1][field]), app
            return bind

        def loader_for(scope, bound, op):
            def load(k):
                if all(bound[u["key"]] and bound[u["key"]] != "UNBOUND" for u in scope) and \
                        all(u["key"] in applicable[op] for u in scope):
                    return served.get(k, "exact")  # 00's own loader
                # release-bound: the same assembly as Served.load
                if op == "references":
                    if bound[k] is None:
                        return {"references": None}
                    refs = parts(bound[k])["references"]
                    return {"references": backfill.translate(refs, served.rel_to_key)}
                return dict(parts(bound[k]))
            return load

        for op in backfill.OPS:
            bind = binder(op)
            for i, q in enumerate(queries_[op]):
                scope = v1.scope_of(op, q, graph, direct)
                if not scope:
                    excluded[f"{op}: empty scope"] += 1
                    continue
                bound, app = {}, True
                for u in scope:
                    path, a = bind(u)
                    bound[u["key"]] = path
                    app &= a
                if any(p == "UNBOUND" for p in bound.values()):
                    excluded[f"{op}: a scope unit has no producer facts"] += 1
                    continue
                qi = q
                if op == "references":
                    head, sep, rest = q.partition("|")
                    rl = key_to_rel.get(head)
                    if rl is not None and served.rel_to_key.get(rl) == head:
                        qi = f"{rl}{sep}{rest}"
                expected = backfill.answer(op, q, scope, loader_for(scope, bound, op))
                queries.append({"run": rid, "op": op, "i": i, "q": jsonable(q),
                                "qi": jsonable(qi),
                                "class": "applicable" if app else "release-bound",
                                "scope": [[u["crate"], bound[u["key"]]] for u in scope],
                                "expected": jsonable(expected)})
        served.cache.clear()
        parts.cache.clear()
        print(f"  {rid}: {len(queries)} queries so far", flush=True)
        del queries_, graph, direct, served, local, applicable, r  # freed before the next analyze
    return queries, excluded, {"evaluation": ev2["revision"],
                               "seed": evaluation["queries"]["seed"]}


def main(eco):
    need(eco)
    t0 = time.time()
    queries, excluded, meta = {"rust": capture_rust, "ts": capture_ts, "jvm": capture_jvm}[eco]()
    objects = sorted({p for q in queries for _, p in q["scope"] if p})
    digests = {p: hashlib.sha256((paths.EXP00 / p).read_bytes()).hexdigest() for p in objects}
    out = {"format": "rote12-workload/1", "ecosystem": eco, "source": meta,
           "objects": digests, "queries": queries, "excluded": dict(excluded),
           "counts": dict(Counter(f"{q['op']}/{q['class']}" for q in queries)),
           "capture_wall_s": time.time() - t0}
    paths.WORKLOAD.mkdir(parents=True, exist_ok=True)
    data = json.dumps(out, sort_keys=True, separators=(",", ":")).encode()
    (paths.WORKLOAD / f"{eco}.json.zst").write_bytes(zstd.compress(data, 9))
    print(f"workload {eco}: {len(queries)} queries {out['counts']}; excluded {dict(excluded)}; "
          f"{len(objects)} objects; {out['capture_wall_s']:.0f} s", flush=True)
