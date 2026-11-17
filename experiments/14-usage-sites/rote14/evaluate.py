"""`make run`: answer every workload query on the client side and compare with ground truth.

Per configuration (all offline, one process, niced):

1. Link state and closure-manifest additions, under the audit: 11's binder
   over the client's inputs and the published interface tables (references
   skipped), then every closure release's outbound manifest and filters
   verified against its root.
2. Every query cold (empty page cache) and then warm (pages decoded in the
   client cache), under the audit. Local work is measured
   (`time.perf_counter`), the network modeled (13's profiles, cached
   manifest).
3. Outside the timed and audited region: comparison with the ground truth,
   a re-check of answered occurrences outside 00's scope against the unit's
   local facts, diagnosis of missed occurrences that no fetched edge
   explains, and the consumer's own references (JVM, 11/interface).
"""

import json
import random
import time
from collections import Counter, defaultdict

from . import common, filters, l11, outbound, own, query, truth as truthmod


def _site(h):
    return (h[0], f"{h[1]}:{h[2]}:{h[3]}:{h[4]}")


class Diag:
    """Explains a missed occurrence from the full 11 shard (diagnostic, not client work)."""

    def __init__(self, eco, mods):
        self.eco, self.mods, self.cache = eco, mods, {}

    def shard(self, rid):
        if rid not in self.cache:
            name = self.mods["ts"].safe(rid) if self.eco == "ts" else rid
            p = common.L11_BUILD / self.eco / "shards" / f"{name}.json.zst"
            self.cache[rid] = self.mods["common"].zload(p) if p.is_file() else None
        return self.cache[rid]

    def explain(self, client, ukey, site, t):
        rid = client.units.get(ukey)
        sh = self.shard(rid) if rid else None
        if sh is None:
            return "release not produced"
        stored = sh["references"].get(site)
        if not stored:
            return "site not in the producer's facts"
        verdicts = set()
        for st, conds in stored:
            for x in set(st):
                for val, cause, _ in client.link.bind_site(ukey, site, x,
                                                           [[conds, st.count(x)]]):
                    verdicts.add(cause if val is None else
                                 ("binds to the target" if val == t else "binds to another target"))
        if not verdicts:
            return "site not in the producer's facts under the unit's condition"
        if verdicts == {"binds to the target"}:
            return "edge under another key binds to the target (index gap)"
        if "binds to another target" in verdicts and len(verdicts) == 1:
            return "producer edge binds to another target"
        return "edge stored under another key; unbound: " + \
            sorted(v for v in verdicts if v not in ("binds to another target",
                                                    "binds to the target"))[0]


def local_has(graph, ukey, t, site, cache):
    u = graph.by_key.get(ukey)
    if u is None:
        return False
    hits, _ = truthmod.answer(graph, [u], t, cache)
    return any(_site(h) == (ukey, site) for h in hits)


def synthetic_fp(store, rng, n):
    """False-positive rate of each filter kind on random non-member hashes."""
    out = {}
    for kind in ("ext", "all", "bloom"):
        fp = tot = keys = size = 0
        for rid in sorted(store.index):
            _, fl = store.published(rid)
            f = filters.load(fl[kind])
            for _ in range(n):
                fp += rng.getrandbits(64) in f
            tot += n
            size += len(fl[kind])
        out[kind] = {"fp": fp, "trials": tot, "rate": fp / tot, "bytes": size}
    return out


def run_eco(eco, cfg, mods, log=print, only_runs=None):
    T = common.zload(common.TRUTH / f"{eco}.json.zst")
    store = outbound.Store(eco)
    # Published data the client may read: 14's outbound store, 11's producer tables and, for
    # the demand link, 16's demand-addressed store (its code included).
    exp16 = common.EXPERIMENTS / "16-demand-scaling"
    audit = common.Audit([common.STORE, common.L11_BUILD, exp16 / "build" / "store", exp16 / "rote16"])
    diag = Diag(eco, mods)
    own_runs = set(own.jvm_runs()) if eco == "jvm" else set()
    rows, configs = [], []
    for cf in l11.clients(eco):
        client_in = common.zload(cf)
        run = client_in["config"]
        if run not in T["runs"] or (only_runs and run not in only_runs):
            continue
        tr = T["runs"][run]
        opens0, viol0 = audit.opens, Counter(audit.violations)
        with audit:
            c = query.Client(eco, client_in, store, mods)
            results = []
            for q in tr["queries"]:
                ans, unb, info, st = c.query(q["t"], q["d"])
                w0 = time.perf_counter()
                ans_w, _, _, _ = c.query(q["t"], q["d"], warm=True)
                warm_s = time.perf_counter() - w0
                results.append((q, ans, unb, info, st, warm_s, ans_w == ans))
        violations = Counter(audit.violations)
        violations.subtract(viol0)
        violations = {k: v for k, v in violations.items() if v}
        graph = truthmod.Graph(eco, run)
        lcache = {}
        own_idx = own.jvm_own(run) if run in own_runs else None
        stub_units = set()
        if eco == "ts":
            stubs = mods["ts"].stubs(run)
            stub_units = {k for k, u in graph.by_key.items() if u.get("facts") in stubs}
        for q, ans, unb, info, st, warm_s, warm_same in results:
            tc = Counter(_site(h) for h in q["truth"])
            eq = ans & tc
            extra = ans - tc
            wrong = scope_extra = redirected = 0
            truth_rel_sites = {(c.units.get(u), site) for (u, site) in tc}
            for (u, site), n in extra.items():
                if u in stub_units and (c.units.get(u), site) in truth_rel_sites:
                    # A duplicate install of a release that TypeScript redirects to
                    # another install (its local facts are an empty stub; 10 and 11 set
                    # such units aside): the same site is answered under both installs.
                    redirected += n
                elif u not in set(q["scope"]) and local_has(graph, u, q["q"], site, lcache):
                    scope_extra += n
                else:
                    wrong += n
            missed = tc - ans
            causes = Counter()
            for (u, site), n in missed.items():
                cause = unb.get((u, site)) or unb.get((u, None))
                if cause is None:
                    cause = "[diagnosed] " + diag.explain(c, u, site, q["t"])
                causes[cause] += n
            truth_rel = {c.units.get(h[0], h[0]) for h in q["truth"]}
            row = {"run": run, "kind": q["kind"], "t": q["t"], "release": q["release"],
                   "truth": sum(tc.values()), "equal": sum(eq.values()), "wrong": wrong,
                   "scope_extra": scope_extra, "redirected": redirected,
                   "missed": sum(missed.values()),
                   "causes": dict(causes), "refused": len(q["refused"]),
                   "scope_units": len(q["scope"]),
                   "scope_missing": len(set(q["scope"]) - set(c.candidates(q["d"]))),
                   "using_truth": len(truth_rel), "warm_same": warm_same,
                   **{k: v for k, v in info.items()},
                   "pages": st["pages"], "bytes": st["bytes"],
                   "cold_s": st["total_s"], "read_s": st["read_s"], "open_s": st["open_s"],
                   "warm_s": warm_s}
            if own_idx is not None and q.get("d_unit"):
                row["own"] = own.answer(own_idx, q["d_unit"], q["t"])
            rows.append(row)
        m13 = common.EXP13 / "build" / "manifests" / eco / f"{cf.name[:-len('.json.zst')]}.r13c"
        configs.append({"run": run, "link_cpu_s": c.link_cpu_s, "manifest_cpu_s": c.manifest_cpu_s,
                        "outbound_manifest_bytes": c.manifest_bytes,
                        "filter_bytes": c.filter_bytes, "releases": len(c.releases),
                        "releases_without_outbound": len(c.missing), "units": len(c.units),
                        "closure_manifest_13_bytes": m13.stat().st_size if m13.is_file() else None,
                        "queries": len(tr["queries"]), "client_opens": audit.opens - opens0,
                        "audit_violations": violations,
                        "witness_lookups": getattr(c.link, "witness_lookups", 0),
                        "pairwise_tables_fetched": dict(getattr(c.link, "table_fetches", {})),
                        "own_index": own_idx is not None})
        log(f"  run {eco} {run}: {len(tr['queries'])} queries, link {c.link_cpu_s:.2f} CPU-s, "
            f"violations {sum(violations.values())}")
    rng = random.Random(f"{cfg['workload']['seed']}:{eco}:fp")
    fp = synthetic_fp(store, rng, cfg["filters"]["synthetic_trials_per_release"])
    store.close()
    build = json.loads((common.STORE / eco / "build.json").read_text())
    build.pop("rows", None)
    return {"rows": rows, "configs": configs, "synthetic_fp": fp, "build": build,
            "excluded12": T["excluded12"]}
