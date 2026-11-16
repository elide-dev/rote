"""report.md from a run's summary."""

from . import common

OPS = ("declaration", "prefix", "references", "own", "bind")


def _mib(b):
    return "–" if b is None else f"{b / 2**20:.2f}"


def _kib(b):
    return "–" if b is None else f"{b / 2**10:.1f}"


def _f(x, d=1):
    return "–" if x is None else f"{x:.{d}f}"


def per_op(res, op, field, q=95):
    return common.percentile([r[field] for r in res["rows"] if r["op"] == op], q)


def render(results, store_meta):
    L = ["# Experiment 16 — demand scaling: UNSCORED (contract draft)", "",
         "Whole = 11's shard per release, fetched whole and parsed (the 11/14/15 client path). Demand = "
         "only the pages a lookup names, each verified (rote16-demand-v1). Every query starts cold "
         "(no cache, `F_NOCACHE` reads); each scenario is one process (peak RSS). Network is not "
         "simulated: bytes are what would cross it.", ""]
    L += ["## Corpus workload (per configuration)", "",
          "| Configuration | Op | Queries | p95 ms whole / demand | p50 bytes whole / demand (KiB) | "
          "pages (demand p50) | Answers equal |", "| --- | --- | ---: | --- | --- | ---: | --- |"]
    for run, res in results["corpus"].items():
        w, d = res["whole"], res["demand"]
        for op in OPS:
            n = sum(1 for r in d["rows"] if r["op"] == op)
            if not n:
                continue
            L.append(f"| {run} | {op} | {n} | {_f(per_op(w, op, 'wall_ms'))} / {_f(per_op(d, op, 'wall_ms'))} | "
                     f"{_kib(per_op(w, op, 'bytes', 50))} / {_kib(per_op(d, op, 'bytes', 50))} | "
                     f"{per_op(d, op, 'pages', 50)} | {res['equal_answers']} |")
        L.append(f"| {run} | **process** | | CPU s {_f(w['cpu_s'], 2)} / {_f(d['cpu_s'], 2)} | "
                 f"total {_mib(w['totals'].get('bytes'))} / {_mib(d['totals'].get('bytes'))} MiB | "
                 f"peak RSS {_mib(w['rss_bytes'])} / {_mib(d['rss_bytes'])} MiB | |")
    L += ["", "## Dependency size ladder (single-release queries, cold)", "",
          "| Release | Shard KiB | Sites | Declarations | decl p95 ms whole / demand | prefix p95 ms | "
          "bind 10 sites ms | bytes per decl KiB whole / demand | peak RSS MiB whole / demand | equal |",
          "| --- | ---: | ---: | ---: | --- | --- | --- | --- | --- | --- |"]
    for sha, res in results["ladder"].items():
        w, d = res["whole"], res["demand"]
        L.append(f"| {res['release']['release']} | {_kib(res['release']['shard_bytes'])} | {res['sites']} | "
                 f"{res['declarations']} | {_f(per_op(w, 'declaration', 'wall_ms'))} / "
                 f"{_f(per_op(d, 'declaration', 'wall_ms'))} | {_f(per_op(w, 'prefix', 'wall_ms'))} / "
                 f"{_f(per_op(d, 'prefix', 'wall_ms'))} | {_f(per_op(w, 'bind', 'wall_ms'))} / "
                 f"{_f(per_op(d, 'bind', 'wall_ms'))} | {_kib(per_op(w, 'declaration', 'bytes', 50))} / "
                 f"{_kib(per_op(d, 'declaration', 'bytes', 50))} | {_mib(w['rss_bytes'])} / "
                 f"{_mib(d['rss_bytes'])} | {res['equal_answers']} |")
    L += ["", "## Fraction of a release used (bind k sites, one cold query)", "",
          "| Release | k | of sites | ms whole / demand | CPU s whole / demand | MiB fetched whole / demand | "
          "pages | peak RSS MiB whole / demand | equal |", "| --- | ---: | ---: | --- | --- | --- | ---: | --- | --- |"]
    for sha, fr in results["fraction"].items():
        for k, s in sorted(fr["series"].items(), key=lambda kv: int(kv[0])):
            w, d = s["whole"], s["demand"]
            L.append(f"| {fr['release']['release']} | {k} | {fr['sites']} | {_f(w['rows'][0]['wall_ms'])} / "
                     f"{_f(d['rows'][0]['wall_ms'])} | {_f(w['rows'][0]['cpu_ms'] / 1000, 2)} / "
                     f"{_f(d['rows'][0]['cpu_ms'] / 1000, 2)} | {_mib(w['rows'][0]['bytes'])} / "
                     f"{_mib(d['rows'][0]['bytes'])} | {d['rows'][0]['pages']} | {_mib(w['rss_bytes'])} / "
                     f"{_mib(d['rss_bytes'])} | {s['equal_answers']} |")
    kc = results.get("kotlinc") or {}
    if kc:
        L += ["", "## kotlinc over a directory classpath (elide kotlinc, Kotlin consumers of 11/interface)", "",
              "| Configuration | stub classes opened / available | KiB opened / available (uncompressed) | "
              "KiB opened / available (compressed in the stub jar) | stub jars KiB | wall s jars / dirs | "
              "same diagnostics |", "| --- | --- | --- | --- | ---: | --- | --- |"]
        for run, r in kc.items():
            t = r["totals"]
            L.append(f"| {run} | {t.get('opened_class_files', 0)} / {t.get('class_files', 0)} | "
                     f"{_kib(t.get('opened_class_bytes'))} / {_kib(t.get('class_bytes'))} | "
                     f"{_kib(t.get('opened_class_compressed_bytes'))} / {_kib(t.get('class_compressed_bytes'))} | "
                     f"{_kib(t.get('jar_bytes'))} | "
                     f"{_f(r['jars']['wall_s'], 2)} / {_f(r['dirs']['wall_s'], 2)} | {r['same_diagnostics']} |")
    return "\n".join(L) + "\n"
