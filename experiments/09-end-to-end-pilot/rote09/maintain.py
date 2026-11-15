"""Maintenance through experiment 04 (LAUNCH-3 steps 3-5): conservative invalidation.

The pilot's inventory becomes 04 `Unit`s (04's own conversion, read-only
import); views are the pilot's consumer closures. 04's `campaign` sequence
(admission batches in random order with late targets, resolver upgrade
unit-v1 -> decl-v2, dependency refreshes between real configurations,
withdrawals, stale completion and late admission, purge and late replay,
duplicate delivery) and its `backfill` sequence (references capability
backfill with one batch missed by the incremental consumer, then
reconciliation) run under 04's `drive`, with the `unit` strategy (the launch
profile's conservative invalidation) compared layer by layer to the clean
rebuild after every transition. The first withdrawn package is handed to the
lifecycle scenario, which withdraws the same package through 05 and the
serving path.
"""

import gc
import json
import resource
import time
import tomllib
from statistics import median

from . import ext, inventory, paths


def modules():
    ext.install()
    from rote04 import harness, sequences, workload
    from rote04.model import Unit
    return harness, sequences, workload, Unit


def units_and_views(inv):
    _, _, workload, Unit = modules()
    units = {}
    for k, u in inv["units"].items():
        facts = inventory.load_facts(u)
        row = {"key": k, "self_key": u["self_key"], "crate": u["crate"],
               "package": u["package"], "facts_digest": u["facts_digest"],
               "cpu_s": u["cpu_s"], "refs_cpu_s": u["refs_cpu_s"]}
        rec = workload.convert(row, facts)
        refs = None if rec["refs"] is None else {t: tuple(v) for t, v in rec["refs"].items()}
        decls = {dk: (v[0], tuple(v[1])) for dk, v in rec["decls"].items()}
        units[k] = Unit(k, rec["self_key"], rec["package"], rec["crate"], decls,
                        rec["exports"], refs, cpu=rec["cpu"], facts_digest=rec["facts_digest"])
    views = {c["run"]: [k for k in c["deps"] if k in units] for c in inv["consumers"]}
    return units, views


def pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, round(q * (len(s) - 1))))]


def run(inv, policies=("clean", "unit")):
    harness, sequences, workload, Unit = modules()
    cfg04 = tomllib.loads((paths.EXP["04"] / "config" / "evaluation-v1.toml").read_text())
    t0 = time.time()
    units, views = units_and_views(inv)
    queries, all_views, lives = sequences.make_queries(units, views, cfg04["queries"],
                                                       cfg04["queries"]["seed"])
    seed = cfg04["sequences"]["seed"]
    camp = sequences.campaign(units, views, all_views, lives, cfg04["sequences"], seed)
    back, interrupted = sequences.backfill(units, views, all_views, lives, cfg04["sequences"], seed)
    withdrawn = [op[1] for cs in camp for op in cs.ops if op[0] == "withdraw"]
    out = {"queries": len(queries), "views": len(all_views), "units": len(units),
           "policies": list(policies), "scenarios": {}, "withdrawn_packages": withdrawn}
    for name, trans, interrupt in (("campaign", camp, set()), ("backfill", back, interrupted)):
        recs = []

        def on_step(rec, inv_, strategies):
            recs.append({"id": rec["id"], "label": rec["label"], "status": rec["status"],
                         "refused": rec["refused"], "current": rec["current"],
                         "mismatch": {p: sum(m.values()) for p, m in rec["mismatch"].items()},
                         "audit": rec["audit"], "cpu_s": rec["cpu_s"],
                         "interrupted": rec["id"] in interrupt,
                         "producer_cpu_s": rec["producer_cpu_s"]})
        harness.drive(trans, queries, policies=policies, interrupt=interrupt, on_step=on_step)
        gc.collect()
        unit_cpu = [r["cpu_s"].get("unit", 0.0) for r in recs if "unit" in r["cpu_s"]]
        clean_cpu = [r["cpu_s"].get("clean", 0.0) for r in recs]
        shares = [r["cpu_s"]["unit"] / r["cpu_s"]["clean"] for r in recs
                  if "unit" in r["cpu_s"] and r["cpu_s"].get("clean")]
        out["scenarios"][name] = {
            "transitions": recs,
            "unit_mismatches": sum(r["mismatch"].get("unit", 0) for r in recs),
            "stale_entries": sum((r["audit"].get("unit") or {}).get("stale", 0)
                                 for r in recs),
            "false_complete": sum((r["audit"].get("unit") or {}).get("false_complete", 0)
                                  for r in recs),
            "not_current_steps": sum(1 for r in recs if not r["current"].get("unit", True)),
            "refused_ops": sum(len(r["refused"]) for r in recs),
            "unit_cpu_p95_s": pct(unit_cpu, 0.95), "unit_cpu_max_s": max(unit_cpu, default=None),
            "clean_cpu_median_s": median(clean_cpu) if clean_cpu else None,
            "unit_share_median": median(shares) if shares else None,
        }
        s = out["scenarios"][name]
        print(f"maintenance {name}: {len(recs)} transitions, unit mismatches "
              f"{s['unit_mismatches']}, stale {s['stale_entries']}, false-complete "
              f"{s['false_complete']}, unit CPU p95 {s['unit_cpu_p95_s']:.3f} s "
              f"(median share of clean {s['unit_share_median']:.3f})", flush=True)
    out["elapsed_s"] = time.time() - t0
    out["peak_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    paths.STAGES.mkdir(parents=True, exist_ok=True)
    (paths.STAGES / "maintenance.json").write_text(json.dumps(out, sort_keys=True, default=str))
    return out
