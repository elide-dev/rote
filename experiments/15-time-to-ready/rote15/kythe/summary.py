"""Markdown summary of a Kythe results directory (ready-*, answers-*, crossver-*).

    uv run python -m rote15.kythe.summary <results dir>

Time to ready = local steps (sequential sum of measured walls) + answering the
query set, plus the modeled transfer of what the consumer must obtain
(15's network model, broadband: 20 ms RTT, 100 Mbit/s). Round trips: cold uses
15's JDT LS count for the configuration (POM depth + 1); precomputed adds one
for the entry streams. Download of jars that both modes need is charged in both, and so is
00's recorded Elide resolution wall (the closure must be resolved either way), as for JDT LS.
"""

import json
import sys
from pathlib import Path

from .. import common
from .. import baselines

BROADBAND = {"rtt_ms": 20.0, "mbit_s": 100.0}


def row(d, run_, mode):
    rp = d / f"ready-{run_.replace('/', '__')}-{mode}.json"
    ap = d / f"answers-{run_.replace('/', '__')}-{mode}.json"
    if not rp.is_file():
        return None
    r = json.loads(rp.read_text())
    a = json.loads(ap.read_text()) if ap.is_file() else None
    agg = {}
    for s in r["steps"]:
        part = {"own": "own", "closure": "serving"}.get(s["part"], "dependency")
        x = agg.setdefault(part, {"wall_s": 0.0, "cpu_s": 0.0, "rss": 0})
        x["wall_s"] += s.get("wall_s", 0)
        x["cpu_s"] += s.get("cpu_s", 0)
        x["rss"] = max(x["rss"], s.get("rss_bytes", 0))
    q_s = sum(v["latency_s"] for v in a["answers"].values()) if a else 0.0
    inv = baselines.jvm_inventory(run_)
    ob = r["obtained_bytes"]["dependency"]
    if mode == "cold":
        nbytes = inv["jar_bytes"] + inv["sources_bytes"] + inv["pom_bytes"]
        rtts = inv["rtts"]
    else:
        nbytes = inv["jar_bytes"] + inv["pom_bytes"] + ob.get("entries_zst", 0)
        rtts = inv["rtts"] + 1
    local = sum(x["wall_s"] for x in agg.values())
    net = common.transfer_s(nbytes, rtts, BROADBAND)
    tables = next((s for s in r["steps"] if s["step"] == "write_tables"), {})
    return {"run": run_, "mode": mode, "agg": agg, "query_s": q_s, "local_s": local, "net_s": net,
            "ttr_s": local + q_s + net + (inv["resolution_wall_s"] or 0), "bytes": nbytes, "entries_zst": ob.get("entries_zst"),
            "entries_raw": ob.get("entries_raw"), "table_bytes": tables.get("table_bytes"),
            "resolution_wall_s": inv["resolution_wall_s"], "resolution_cpu_s": inv["resolution_cpu_s"],
            "counts": a["counts"] if a else None, "units": r["units"]}


def producer_cost(run_):
    from . import pipeline as P
    tot = {"cpu_s": 0.0, "wall_s": 0.0, "zst": 0, "raw": 0, "n": 0}
    for cid, _, src in P.consumer_closure(run_):
        f = P.KY / "pre" / cid.replace(":", "__") / "record.json"
        if f.is_file():
            rec = json.loads(f.read_text())
            tot["n"] += 1
            tot["cpu_s"] += sum(s.get("cpu_s", 0) for s in rec["steps"])
            tot["wall_s"] += sum(s.get("wall_s", 0) for s in rec["steps"])
            tot["zst"] += rec.get("entries_zst_bytes", 0)
            tot["raw"] += rec.get("entries_bytes", 0)
    return tot


def main(d):
    d = Path(d)
    runs = sorted({p.name[len("ready-"):].rsplit("-", 1)[0].replace("__", "/") for p in d.glob("ready-*.json")})
    M = 2 ** 20
    print("| Configuration | Mode | own wall / CPU s / RSS MiB | dependency wall / CPU s / RSS MiB | merge+write_tables wall / CPU s / RSS MiB | "
          "queries s | modeled transfer s | resolution s (00, Elide) | TTR s (broadband) | obtained MiB | tables MiB | decl / refs / own correct | prefix |")
    print("| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |")
    for run_ in runs:
        for mode in ("cold", "precomputed"):
            x = row(d, run_, mode)
            if not x:
                continue
            g = x["agg"]
            f = lambda k: (f"{g[k]['wall_s']:.1f} / {g[k]['cpu_s']:.1f} / {g[k]['rss'] / M:.0f}" if k in g else "–")
            c = x["counts"] or {}
            cc = lambda op: f"{c.get(op, {}).get('correct', 0)}/{c.get(op, {}).get('n', 0)}"
            print(f"| {run_} | {mode} | {f('own')} | {f('dependency')} | {f('serving')} | {x['query_s']:.1f} | "
                  f"{x['net_s']:.2f} | {x['resolution_wall_s'] or 0:.2f} | {x['ttr_s']:.1f} | {x['bytes'] / M:.1f} | {(x['table_bytes'] or 0) / M:.0f} | "
                  f"{cc('declaration')} / {cc('references')} / {cc('own')} | no equivalent ({c.get('prefix', {}).get('n', 0)}) |")
    print()
    for run_ in runs:
        p = producer_cost(run_)
        print(f"- {run_}: producer side (precomputed, once per release, not charged to the consumer): "
              f"{p['n']} releases, {p['cpu_s']:.1f} CPU s, {p['wall_s']:.1f} s wall, entries {p['raw'] / M:.1f} MiB raw / "
              f"{p['zst'] / M:.1f} MiB zstd-19")


if __name__ == "__main__":
    main(sys.argv[1])
