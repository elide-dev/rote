"""`make run`: measure both codecs on the configured workloads; write results/<utc>-<commit>/.

For each workload group and codec: encode every case (bytes kept for sizes), decode it back and
compare with the abstract reference (correctness is reported before any timing), check query
answers against values computed from the logical input, then time encode, validate, decode and
direct access in the driver's own process. Ratios are Bebop / Cap'n Proto.
"""

import datetime
import json
import os
import platform
import statistics
import subprocess
import tomllib
from compression import zstd

from . import drivers, paths, reference, workloads
from .checks import BEBOP_ORDER, CAPNP_ORDER
from .reference import HostError

OPS = {  # comparable operation: (bebop sample key(s), capnp sample key(s))
    "encode": (["encode"], ["encode"]),
    "validate": (["validate"], ["validate"]),
    "decode": (["decode"], ["decode"]),
    "access": (["access"], ["access"]),
    "complete_query": (["open", "access"], ["validate", "access"]),
}


def git_commit():
    try:
        sha = subprocess.run(["git", "rev-parse", "--short=8", "HEAD"], cwd=paths.ROOT, capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "."], cwd=paths.ROOT, capture_output=True, text=True).stdout.strip()
        return sha + ("-dirty" if dirty else "")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def cpu():
    try:
        return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip()
    except FileNotFoundError:
        return platform.processor()


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def case_stats(row, keys):
    """Per-repetition sums of the named sample series, then median and p95 (ns)."""
    series = [row["samples_ns"][k] for k in keys]
    per_rep = [sum(v) for v in zip(*series)]
    return statistics.median(per_rep), pct(per_rep, 0.95)


def correctness(schema, group, cases_by_codec, enc_rows):
    """Decode each codec's bytes; compare abstract values with the input and across codecs."""
    verdict = {"cases": 0, "round_trip_failures": [], "cross_codec_failures": []}
    decoded = {}
    for codec in ("bebop", "capnp"):
        cases = cases_by_codec[codec]
        dec_in = [{"name": c["name"], "root": c["root"], "bytes": r["bytes"]} for c, r in zip(cases, enc_rows[codec]) if "bytes" in r]
        run = drivers.bebop if codec == "bebop" else drivers.capnp
        rows, _ = run("decode", dec_in, f"run-{group}-{codec}-decode", **({"heap": "4g"} if codec == "bebop" else {}))
        values = {c["name"]: c for c in cases}
        for d, r in zip(dec_in, rows):
            ok = (r.get("decode") == r.get("validate") == r.get("reference") == "ok") if codec == "bebop" else (r.get("strict") == "ok")
            try:
                want = reference.normalize(schema, {"ref": d["root"]}, values[d["name"]]["value"])
                got = reference.normalize(schema, {"ref": d["root"]}, r["value"]) if ok else None
            except HostError as e:
                want, got = ("host-error", str(e)), None
            if not ok or want != got:
                verdict["round_trip_failures"].append(f"{codec}: {d['name']}")
            decoded[(codec, d["name"])] = got
    names = {c["name"] for c in cases_by_codec["bebop"]}
    verdict["cases"] = len(names)
    for n in sorted(names):
        if decoded.get(("bebop", n)) is None or decoded.get(("bebop", n)) != decoded.get(("capnp", n)):
            verdict["cross_codec_failures"].append(n)
    return verdict


def run_group(schema, group, items, timing, out_samples):
    """items: (name, root, logical value, query). Returns the group's summary."""
    cases_by_codec, enc_rows = {}, {}
    for codec, order in (("bebop", BEBOP_ORDER), ("capnp", CAPNP_ORDER)):
        cases_by_codec[codec] = [{"name": n, "root": r, "value": workloads.materialize(v, order), **({"query": q} if q else {})}
                                 for n, r, v, q in items]
        run = drivers.bebop if codec == "bebop" else drivers.capnp
        enc_rows[codec], _ = run("encode", [{k: c[k] for k in ("name", "root", "value")} for c in cases_by_codec[codec]],
                                 f"run-{group}-{codec}-encode", **({"heap": "4g"} if codec == "bebop" else {}))
    verdict = correctness(schema, group, cases_by_codec, enc_rows)
    summary = {"cases": len(items), "correctness": verdict, "codecs": {}}
    expected = {n: workloads.expected_answer(r, v, q) for n, r, v, q in items}
    for codec in ("bebop", "capnp"):
        sizes = {"raw": 0, "zstd3": 0, "zstd19": 0}
        for r in enc_rows[codec]:
            if "bytes" in r:
                b = bytes.fromhex(r["bytes"])
                sizes["raw"] += len(b)
                sizes["zstd3"] += len(zstd.compress(b, 3))
                sizes["zstd19"] += len(zstd.compress(b, 19))
        # Timing: small and large cases in separate driver processes with their own counts.
        large = [c for c in cases_by_codec[codec] if len(json.dumps(c["value"])) > timing["large_case_bytes"]]
        small = [c for c in cases_by_codec[codec] if c not in large]
        rows, usage = [], []
        for part, reps, warm in ((small, timing["repetitions"], timing["warmup"]), (large, timing["large_repetitions"], timing["large_warmup"])):
            if not part:
                continue
            if codec == "bebop":
                r, u = drivers.bebop("bench", part, f"run-{group}-bench", str(reps), str(warm), heap="4g")
            else:
                # The Rust driver performs one untimed warm-up repetition; native code needs no JIT warm-up.
                r, u = drivers.capnp("bench", part, f"run-{group}-bench", str(reps))
            rows += r
            usage.append(u)
        for r in rows:
            out_samples.write(json.dumps({"group": group, "codec": codec, **r}) + "\n")
        ops = {}
        for op, (bk, ck) in OPS.items():
            keys = bk if codec == "bebop" else ck
            meds = [case_stats(r, keys) for r in rows if "samples_ns" in r]
            ops[op] = {"sum_median_ms": sum(m for m, _ in meds) / 1e6, "sum_p95_ms": sum(p for _, p in meds) / 1e6}
        if codec == "capnp":
            meds = [case_stats(r, ["decode"]) for r in rows if "samples_ns" in r]
            ops["single_pass_check_lower_bound"] = {"sum_median_ms": sum(m for m, _ in meds) / 1e6,
                                                    "note": "canonical form + semantic walk, not ENC-13 (accepts nonzero padding)"}
        alloc = {}
        for r in rows:
            for k, v in r.get("alloc_bytes", {}).items():
                alloc[k] = alloc.get(k, 0) + v
        answers_bad = [r["name"] for r in rows if expected.get(r["name"]) is not None and r.get("answer") != expected[r["name"]]]
        summary["codecs"][codec] = {
            "sizes_bytes": sizes,
            "packed_bytes": sum(r.get("packed_bytes", 0) for r in rows) if codec == "capnp" else None,
            "ops": ops,
            "alloc_bytes_first_timed_rep": alloc,
            "errors": [r for r in rows if "error" in r],
            "query_answer_mismatches": answers_bad,
            "process": {"maxrss_bytes": max(u["maxrss_bytes"] for u in usage) if usage else None,
                        "cpu_s": sum(u["user_s"] + u["sys_s"] for u in usage)},
        }
    b, c = summary["codecs"]["bebop"], summary["codecs"]["capnp"]
    ratio = lambda x, y: (x / y) if y else None
    summary["ratios_bebop_over_capnp"] = {
        "raw_size": ratio(b["sizes_bytes"]["raw"], c["sizes_bytes"]["raw"]),
        "zstd3_size": ratio(b["sizes_bytes"]["zstd3"], c["sizes_bytes"]["zstd3"]),
        "zstd19_size": ratio(b["sizes_bytes"]["zstd19"], c["sizes_bytes"]["zstd19"]),
        **{f"{op}_time": ratio(b["ops"][op]["sum_median_ms"], c["ops"][op]["sum_median_ms"]) for op in OPS},
    }
    return summary


def evaluate(cfg, groups):
    """Apply the proposed budgets. With a draft contract the verdict is advisory (UNSCORED)."""
    bud = cfg["budgets"]
    checks = []
    for g, s in groups.items():
        r = s["ratios_bebop_over_capnp"]
        corr = s["correctness"]
        checks.append((g, "semantic disagreements", len(corr["round_trip_failures"]) + len(corr["cross_codec_failures"]), bud["required_semantic_disagreements"], "=="))
        for key, b in (("raw_size", "max_raw_size_ratio"), ("zstd3_size", "max_zstd3_size_ratio"), ("encode_time", "max_encode_time_ratio"),
                       ("validate_time", "max_validate_time_ratio"), ("complete_query_time", "max_complete_query_time_ratio")):
            if r.get(key) is not None and not (key == "complete_query_time" and s["codecs"]["bebop"]["ops"]["access"]["sum_median_ms"] == 0):
                checks.append((g, key, r[key], bud[b], "<="))
    rows = []
    for g, name, value, limit, op in checks:
        ok = value == limit if op == "==" else value <= limit
        rows.append({"group": g, "metric": name, "value": value, "limit": limit, "pass": ok})
    return rows


def main(argv):
    cfg = tomllib.loads(paths.CONFIG.read_text())
    pins = tomllib.loads(paths.UPSTREAMS.read_text())
    quick = "--quick" in argv  # development only: tiny counts, marked in the report
    if quick:
        cfg["timing"].update(warmup=3, repetitions=3, large_warmup=1, large_repetitions=2)
        pins["facts"]["max"] = 5
    schema = reference.Schema(json.loads(paths.SCHEMA.read_text()))
    if not paths.CAPNP_BIN.exists() or not paths.CLASSES.exists():
        raise SystemExit("run `make build` first")
    started = datetime.datetime.now(datetime.UTC)
    run_id = f"{started:%Y%m%dT%H%M%SZ}-{git_commit()}" + ("-quick" if quick else "")
    out = paths.RESULTS / run_id
    out.mkdir(parents=True)
    load_start = os.getloadavg()
    groups_in = {}
    synth = workloads.synthetic(cfg["workloads"]["seed"])
    for g in cfg["workloads"]["synthetic"]:
        groups_in[g] = synth[g]
    facts_note = None
    facts_root = (paths.ROOT / pins["facts"]["path"]).resolve()
    if cfg["workloads"]["facts"]:
        if facts_root.exists():
            files, total = workloads.facts_files(str(facts_root), pins["facts"]["stride"], pins["facts"]["max"])
            items, unmapped = [], 0
            for f in files:
                rel, value, query, notes = workloads.fact_unit(f, str(facts_root))
                unmapped += notes["unmapped_kinds"]
                items.append((rel, "Unit", value, query or {"kind": "line-sum"}))
            groups_in["facts-00"] = items
            facts_note = {"files_sampled": len(files), "files_available": total, "unmapped_declaration_kinds": unmapped,
                          "path": pins["facts"]["path"]}
        else:
            facts_note = {"unmeasured": f"experiment 00 facts not found at {pins['facts']['path']}; run experiment 00 first"}
    groups = {}
    with open(out / "samples.jsonl", "w") as samples:
        for g, items in groups_in.items():
            print(f"run: {g} ({len(items)} cases)", flush=True)
            groups[g] = run_group(schema, g, items, cfg["timing"], samples)
    budgets = evaluate(cfg, groups)
    scored = cfg["status"] == "frozen"
    summary = {
        "run_id": run_id,
        "contract": {"revision": cfg["revision"], "status": cfg["status"], "scored": scored and not quick},
        "quick": quick,
        "started": started.isoformat(), "finished": datetime.datetime.now(datetime.UTC).isoformat(),
        "environment": {"cpu": cpu(), "platform": platform.platform(), "loadavg_start": load_start, "loadavg_end": os.getloadavg(),
                        "java_flags": drivers.JAVA_FLAGS, "note": "another experiment may share the machine; load averages recorded, not controlled"},
        "inputs": json.loads(paths.INPUTS.read_text()),
        "bebop_identity": drivers.bebop_identity(),
        "timing": cfg["timing"],
        "facts": facts_note,
        "groups": groups,
        "budgets": budgets,
        "unmeasured": {
            "svm_native_image": "not built: truffledata's Native Image targets need its Bazel/rules_graalvm toolchain; the JVM is the only Bebop runtime measured",
            "bebop_native_validator": "truffledata //bebop/native (Rust, BBP1 programs) not built here; Bebop validation is the pure-Java validator",
            "capnp_single_pass_validator": "no schema-aware single-pass validator; Cap'n Proto validation is decode + re-encode + compare (ENC-13)",
            "peak_memory_per_operation": "only per-process max RSS (includes JVM heap sizing) and per-operation allocated bytes",
            "same_runtime_comparison": "Bebop runs on the JVM, Cap'n Proto natively (Rust); no same-runtime pair yet",
        },
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (out / "report.md").write_text(render(summary))
    print((out / "report.md").read_text())
    failures = sum(len(s["correctness"]["round_trip_failures"]) + len(s["correctness"]["cross_codec_failures"])
                   + len(s["codecs"]["bebop"]["query_answer_mismatches"]) + len(s["codecs"]["capnp"]["query_answer_mismatches"])
                   for s in groups.values())
    print(f"results: {out.relative_to(paths.ROOT)}")
    return 1 if failures else 0


def fmt(x, unit=""):
    if x is None:
        return "—"
    if isinstance(x, float):
        return f"{x:.3g}{unit}"
    return f"{x}{unit}"


def render(s):
    lines = [f"# Experiment 01 run {s['run_id']}", ""]
    if s.get("quick"):
        lines += ["**QUICK development run** (`--quick`: 3 repetitions, 5 facts units). Not a measurement.", ""]
    if not s["contract"]["scored"]:
        lines += [f"**UNSCORED** — contract `{s['contract']['revision']}` is `{s['contract']['status']}`. "
                  "Budgets are applied for information only; no decision follows from this run.", ""]
    lines += [f"- CPU: {s['environment']['cpu']}; {s['environment']['platform']}",
              f"- Load average start/end: {s['environment']['loadavg_start']} / {s['environment']['loadavg_end']}",
              f"- truffledata {s['inputs']['truffledata']['commit'][:12]}; {s['inputs']['toolchains']['capnp']}; "
              f"{s['inputs']['toolchains']['rustc']}; {s['inputs']['toolchains']['java'][0] if s['inputs']['toolchains']['java'] else ''}",
              f"- Bebop profile identity: `{s['bebop_identity']['profile']}`",
              f"- Timing: warm-up {s['timing']['warmup']}, repetitions {s['timing']['repetitions']} "
              f"(large cases {s['timing']['large_warmup']}/{s['timing']['large_repetitions']})", ""]
    if s["facts"] and "unmeasured" in s["facts"]:
        lines += [f"- Facts workload: **unmeasured** — {s['facts']['unmeasured']}", ""]
    elif s["facts"]:
        lines += [f"- Facts workload: {s['facts']['files_sampled']} of {s['facts']['files_available']} experiment-00 units; "
                  f"{s['facts']['unmapped_declaration_kinds']} declarations with unmapped kinds dropped", ""]
    lines += ["## Correctness", "", "| Group | Cases | Round-trip failures | Cross-codec disagreements | Query mismatches (B/C) |", "|---|---|---|---|---|"]
    for g, x in s["groups"].items():
        c = x["correctness"]
        lines.append(f"| {g} | {x['cases']} | {len(c['round_trip_failures'])} | {len(c['cross_codec_failures'])} | "
                     f"{len(x['codecs']['bebop']['query_answer_mismatches'])}/{len(x['codecs']['capnp']['query_answer_mismatches'])} |")
    lines += ["", "## Size (bytes, summed over cases)", "",
              "| Group | Bebop raw | Cap'n Proto raw | ratio | Bebop zstd-3 | Cap'n Proto zstd-3 | ratio | zstd-19 ratio | Cap'n Proto packed |",
              "|---|---|---|---|---|---|---|---|---|"]
    for g, x in s["groups"].items():
        b, c, r = x["codecs"]["bebop"]["sizes_bytes"], x["codecs"]["capnp"]["sizes_bytes"], x["ratios_bebop_over_capnp"]
        lines.append(f"| {g} | {b['raw']} | {c['raw']} | {fmt(r['raw_size'])} | {b['zstd3']} | {c['zstd3']} | {fmt(r['zstd3_size'])} | "
                     f"{fmt(r['zstd19_size'])} | {x['codecs']['capnp']['packed_bytes']} |")
    lines += ["", "## Time (ms, sum over cases of per-case medians; Bebop JVM vs Cap'n Proto native)", "",
              "| Group | Op | Bebop | Cap'n Proto | ratio | Bebop p95 sum | Cap'n Proto p95 sum |", "|---|---|---|---|---|---|---|"]
    for g, x in s["groups"].items():
        for op in OPS:
            b, c = x["codecs"]["bebop"]["ops"][op], x["codecs"]["capnp"]["ops"][op]
            if op == "access" and b["sum_median_ms"] == 0 and c["sum_median_ms"] == 0:
                continue
            lines.append(f"| {g} | {op} | {fmt(b['sum_median_ms'])} | {fmt(c['sum_median_ms'])} | {fmt(x['ratios_bebop_over_capnp'][op + '_time'])} | "
                         f"{fmt(b['sum_p95_ms'])} | {fmt(c['sum_p95_ms'])} |")
        lb = x["codecs"]["capnp"]["ops"]["single_pass_check_lower_bound"]["sum_median_ms"]
        lines.append(f"| {g} | capnp single-pass check (not ENC-13) | — | {fmt(lb)} | — | — | — |")
    lines += ["", "## Allocation (bytes, first timed repetition, summed) and process peak RSS", "",
              "| Group | Bebop encode | Bebop validate | Bebop decode | Cap'n Proto encode | Cap'n Proto validate | Cap'n Proto decode | RSS B / C (MiB) |",
              "|---|---|---|---|---|---|---|---|"]
    for g, x in s["groups"].items():
        b, c = x["codecs"]["bebop"]["alloc_bytes_first_timed_rep"], x["codecs"]["capnp"]["alloc_bytes_first_timed_rep"]
        rb, rc = x["codecs"]["bebop"]["process"]["maxrss_bytes"], x["codecs"]["capnp"]["process"]["maxrss_bytes"]
        lines.append(f"| {g} | {b.get('encode')} | {b.get('validate')} | {b.get('decode')} | {c.get('encode')} | {c.get('validate')} | {c.get('decode')} | "
                     f"{fmt(rb / 2**20 if rb else None)} / {fmt(rc / 2**20 if rc else None)} |")
    lines += ["", "## Proposed budgets (advisory while the contract is a draft)", "", "| Group | Metric | Value | Limit | Pass |", "|---|---|---|---|---|"]
    for b in s["budgets"]:
        lines.append(f"| {b['group']} | {b['metric']} | {fmt(b['value'])} | {b['limit']} | {'yes' if b['pass'] else 'no'} |")
    lines += ["", "## Unmeasured", ""] + [f"- **{k}**: {v}" for k, v in s["unmeasured"].items()]
    lines += ["", "Decision: none (UNSCORED)." if not s["contract"]["scored"] else "Decision: see DECISION.md for the evidence record.", ""]
    return "\n".join(lines)
