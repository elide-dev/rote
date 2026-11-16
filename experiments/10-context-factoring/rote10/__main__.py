"""Experiment 10 — context factoring. Usage: python -m rote10 {inputs,run} [options]."""

import argparse
import datetime
import json
import os
import platform
import resource
import subprocess
import sys
import time
import tomllib
from compression import zstd

from . import core, factor, jvm, paths, report, rust, ts, witness

ADAPTERS = {"rust": rust, "jvm": jvm, "ts": ts}
SEMVER = {"rust": True, "ts": True, "jvm": False}


def config():
    return tomllib.loads(paths.CONFIG.read_text())


def explained_count(stats, cats, unbounded=0):
    n = 0
    for category, v in stats.categories.items():
        if all(part in cats for part in category.split("+")):
            n += v
    return n - unbounded


def gates(parts, unbounded, cfg):
    g = cfg["gate"]
    cats = set(g["explained_categories"])
    ub = 0 if g.get("type_dependent_edges_explained") else unbounded.get("references", 0)
    out = {}
    groups = {"items": [p for p in ("declarations", "exports", "unresolved_exports")
                        if p in parts],
              "edges": [p for p in ("references",) if p in parts]}
    groups.update({p: [p] for p in sorted(parts)})
    for name, members in groups.items():
        if not members:
            continue
        merged = core.PartStats()
        for p in members:
            merged.add(parts[p])
        u = ub if "references" in members else 0
        out[name] = core.gate(merged, cats, g["invariant_min"], g["explained_min"],
                              explained_count(merged, cats, u))
        out[name]["type_dependent_unbounded"] = u
        n = merged.identities
        out[name]["invariant_or_presence_only_share"] = \
            (merged.invariant + merged.slot_invariant + merged.presence_only) / n if n else None
        elim = sum(v for (c, l), v in merged.causes.items()
                   if l == "by elimination" and all(x in cats for x in c.split("+")))
        rest = out[name]["varying"]
        out[name]["explained_by_elimination"] = elim
        out[name]["explained_share_without_elimination"] = \
            (out[name]["explained"] - elim) / rest if rest else None
    return out


def per_release(rows, cfg):
    """Release-weighted view: each release counts once, whatever its size."""
    import statistics
    lo = cfg["gate"]["invariant_min"]
    out = {}
    scopes = {"items": ("declarations", "exports", "unresolved_exports"),
              "edges": ("references",)}
    for scope, members in scopes.items():
        shares = []
        for r in rows:
            n = sum(r["parts"][p]["identities"] for p in members if p in r["parts"])
            inv = sum(r["parts"][p]["invariant"] + r["parts"][p]["slot_invariant"]
                      for p in members if p in r["parts"])
            if n:
                shares.append(inv / n)
        out[scope] = {"releases": len(shares),
                      "median_invariant_share": statistics.median(shares) if shares else None,
                      "releases_at_or_above_min": sum(x >= lo for x in shares)}
    varying = []
    total = 0
    for r in rows:
        v = sum(s["varying"] for s in r["parts"].values())
        total += v
        varying.append((v, r["release"]))
    varying.sort(reverse=True)
    out["top_varying"] = [{"release": rel, "varying": v, "share": v / total if total else None}
                          for v, rel in varying[:10]]
    return out


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=paths.HERE, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def cmd_inputs(args):
    for name in args.only:
        ADAPTERS[name].require()
        print(f"inputs {name}: present")


def cmd_run(args):
    cfg = config()
    workers = args.workers or cfg["run"]["workers"]
    for name in args.only:
        ADAPTERS[name].require()
    t0 = time.time()
    commit = git("rev-parse", "HEAD") or "unknown"
    dirty = bool(git("status", "--porcelain", "--", "."))
    run_id = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + commit[:8]
    out_dir = paths.RESULTS / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"experiment": "10-context-factoring", "run": run_id,
               "config": {"revision": cfg["revision"], "status": cfg["status"],
                          "gate": cfg["gate"]},
               "scored": cfg["status"] == "frozen",
               "environment": {"commit": commit, "dirty": dirty, "python": sys.version.split()[0],
                               "platform": platform.platform(), "machine": platform.machine(),
                               "cpus": os.cpu_count(), "workers": workers,
                               "command": "python -m rote10 " + " ".join(sys.argv[1:])},
               "ecosystems": {}}
    all_rows = {}
    for name in args.only:
        adapter = ADAPTERS[name]
        t1 = time.time()
        print(f"run {name}: factoring", flush=True)
        rows, skipped = factor.run_all(adapter, workers, log=lambda m: print(m, flush=True))
        parts, unbounded, sites = factor.aggregate(rows)
        sizing = witness.sizing(rows, adapter.release_id, SEMVER[name])
        inputs = core.digest(sorted((r["release"], r["inputs"]) for r in rows)).hex()
        eco = {"releases": len(rows), "contexts": sum(r["contexts"] for r in rows),
               "sides": _sum_sides(rows), "input_digest": inputs,
               "skipped_releases": skipped,
               "set_aside": list(getattr(adapter, "SET_ASIDE", [])),
               "normalized": dict(getattr(adapter, "NORMALIZED", {})),
               "parts": {p: s.to_json() for p, s in sorted(parts.items())},
               "type_dependent_unbounded": dict(unbounded),
               "reference_sites": sites,
               "gate": gates(parts, unbounded, cfg),
               "per_release": per_release(rows, cfg),
               **sizing,
               "wall_s": time.time() - t1}
        # Normalization counters are filled in worker processes; collect them.
        norm = {}
        for r in rows:
            for k, v in (r.get("normalized") or {}).items():
                norm[k] = norm.get(k, 0) + v
        eco["normalized"] = norm
        summary["ecosystems"][name] = eco
        all_rows[name] = rows
        print(f"run {name}: {len(rows)} releases, {eco['contexts']} contexts, "
              f"{eco['wall_s']:.0f} s", flush=True)
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    me = resource.getrusage(resource.RUSAGE_SELF)
    scale = 1 if sys.platform == "darwin" else 1024
    summary["resources"] = {
        "wall_s": time.time() - t0,
        "cpu_s": ru.ru_utime + ru.ru_stime + me.ru_utime + me.ru_stime,
        "worker_peak_rss_mib": ru.ru_maxrss * scale / 2**20,
        "main_peak_rss_mib": me.ru_maxrss * scale / 2**20,
        "budgets": cfg.get("budgets", {})}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    (out_dir / "releases.json.zst").write_bytes(zstd.compress(
        json.dumps(all_rows, sort_keys=True).encode(), level=9))
    (out_dir / "report.md").write_text(report.render(summary, all_rows))
    print(f"wrote {paths.rel(out_dir)}/{{summary.json,report.md,releases.json.zst}}")


def _sum_sides(rows):
    out = {}
    for r in rows:
        for k, v in r["sides"].items():
            out[k] = out.get(k, 0) + v
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("inputs", "run"))
    p.add_argument("--only", default="rust,jvm,ts",
                   help="comma-separated ecosystems (rust, jvm, ts)")
    p.add_argument("--workers", type=int, default=None)
    args = p.parse_args()
    args.only = [x for x in args.only.split(",") if x]
    unknown = set(args.only) - set(ADAPTERS)
    if unknown:
        p.error("unknown ecosystem: " + ", ".join(sorted(unknown)))
    {"inputs": cmd_inputs, "run": cmd_run}[args.command](args)


if __name__ == "__main__":
    main()
