"""Codec verification with 01's leading candidate: strict Bebop as implemented by truffledata.

Served leaves are written by 06's independent Python encoder. Here every leaf
(or a seeded sample, in `check`) is rebuilt from the unit's logical rows as a
typed value and encoded by 01's truffledata driver (`Rote01Driver encode`, JVM,
profile rules011('rote-bebop-rules-0.11')) against 06's leaves-v1 schema. The
two encodings must be byte-identical; equal bytes are the leading codec's
canonical encoding of the same value. A seeded sample is also decoded by
truffledata (`decode`), whose `validate` and `decodeReference` must accept it.

The driver is run in place from 01's build/ (classes and pinned jars), with
cases and outputs under this experiment's build/. RefLeaf typed values use 01's
own `materialize` (dictionary in Bebop encoded-byte order); ExportLeaf (06-local,
no 01 evidence) is assembled the same way here.
"""

import hashlib
import json
import os
import random
import subprocess
import tempfile
import time

from . import ext, inventory, paths, store


def modules():
    ext.install()
    from rote01 import drivers, workloads
    from rote01.reference import bebop_string_key
    from rote06 import leaf
    return drivers, workloads, bebop_string_key, leaf


def typed_ref_leaf(rows, workloads, order):
    value = {"leaf": {"file": [r[0] for r in rows], "line": [r[1] for r in rows],
                      "col": [r[2] for r in rows], "len": [r[3] for r in rows],
                      "target": [r[4] for r in rows]}}
    return workloads.materialize(value, order)


def typed_export_leaf(rows, order, leaf):
    names = [leaf.export_name(p) for p, _ in rows]
    used = sorted(set(names) | {p for p, _ in rows} | {k for _, k in rows}, key=order)
    idx = {s: i for i, s in enumerate(used)}
    I = lambda n: {"int": str(n)}  # noqa: E731
    u32 = lambda xs: {"seq": [I(x) for x in xs]}  # noqa: E731
    return {"record": [{"set": [{"string": s} for s in used]}, u32(idx[n] for n in names),
                       u32(idx[p] for p, _ in rows), u32(idx[k] for _, k in rows)]}


def _java(cmd, cases_path):
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(["nice", "-n", "10", *cmd], stdout=out, stderr=err)
        _, status, usage = os.wait4(p.pid, 0)
        code = os.waitstatus_to_exitcode(status)
        out.seek(0)
        err.seek(0)
        if code != 0:
            raise SystemExit(f"01 truffledata driver exited {code}: {err.read().decode()[-1500:]}")
        rows = [json.loads(line) for line in out.read().decode().split("\n") if line.strip()]
    return rows, {"user_s": usage.ru_utime, "sys_s": usage.ru_stime,
                  "maxrss_bytes": usage.ru_maxrss}


def verify(inv, st, ccfg, sample=None, seed=20261115):
    """Re-encode served leaves with truffledata; compare bytes; decode a sample."""
    drivers, workloads, order, leaf = modules()
    pcfg = store.load_profile_cfg()
    from rote02.cut import Rule
    rule = Rule(pcfg["layout"]["leaf"])
    cap = pcfg["layout"]["object_cap_bytes"]
    keys = list(inv["units"])
    if sample:
        keys = sorted(random.Random(seed).sample(keys, min(sample, len(keys))))
    work = paths.BUILD / "codec"
    work.mkdir(parents=True, exist_ok=True)
    identity = drivers._run(drivers.bebop_cmd("identity", str(paths.EXP06_SCHEMA)))[0][0]
    want = {o["id"]: o for o in st["objects"]}
    totals = {"leaves": 0, "bytes": 0, "mismatches": [], "errors": [], "batches": 0,
              "jvm_user_s": 0.0, "jvm_sys_s": 0.0, "jvm_maxrss_bytes": 0, "units": len(keys)}
    batch, batch_bytes, seen = [], 0, set()
    decode_pool = []

    def flush():
        nonlocal batch, batch_bytes
        if not batch:
            return
        path = work / f"encode-{totals['batches']}.jsonl"
        with open(path, "w") as f:
            for c in batch:
                f.write(json.dumps({"name": c["name"], "root": c["root"], "value": c["value"]}) + "\n")
        rows, use = _java(drivers.bebop_cmd("encode", str(paths.EXP06_SCHEMA), str(path)), path)
        totals["batches"] += 1
        totals["jvm_user_s"] += use["user_s"]
        totals["jvm_sys_s"] += use["sys_s"]
        totals["jvm_maxrss_bytes"] = max(totals["jvm_maxrss_bytes"], use["maxrss_bytes"])
        got = {r["name"]: r for r in rows}
        for c in batch:
            r = got.get(c["name"])
            if r is None or "error" in r:
                totals["errors"].append({"leaf": c["name"], "error": r and r.get("error"),
                                         "why": r and r.get("why")})
                continue
            b = bytes.fromhex(r["bytes"])
            totals["leaves"] += 1
            totals["bytes"] += len(b)
            if hashlib.sha256(b).hexdigest() != c["name"]:
                totals["mismatches"].append({"leaf": c["name"], "root": c["root"],
                                             "truffledata_len": len(b), "served_len": want[c["name"]]["len"]})
        path.unlink()
        batch, batch_bytes = [], 0

    t0 = time.time()
    for k in keys:
        facts = inventory.load_facts(inv["units"][k])
        exp_rows, ref_rows = store.leaf_rows(facts, leaf)
        for root, rows in (("ExportLeaf", exp_rows), ("RefLeaf", ref_rows)):
            if rows is None:
                continue
            try:
                parts = _groups(rows, root, rule, cap, leaf)
            except ValueError:
                continue   # refused over cap at store build: not served, nothing to verify
            for data, group in parts:
                oid = hashlib.sha256(data).hexdigest()
                if oid in seen:
                    continue
                seen.add(oid)
                if oid not in want:
                    totals["errors"].append({"leaf": oid, "error": "not in store"})
                    continue
                value = typed_ref_leaf(group, workloads, order) if root == "RefLeaf" \
                    else typed_export_leaf(group, order, leaf)
                batch.append({"name": oid, "root": root, "value": value})
                batch_bytes += len(data) * 4 + 64
                decode_pool.append((oid, root, data))
                if batch_bytes >= ccfg["batch_bytes"]:
                    flush()
    flush()
    served = {o["id"] for o in st["objects"]}
    totals["served_leaves"] = len(served)
    totals["verified_share"] = len(seen & served) / len(served) if served else None
    # Decode + validate + decodeReference by truffledata on a seeded sample.
    rng = random.Random(seed + 1)
    sample_d = rng.sample(decode_pool, min(ccfg["decode_sample"], len(decode_pool)))
    path = work / "decode.jsonl"
    with open(path, "w") as f:
        for oid, root, data in sample_d:
            f.write(json.dumps({"name": oid, "root": root, "bytes": data.hex()}) + "\n")
    rows, use = _java(drivers.bebop_cmd("decode", str(paths.EXP06_SCHEMA), str(path)), path)
    path.unlink()
    totals["decode_sample"] = len(sample_d)
    totals["decode_rejections"] = [{"leaf": r["name"], "decode": r["decode"],
                                    "validate": r["validate"], "reference": r["reference"]}
                                   for r in rows
                                   if (r["decode"], r["validate"], r["reference"]) != ("ok",) * 3]
    totals["decode_jvm_s"] = use["user_s"] + use["sys_s"]
    totals["wall_s"] = time.time() - t0
    totals["identity"] = identity
    totals["mismatch_count"] = len(totals["mismatches"])
    totals["mismatches"] = totals["mismatches"][:20]
    totals["error_count"] = len(totals["errors"])
    totals["errors"] = totals["errors"][:20]
    print(f"codec: {totals['leaves']} leaves ({totals['bytes'] / 2**20:.1f} MiB) re-encoded by "
          f"truffledata in {totals['batches']} JVM batches, {totals['mismatch_count']} byte "
          f"mismatches, {totals['error_count']} errors; decode sample {len(sample_d)}: "
          f"{len(totals['decode_rejections'])} rejections; verified share "
          f"{totals['verified_share']:.3f}", flush=True)
    return totals


def _groups(rows, root, rule, cap, leaf):
    """Like store.cut_leaves, but also return each group's rows."""
    if not rows:
        enc = leaf.encode_ref_leaf if root == "RefLeaf" else leaf.encode_export_leaf
        return [(enc([]), [])]
    keys = [store.ref_key(r) if root == "RefLeaf" else store.export_key(r) for r in rows]
    sizes = [store.ref_size(r) if root == "RefLeaf" else store.export_size(r) for r in rows]
    out = []
    for s, e in rule.cut(keys, lambda i: sizes[i]):
        group = rows[s:e]
        data = (leaf.encode_ref_leaf if root == "RefLeaf" else leaf.encode_export_leaf)(group)
        if len(data) > cap:
            raise ValueError("over cap")
        out.append((data, group))
    return out
