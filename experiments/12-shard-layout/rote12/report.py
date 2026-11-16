"""Aggregation, gates and the Markdown report."""

from collections import defaultdict

OPS = ("declaration", "prefix", "references")
PHASES = ("read", "hash", "decompress", "parse", "lookup")


def pct(values, q):
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, max(0, round(q * (len(v) - 1))))]


def stats(rows, profiles):
    tot = [r["total_ns"] / 1e6 for r in rows]
    out = {"n": len(rows), "p50_ms": pct(tot, .5), "p95_ms": pct(tot, .95), "p99_ms": pct(tot, .99),
           "max_ms": max(tot) if tot else None,
           "correct": sum(1 for r in rows if r.get("correct")),
           "checked": sum(1 for r in rows if "correct" in r)}
    s = sum(r["total_ns"] for r in rows) or 1
    out["phase_share"] = {p: sum(r[f"{p}_ns"] for r in rows) / s for p in PHASES}
    out["phase_share"]["other"] = 1 - sum(out["phase_share"].values())
    for k in ("bytes", "pages", "manifests", "round_trips", "raw_bytes", "proof_bytes"):
        v = [r[k] for r in rows]
        out[k] = {"mean": sum(v) / len(v) if v else None, "p50": pct(v, .5), "p95": pct(v, .95),
                  "max": max(v) if v else None}
    out["scope"] = {"mean": sum(r["scope"] for r in rows) / len(rows) if rows else None,
                    "max": max((r["scope"] for r in rows), default=None)}
    out["network_p95_ms"] = {}
    for prof in profiles:
        t = [r["total_ns"] / 1e6 + r["round_trips"] * prof["rtt_ms"]
             + r["bytes"] * 8 / (prof["mbit_s"] * 1e6) * 1e3 for r in rows]
        out["network_p95_ms"][prof["name"]] = pct(t, .95)
    return out


def aggregate(samples, cfg):
    groups = defaultdict(list)
    for s in samples:
        for cls in ("all", s["cls"]):
            groups[(s["ecosystem"], s["hash"], s["layout"], s["mode"], s["op"], cls)].append(s)
    profiles = cfg["network_model"]["profiles"]
    rows = []
    for k, v in sorted(groups.items()):
        rows.append(dict(zip(("ecosystem", "hash", "layout", "mode", "op", "class"), k),
                         **stats(v, profiles)))
    return {"latency": rows}


def find(summary, **kw):
    for r in summary["latency"]:
        if all(r.get(k) == v for k, v in kw.items()):
            return r
    return None


def gates(summary, cfg):
    g = cfg["gates"]
    out = []
    primary = cfg["hashes"]["primary"]
    for eco in summary["ecosystems"]:
        for op in OPS:
            for mode, limit, name in (("cold", g["max_cold_p95_ms_no_manifest"], "cold p95, no manifest"),
                                      ("cold-manifest", g["max_cold_p95_ms_cached_manifest"],
                                       "cold p95, cached manifest")):
                r = find(summary, ecosystem=eco, hash=primary, layout="paged-dict", mode=mode, op=op,
                         **{"class": "all"})
                v = r["p95_ms"] if r else None
                out.append({"ecosystem": eco, "op": op, "check": name, "value": v, "limit": limit,
                            "pass": v is not None and v <= limit})
    chk = summary.get("check") or {}
    for eco, c in chk.items():
        mm = sum(c["answers"]["mismatches"].values())
        out.append({"ecosystem": eco, "op": "all", "check": "answer mismatches (check, every query)",
                    "value": mm, "limit": g["max_answer_mismatches"], "pass": mm <= g["max_answer_mismatches"]})
        out.append({"ecosystem": eco, "op": "all", "check": "accepted tampering", "value": c["tamper"]["accepted"],
                    "limit": g["max_accepted_tampering"],
                    "pass": c["tamper"]["accepted"] <= g["max_accepted_tampering"]})
        nd = len(c["determinism"]["differing_roots"]) + (0 if c["determinism"]["dictionary_retrained_identical"] else 1)
        out.append({"ecosystem": eco, "op": "all", "check": "nondeterministic roots / dictionary", "value": nd,
                    "limit": g["max_nondeterministic_roots"], "pass": nd <= g["max_nondeterministic_roots"]})
    b = cfg["budgets"]
    for eco, e in summary["ecosystems"].items():
        bd = e["build"]
        v = bd["variants"]["dict"]
        ratio = (v["total_bytes"] + v["merkle_bytes"] + bd["dictionary"]["bytes"]) / bd["whole_bytes"]
        out.append({"ecosystem": eco, "op": "store", "check": "store size / whole (budget)", "value": ratio,
                    "limit": b["max_store_size_ratio"], "pass": ratio <= b["max_store_size_ratio"]})
        r = find(summary, ecosystem=eco, hash=primary, layout="paged-dict", mode="cold", op="declaration",
                 **{"class": "all"})
        if r:
            pages = r["pages"]["max"] + r["manifests"]["max"]
            out.append({"ecosystem": eco, "op": "declaration", "check": "pages per lookup, max (budget)",
                        "value": pages, "limit": b["max_declaration_pages_per_unit"],
                        "pass": pages <= b["max_declaration_pages_per_unit"]})
    timed_wrong = sum(r["checked"] - r["correct"] for r in summary["latency"] if r["class"] == "all")
    out.append({"ecosystem": "all", "op": "all", "check": "timed answers differing from 00", "value": timed_wrong,
                "limit": 0, "pass": timed_wrong == 0})
    return out


# ------------------------------------------------------------------ rendering

def f(x, d=1):
    if x is None:
        return "–"
    if isinstance(x, float):
        return f"{x:.{d}f}"
    return str(x)


def kib(x):
    return "–" if x is None else f"{x / 1024:.1f}"


def render(s, cfg):
    env = s["environment"]
    L = []
    w = L.append
    w("# 12 — Shard layout and cold path: run report\n")
    w(f"**UNSCORED**: `{cfg['revision']}` is `{cfg['status']}`. Commit `{(env['commit'] or '')[:12]}`"
      f"{' (dirty tree)' if env['dirty'] else ''}; {env['cpu']}, {env['ncpu']} CPUs, {env['os']}; "
      f"{env['rustc']}; load average {env['loadavg_start'][0]:.1f} at start, "
      f"{env['loadavg_end'][0]:.1f} at end (shared host).\n")
    w("Latencies are single-threaded, niced, measured inside the Rust engine. Cold = empty client cache: "
      "every needed page (or whole object) is read from the store file (`F_NOCACHE`; the OS may still "
      "serve resident pages), hashed and checked, decompressed and decoded. `cold-manifest` = the scope's "
      "manifests are already verified and decoded in the client. Network is not in these figures; it is "
      "modeled separately below from measured bytes and round trips.\n")
    w("## Gates and budgets\n")
    w("| Ecosystem | Operation | Check | Value | Limit | Pass |\n| --- | --- | --- | ---: | ---: | --- |")
    for g in s["gates"]:
        w(f"| {g['ecosystem']} | {g['op']} | {g['check']} | {f(g['value'], 2)} | {f(g['limit'], 2)} | "
          f"{'yes' if g['pass'] else '**no**'} |")
    w("")
    w("Gates use the paged layout with the trained dictionary and SHA-256 (hardware), all captured "
      "query classes together. Budgets (store size, pages per lookup) were added before the first run.\n")

    w("## Workload\n")
    w("| Ecosystem | Captured queries | Timed | By operation/class | Excluded (no producer facts / empty scope) |")
    w("| --- | ---: | ---: | --- | --- |")
    for eco, e in s["ecosystems"].items():
        w(f"| {eco} | {e['captured']} | {e['timed']} | "
          + ", ".join(f"{k} {v}" for k, v in sorted(e["counts"].items())) + " | "
          + (", ".join(f"{k} {v}" for k, v in sorted(e["excluded"].items())) or "none") + " |")
    w("")
    w("`applicable`: every scope unit served by 00's applicability rule (00's binding). "
      "`release-bound`: some unit bound to its own release's producer facts under a fixed profile "
      "(see README); its expected answer is still 00's `answer()` over 00's objects.\n")

    w("## Cold and warm latency (ms), SHA-256 hardware\n")
    for eco in s["ecosystems"]:
        w(f"### {eco}\n")
        w("| Operation | Layout | cold p50 | cold p95 | cold-manifest p50 | cold-manifest p95 | warm p50 | warm p95 | "
          "cold KiB/query p50 / p95 | pages p50 / max | manifests mean | scope mean |")
        w("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for op in OPS:
            for layout in ("paged-dict", "paged-plain", "whole"):
                c = find(s, ecosystem=eco, hash="sha256-hw", layout=layout, mode="cold", op=op, **{"class": "all"})
                cm = find(s, ecosystem=eco, hash="sha256-hw", layout=layout, mode="cold-manifest", op=op,
                          **{"class": "all"})
                wm = find(s, ecosystem=eco, hash="sha256-hw", layout=layout, mode="warm", op=op, **{"class": "all"})
                if not c:
                    continue
                w(f"| {op} | {layout} | {f(c['p50_ms'], 2)} | {f(c['p95_ms'], 2)} | "
                  f"{f(cm['p50_ms'], 2) if cm else '–'} | {f(cm['p95_ms'], 2) if cm else '–'} | "
                  f"{f(wm['p50_ms'], 3)} | {f(wm['p95_ms'], 3)} | {kib(c['bytes']['p50'])} / {kib(c['bytes']['p95'])} | "
                  f"{c['pages']['p50']} / {c['pages']['max']} | {f(c['manifests']['mean'], 1)} | "
                  f"{f(c['scope']['mean'], 1)} |")
        w("")
        w("Cold phase shares (paged-dict / whole), share of total time:\n")
        w("| Operation | Layout | read | hash | decompress | parse | lookup+decode | other |")
        w("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for op in OPS:
            for layout in ("paged-dict", "whole"):
                c = find(s, ecosystem=eco, hash="sha256-hw", layout=layout, mode="cold", op=op, **{"class": "all"})
                if c:
                    ps = c["phase_share"]
                    w(f"| {op} | {layout} | " + " | ".join(f"{100 * ps[p]:.0f}%" for p in
                                                         ("read", "hash", "decompress", "parse", "lookup", "other"))
                      + " |")
        w("")
        w("By class (paged-dict, cold p95 / cold-manifest p95, ms):\n")
        w("| Operation | applicable | release-bound |")
        w("| --- | --- | --- |")
        for op in OPS:
            cells = []
            for cls in ("applicable", "release-bound"):
                c = find(s, ecosystem=eco, hash="sha256-hw", layout="paged-dict", mode="cold", op=op, **{"class": cls})
                cm = find(s, ecosystem=eco, hash="sha256-hw", layout="paged-dict", mode="cold-manifest", op=op,
                          **{"class": cls})
                cells.append(f"n={c['n']}: {f(c['p95_ms'], 2)} / {f(cm['p95_ms'], 2)}" if c else "–")
            w(f"| {op} | {cells[0]} | {cells[1]} |")
        w("")

    w("## Hash backend effect (cold p95 ms, no manifest)\n")
    w("| Ecosystem | Operation | paged-dict SHA-256 hw | paged-dict SHA-256 soft | paged-dict BLAKE3 | whole SHA-256 hw | whole SHA-256 soft |")
    w("| --- | --- | ---: | ---: | ---: | ---: | ---: |")
    for eco in s["ecosystems"]:
        for op in OPS:
            cells = []
            for layout, h in (("paged-dict", "sha256-hw"), ("paged-dict", "sha256-soft"), ("paged-dict", "blake3"),
                              ("whole", "sha256-hw"), ("whole", "sha256-soft")):
                c = find(s, ecosystem=eco, hash=h, layout=layout, mode="cold", op=op, **{"class": "all"})
                share = f" ({100 * c['phase_share']['hash']:.0f}% hash)" if c else ""
                cells.append((f(c["p95_ms"], 2) + share) if c else "–")
            w(f"| {eco} | {op} | " + " | ".join(cells) + " |")
    w("")
    hw = s["hashes"]["sha256-hw"]
    sw = s["hashes"]["sha256-soft"]
    w(f"Hash throughput (MiB/s, 64 KiB / 8 MiB buffers): SHA-256 hw {hw['sha256_65536_mib_s']:.0f} / "
      f"{hw['sha256_8388608_mib_s']:.0f}; SHA-256 soft {sw['sha256_65536_mib_s']:.0f} / "
      f"{sw['sha256_8388608_mib_s']:.0f}; BLAKE3 {hw['blake3_65536_mib_s']:.0f} / {hw['blake3_8388608_mib_s']:.0f}. "
      f"CPU reports SHA2 instructions: {hw.get('cpu_sha2')}.\n")

    w("## Network model (p95 ms, cold, paged-dict SHA-256 hw vs whole)\n")
    profs = [p["name"] for p in cfg["network_model"]["profiles"]]
    w("Modeled = measured local time + round trips x RTT + bytes / bandwidth. Profiles: "
      + "; ".join(f"{p['name']} {p['rtt_ms']} ms RTT, {p['mbit_s']:.0f} Mbit/s" for p in cfg["network_model"]["profiles"])
      + ". Not measured; scope units are assumed fetched in parallel per level.\n")
    w("| Ecosystem | Operation | " + " | ".join(f"paged {p} | paged+manifest {p} | whole {p}" for p in profs) + " |")
    w("| --- | --- | " + " | ".join("---: | ---: | ---:" for _ in profs) + " |")
    for eco in s["ecosystems"]:
        for op in OPS:
            cells = []
            for p in profs:
                for layout, mode in (("paged-dict", "cold"), ("paged-dict", "cold-manifest"), ("whole", "cold")):
                    c = find(s, ecosystem=eco, hash="sha256-hw", layout=layout, mode=mode, op=op, **{"class": "all"})
                    cells.append(f(c["network_p95_ms"][p], 1) if c else "–")
            w(f"| {eco} | {op} | " + " | ".join(cells) + " |")
    w("")

    w("## Store size and build cost\n")
    w("| Ecosystem | Shards | Raw MiB | Whole MiB | Paged plain MiB | Paged dict MiB | of which directory / manifests | "
      "Merkle nodes MiB | Dictionary KiB | Dict size / whole | Leaf pages | Oversize entries | Build wall s (CPU s plain + dict) |")
    w("| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for eco, e in s["ecosystems"].items():
        b = e["build"]
        p, d = b["variants"]["plain"], b["variants"]["dict"]
        mib = 2 ** 20
        ratio = (d["total_bytes"] + d["merkle_bytes"] + b["dictionary"]["bytes"]) / b["whole_bytes"]
        w(f"| {eco} | {b['shards']} | {b['raw_bytes'] / mib:.0f} | {b['whole_bytes'] / mib:.1f} | "
          f"{p['total_bytes'] / mib:.1f} | {d['total_bytes'] / mib:.1f} | {d['dir_z'] / mib:.2f} / {d['manifest_z'] / mib:.2f} | "
          f"{d['merkle_bytes'] / mib:.2f} | {b['dictionary']['bytes'] / 1024:.0f} | {ratio:.2f} | {d['leaf_pages']} | "
          f"{d['oversize_entries']} | {b['build_wall_s']:.0f} ({p['cpu_s']:.0f} + {d['cpu_s']:.0f}) |")
    w("")
    w("Dictionary effect on leaf bytes, held-out vs training packages (paged-dict leaf / paged-plain leaf):\n")
    for eco, e in s["ecosystems"].items():
        b = e["build"]
        parts = []
        for side in ("held_out", "training"):
            dz = b["variants"]["dict"]["by_dictionary_split"][side]["leaf_z"]
            pz = b["variants"]["plain"]["by_dictionary_split"][side]["leaf_z"]
            parts.append(f"{side.replace('_', '-')} {dz / pz:.3f} ({b['variants']['dict']['by_dictionary_split'][side]['shards']} shards)")
        dm = b["dictionary"]
        w(f"- {eco}: " + ", ".join(parts) + f"; dictionary `{dm['id'][:16]}` trained on {dm['samples']} pages of "
          f"{dm['training_packages']} packages in {dm['train_cpu_s']:.1f} CPU s.")
    w("")
    chk = s.get("check")
    if chk:
        w("## Correctness (`make check`)\n")
        for eco, c in chk.items():
            a, t, d = c["answers"], c["tamper"], c["determinism"]
            w(f"- {eco}: {a['queries']} queries, mismatches {a['mismatches']}; tampering: "
              f"{sum(x['rejected'] for x in t['attacks'].values())} of {sum(x['attempts'] for x in t['attacks'].values())} "
              f"attempts rejected over {t['shards']} shards ({len(t['attacks'])} attack kinds), "
              f"{t['control_verified']} untampered shards verified; determinism: {d['objects']} objects rebuilt, "
              f"{len(d['differing_roots'])} differing roots, dictionary retrained identical: {d['dictionary_retrained_identical']}.")
        w("")
    w("## Unmeasured\n")
    for u in UNMEASURED:
        w(f"- {u}")
    w("")
    return "\n".join(L)


UNMEASURED = [
    "Real network transfer: bytes and round trips are measured; transfer time is a model only.",
    "Cold storage reads: reads use F_NOCACHE, but macOS may serve pages still resident in the unified "
    "buffer cache (the store was just built or read); `read` is reported as its own phase.",
    "Experiment 11's re-cut facts (symbolic edges, conditions, witnesses): 11 does not exist; 00's "
    "per-release producer facts are the store contents.",
    "The plan's merged closure prefix index (13): prefix queries here fan out to one name index per direct "
    "dependency.",
    "Inbound/closure-wide reference postings and target filters (14): references use only per-release "
    "outbound postings over 00's dependents scope.",
    "BLAKE3 for whole-release objects (see run.py), x86/SVE hash backends, and an x86 host.",
    "Signed release roots and their distribution: the client is given each release root as trusted input.",
]
