"""Served prefix and references queries through experiment 06's scalar engine.

The pilot writes a trace in 06's `rote06-trace/1` format whose objects are the
pilot store's own Bebop leaves (build/store/leaves.bin, linked, not copied) and
whose queries are the served queries with expected answer digests computed by
00's `answer()` over the consumer's own local facts (06's digest function).
06's binary then authenticates, strictly validates and scans every leaf in
scope with the `scalar` variant only (06's reference path; no SIMD, no
materialization: the launch profile excludes them) and checks every answer.
"""

import json
import os
import subprocess

from . import ext, paths, store


def digest_of(hits):
    ext.install()
    from rote06.leaf import answer_digest
    return answer_digest(hits)


def run(name, queries, st, timing):
    """queries: [{"id", "run", "op", "q", "scope": [unit keys], "expected": [...]}].

    Returns (engine output dict, {query id: {"cold": [sample], "warm": [sample]}}).
    """
    keys = list(st["units"])
    index = {k: i for i, k in enumerate(keys)}
    units = []
    for k in keys:
        u = st["units"][k]
        units.append({"key": k, "crate": u["crate"],
                      "refs": {store.LEAFING: u["ref"]},
                      "exports": {store.LEAFING: u["export"]}})
    qs = []
    for n, q in enumerate(queries):
        qs.append({"suite": "real", "run": q["run"], "op": q["op"], "index": n, "q": q["q"],
                   "scope": [index[k] for k in q["scope"]],
                   "expected_count": len(q["expected"]),
                   "expected_digest": digest_of(q["expected"])})
    d = paths.TRACE / name
    d.mkdir(parents=True, exist_ok=True)
    link = d / "objects.bin"
    if link.is_symlink() or link.exists():
        link.unlink()
    os.symlink(os.path.relpath(paths.STORE / "leaves.bin", d), link)
    manifest = {"format": "rote06-trace/1", "leafings": [store.LEAFING],
                "objects_sha256": st["objects_sha256"], "objects": st["objects"],
                "units": units, "queries": qs, "source": {"pilot": name}}
    (d / "manifest.json").write_text(json.dumps(manifest))
    cfg = {"leafings": [store.LEAFING], "variants": ["scalar"],
           "timed_queries_per_op_per_run": 1 << 40, "warmup": timing["warmup"],
           "warm_repetitions": timing["warm_repetitions"],
           "cold_repetitions": timing["cold_repetitions"], "rotate_variants": False,
           "synthetic_repetitions": 1}
    (d / "run-config.json").write_text(json.dumps(cfg))
    out = d / "bench.json"
    if out.exists():
        out.unlink()
    if not qs:
        return {"failures": 0, "correctness": [], "skipped": "no served queries"}, {}
    cmd = ["nice", "-n", "10", str(paths.EXP06_ENGINE), "bench", str(d),
           str(d / "run-config.json"), str(out)]
    with open(d / "engine.log", "w") as log:
        proc = subprocess.run(cmd, stderr=log, stdout=log)
    if not out.is_file():
        raise SystemExit(f"06 engine exited {proc.returncode} and wrote nothing "
                         f"(see {(d / 'engine.log').relative_to(paths.HERE)})")
    bench = json.loads(out.read_text())
    samples = {}
    for s in bench.pop("samples"):
        qid = queries[s["index"]]["id"]
        samples.setdefault(qid, {"cold": [], "warm": []})[s["mode"]].append(s["m"])
    bench["returncode"] = proc.returncode
    return bench, samples
