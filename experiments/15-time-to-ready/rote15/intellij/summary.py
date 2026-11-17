"""Summarise IntelliJ sessions (results/intellij/*.json) beside JDT LS on the same configurations.

    uv run python -m rote15.intellij.summary [JDT_RESULTS_DIR]

TTR model mirrors report.baseline_side: session TTR + 00's resolution wall + (cold) modeled
download of the closure (jars, sources jars, POMs; graph depth + 1 round trips), plus, cold
and shared on, the measured shared-index bytes (1 more round trip). With several sessions per (run, variant, mode),
the latest one is shown, and `--since UTC` (e.g. 20261117T2216) drops older ones.
Single runs on a shared machine, UNSCORED.
"""

import glob
import json
import sys
from pathlib import Path

import subprocess

from rote15 import common

PROFILE = {"broadband": {"rtt_ms": 20.0, "mbit_s": 100.0}, "far": {"rtt_ms": 80.0, "mbit_s": 50.0}}


def net(nbytes, rtts, p):
    return rtts * p["rtt_ms"] / 1000 + nbytes * 8 / (p["mbit_s"] * 1e6)


def jdt(run, rdir):
    f = Path(rdir) / "raw" / "jvm" / (run.replace("/", "__") + ".json.zst")
    if not f.is_file():
        return None
    d = json.loads(subprocess.run(["zstd", "-dc", str(f)], capture_output=True, check=True).stdout)
    b = [r for r in (d.get("baseline") or []) if r["mode"] == "cold" and r["rep"] == 0]
    return b[0] if b else None


def main(rdir=None, since=""):
    rdir = rdir or str(common.RESULTS / "20261117T022210Z-9dd1884f")
    latest = {}
    for f in sorted(glob.glob(str(common.RESULTS / "intellij" / "*.json"))):
        if Path(f).name < since:
            continue
        r = json.loads(Path(f).read_text())
        latest[(r["run"], r.get("variant", "shared-on" if r["shared"] else "shared-off"), r["mode"])] = r
    print("| configuration | side | mode | answered (d/p/r/o) | TTR session s | TTR cold broadband / far s | "
          "TTR on Q_both s (IJ / JDT) | CPU s | peak RSS MiB | indexing ms | shared-index bytes |")
    print("| --- | --- | --- | --- | ---: | --- | --- | ---: | ---: | ---: | ---: |")
    for (run, variant, mode), r in sorted(latest.items()):
        inv = r["inventory"]
        ans = {k for k, v in r["answers"].items() if v["t"] is not None}
        j = jdt(run, rdir)
        jans = {k for k, v in j["answers"].items() if v["t"] is not None} if j else set()
        qb = ans & jans
        ij_qb = max((r["answers"][k]["t"] for k in qb), default=None)
        jd_qb = max((j["answers"][k]["t"] for k in qb), default=None) if j else None
        sib = sum(x["bytes"] for x in r.get("shared_index_files", [])) if mode == "cold" else 0
        extra = inv.get("resolution_wall_s") or 0
        cold = {n: (r["ttr_s"] or 0) + extra + (net(inv["bytes"] + sib, inv["rtts"] + (1 if sib else 0), p)
                                                 if mode == "cold" else 0) for n, p in PROFILE.items()}
        ops = " / ".join(f"{a}/{t}" for a, t in (r["by_op"].get(o, [0, 0]) for o in
                                                  ("declaration", "prefix", "references", "own")))
        print(f"| {run} | IntelliJ {variant} | {mode} | {r['answered']}/{r['queries']} ({ops}) | "
              f"{r['ttr_s']:.2f} | {cold['broadband']:.2f} / {cold['far']:.2f} | "
              f"{ij_qb and round(ij_qb, 2)} / {jd_qb and round(jd_qb, 2)} (n={len(qb)}) | {r['cpu_s']:.1f} | "
              f"{(r['peak_rss_bytes'] or 0) / 2**20:.0f} | {r.get('indexing_ms')} | {sib} |")
    seen = set()
    for (run, _, _), _r in sorted(latest.items()):
        if run in seen:
            continue
        seen.add(run)
        j = jdt(run, rdir)
        if j:
            ts = [v["t"] for v in j["answers"].values() if v["t"] is not None]
            print(f"| {run} | JDT LS 1.63.0 ({Path(rdir).name}) | cold rep 0 | {len(ts)}/{len(j['answers'])} | "
                  f"{max(ts):.2f} | | | {j['cpu_s']:.1f} | | | |")


if __name__ == "__main__":
    a = sys.argv[1:]
    since = ""
    if "--since" in a:
        i = a.index("--since")
        since = a[i + 1]
        a = a[:i] + a[i + 2:]
    main(*a, since=since)
