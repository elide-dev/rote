"""`make run`: fixtures, purge scope, split-view trials, candidate simulations,
extrapolation, budgets; writes results/<utc>-<commit>/{summary.json,report.md}."""

import datetime
import hashlib
import json
import os
import platform
import random
import resource
import subprocess
import sys
import time

from . import canon, config, fixtures, paths, purge, report, workload
from .authority import LogService
from .client import Client, MemStore
from .envelope import Refused
from .sim import Sim
from .world import World, seeded_keys


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, cwd=paths.HERE,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def environment(cfg, wl):
    import cryptography
    from cryptography.hazmat.backends.openssl.backend import backend
    cpu = sh(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor()
    return {"commit": sh(["git", "rev-parse", "HEAD"]),
            "dirty": bool(sh(["git", "status", "--porcelain", "--", "."])),
            "evaluation": cfg["revision"], "status": cfg["status"],
            "config_sha256": cfg["_sha256"], "python": platform.python_version(),
            "cryptography": cryptography.__version__,
            "openssl": backend.openssl_version_text(),
            "os": platform.platform(), "machine": platform.machine(), "cpu": cpu,
            "cpu_count": os.cpu_count(), "nice": os.nice(0),
            "workload": wl["definition"],
            "workload_inputs_sha256": hashlib.sha256(
                canon.enc(wl["inputs"])).hexdigest(),
            "workload_input_files": len(wl["inputs"]),
            "seed": cfg["simulation"]["seed"],
            "command": "make run (uv run --locked python -m rote05 run)",
            "encoding": cfg["encoding"]}


# ----- split view ---------------------------------------------------------------
def split_view_trials(cfg):
    out = []
    for thr, n in cfg["split_view"]["policies"]:
        for k in cfg["split_view"]["colluding"]:
            if k > n:
                continue
            w = World(seeded_keys(7), n_witnesses=n, witness_threshold=thr,
                      colluding=tuple(f"witness-{i}" for i in range(k)))
            w.publish("pkg:cargo/x@1.0.0", {"host": canon.hexdigest(b"x")})
            honest = w.checkpoint()
            fork = LogService(w.log.log_id, w.log_key, w.log.validity)
            for leaf in w.log.tree.leaves[:-1]:
                fork.tree.append(leaf)
            fork.tree.append(b"f" * 32)
            fork.tree.append(b"g" * 32)
            fenv = fork.checkpoint(0)
            fcos = []
            for wi in w.witnesses:
                try:
                    fcos.append(wi.cosign(fenv, fork.tree.consistency, 0))
                except Refused:
                    pass
            row = {"threshold": thr, "witnesses": n, "colluding": k, "fork_cosigs": len(fcos)}
            for label, retained in (("new_client", False), ("retained_client", True)):
                c = Client(w.policy, w.shipped_anchor, lambda: (0, 0), MemStore())
                if retained:
                    c.offer_checkpoint(*honest[:2])
                try:
                    c.offer_checkpoint(fenv, fcos, fork.tree.consistency(
                        honest[2], fork.tree.size) if retained else None)
                    row[label] = "fork-accepted"
                except Refused as e:
                    row[label] = "refused:" + e.reason
            # The guarantee holds only if fewer than `thr` witnesses collude and
            # every honest witness has seen the honest view (honest overlap).
            row["assumption_holds"] = k < thr
            row["unsafe"] = row["new_client"] == "fork-accepted" and row["assumption_holds"]
            out.append(row)
    return out


# ----- purge scope on real data -----------------------------------------------------
def purge_analysis(wl, seed):
    by_digest = {}
    for r, info in wl["roots"].items():
        by_digest.setdefault(info["facts_digest"], []).append(r)
    shared = [rs[0] for rs in by_digest.values() if len(rs) > 1]
    rng = random.Random(seed)
    targets = sorted(set(shared + rng.sample(sorted(wl["roots"]), 20)))
    res = {"targets": len(targets), "shared_digests": sum(1 for v in by_digest.values()
                                                          if len(v) > 1),
           "roots_sharing_a_digest": sum(len(v) for v in by_digest.values() if len(v) > 1)}
    for mode in ("namespace", "publication"):
        rows = []
        for root in targets:
            store = purge.ContentStore(mode)
            for r, info in wl["roots"].items():
                store.add("public", info["purl"], info["facts_digest"], info["facts_zst_bytes"])
            for purl, roots in wl["purls"].items():
                store.add_pack("public", [wl["roots"][r]["facts_digest"] for r in roots])
            for cons in wl["consumers"]:
                for r in cons["roots"]:
                    store.add_answer(f"{cons['name']}|{r}", "public", [r],
                                     [wl["roots"][r]["facts_digest"]])
            info = wl["roots"][root]
            o = store.purge({"public"}, "public", info["purl"], root, [info["facts_digest"]])
            collateral_roots = [x for x in by_digest[info["facts_digest"]]
                                if wl["roots"][x]["purl"] != info["purl"]]
            blocked = False
            for x in collateral_roots:
                try:
                    store.add("public", wl["roots"][x]["purl"], info["facts_digest"], 1)
                except purge.PurgeRefused:
                    blocked = True
            rows.append({"collateral_publications": len(o["collateral_publications"]),
                         "collateral_roots_same_bytes": len(collateral_roots),
                         "readd_blocked_for_collateral": blocked,
                         "bytes_deleted": o["bytes_deleted"],
                         "objects_kept_other_scope": o["objects_kept_other_scope"],
                         "packs_rebuilt": o["packs_rebuilt"],
                         "answers_invalidated": o["answers_invalidated"]})
        res[mode] = {"purges": len(rows),
                     "with_collateral": sum(1 for r in rows if r["collateral_publications"]),
                     "collateral_publications_max": max(r["collateral_publications"]
                                                        for r in rows),
                     "packs_rebuilt": sum(r["packs_rebuilt"] for r in rows),
                     "answers_invalidated_max": max(r["answers_invalidated"] for r in rows),
                     "answers_invalidated_mean": sum(r["answers_invalidated"]
                                                     for r in rows) / len(rows),
                     "bytes_deleted_total": sum(r["bytes_deleted"] for r in rows)}
    store = purge.ContentStore()
    store.add("public", "p", "d", 1)
    try:
        store.purge({"realm:acme"}, "public", "p", "r", ["d"])
        res["foreign_issuer_refused"] = False
    except purge.PurgeRefused:
        res["foreign_issuer_refused"] = True
    return res


# ----- extrapolation --------------------------------------------------------------
def extrapolate(cfg, wl, sims):
    roots, purls = len(wl["roots"]), len(wl["purls"])
    ratio = roots / purls
    out = []
    for s in sims:
        op = s["operator"]
        per_record_day = op["renewal_signatures_per_day"] / (roots + purls)
        for cat in cfg["extrapolation"]["catalogs"]:
            p = cat["purls"]
            r = p * cat.get("roots_per_purl", ratio)
            sigs = per_record_day * (r + p)
            out.append({"candidate": s["candidate"], "catalog": cat["name"], "purls": p,
                        "roots": round(r), "renewal_signatures_per_day": sigs,
                        "sign_core_hours_per_day": sigs * op["sign_cpu_us_per_record"] / 3.6e9,
                        "log_leaves_per_day": sigs,
                        "log_hash_mib_per_day": sigs * 32 / (1 << 20),
                        "record_gib_per_day": op["record_bytes_per_day"] / (roots + purls)
                        * (r + p) / (1 << 30),
                        "witness_cosigs_per_day": s["witness"]["cosigs_per_day"]})
    return {"assumptions": [
        f"roots per purl = pilot ratio {ratio:.3f} unless the catalog states one",
        "renewal signatures, log leaves and record bytes scale linearly with roots + purls "
        "(one status per root and one discovery per purl per renewal round)",
        "per-signature CPU is this host's measured Ed25519 signing inside the renewal loop "
        "(record construction + JSON + signature), single-threaded Python",
        "witness load and client traffic do not depend on catalog size: one checkpoint per "
        "interval; a client refreshes only its own closure",
        "no aggregate freshness format (FRESH-7 would need its own profile)"],
        "rows": out}


def main():
    t_start = time.time()
    cfg = config.load()
    wl = workload.load_workload()
    keys = workload.load_keys()
    env = environment(cfg, wl)
    print(f"evaluation {cfg['revision']} ({cfg['status']}); {len(wl['roots'])} roots, "
          f"{len(wl['purls'])} purls, {len(wl['consumers'])} consumers", flush=True)

    fx = fixtures.run_all()
    mism = [(f["fixture"], r) for f in fx for r in f["rows"]
            if not r["client"] == r["oracle"] == r["expected"]]
    print(f"fixtures: {len(fx)} scenarios, {sum(len(f['rows']) for f in fx)} steps, "
          f"{len(mism)} mismatches", flush=True)

    sv = split_view_trials(cfg)
    pg = purge_analysis(wl, cfg["simulation"]["seed"])

    sims = []
    for cand in cfg["candidates"]:
        t0 = time.time()
        r = Sim(cand, cfg["simulation"], wl, keys, cfg["simulation"]["seed"]).run()
        r["wall_s"] = time.time() - t0
        sims.append(r)
        a = r["availability_live_roots"]
        print(f"  {cand['id']:>18}: fresh {a['fresh']:.4f} stale {a['stale']:.4f} "
              f"violations {r['violations']} ({r['wall_s']:.0f} s)", flush=True)

    summary = {"revision": cfg["revision"], "status": cfg["status"], "environment": env,
               "workload": {"roots": len(wl["roots"]), "purls": len(wl["purls"]),
                            "consumers": len(wl["consumers"]),
                            "closure_roots": sorted(len(c["roots"]) for c in wl["consumers"]),
                            "max_roots_per_purl": max(len(v) for v in wl["purls"].values())},
               "fixtures": {"scenarios": len(fx), "steps": sum(len(f["rows"]) for f in fx),
                            "mismatches": [{"fixture": f, **r} for f, r in mism],
                            "results": [{"fixture": f["fixture"], "doc": f["doc"],
                                         "ok": f["ok"], "steps": len(f["rows"])}
                                        for f in fx],
                            "rows": {f["fixture"]: f["rows"] for f in fx}},
               "split_view": sv, "purge": pg, "simulations": sims,
               "extrapolation": extrapolate(cfg, wl, sims)}
    summary["verdict"] = report.verdict(cfg, summary)
    summary["max_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
        1 if sys.platform == "darwin" else 1024)
    summary["wall_s"] = time.time() - t_start

    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nocommit')[:8]}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True,
                                                 default=str))
    (out / "report.md").write_text(report.render(cfg, summary))
    print(f"wrote {out.relative_to(paths.HERE)}/{{summary.json,report.md}}")
    if mism:
        print(f"CORRECTNESS RESULT: {len(mism)} fixture decision mismatches (see report)")
