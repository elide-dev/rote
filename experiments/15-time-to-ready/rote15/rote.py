"""Run the Rote client (client.py) sandboxed and audited; compare its answers with ground truth.

Every client run is a separate process:

    nice -n 10 sandbox-exec -p '(deny file-read* (subpath <dependency root>)) ...'
        env ROTE11_OPENLOG=<log> DYLD_INSERT_LIBRARIES=<openlog.dylib> python -m rote15 client

so a read of any dependency location fails (enforced) and every open/stat of
the client and of the own-code tool it launches is logged (counted). The
classifier is 11/interface's (`harness.classify_openlog`); a log without the
shim's `cwd` line is refused. Dependency roots: experiment 00's build trees
(Cargo registry sources and caches, Maven/Elide repositories, installed
`node_modules`, tarballs, consumer local facts) and every ground-truth file of
11/interface, 13, 14 and 15. Published producer data (12's pages, 13's tables
and manifests, 11's shards and tables, 14's outbound store, 11/interface's
stub jars, declaration bundles and stub crates) is what the client fetches.
"""

import json
import os
import pickle
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from . import common, javacpos, kits, select, snap


def deny_roots():
    i = common.L11I / "build"
    return [common.EXP00 / "build", common.EXP00 / "jvm" / "build", common.EXP00 / "ts" / "build",
            common.EXP11 / "build", common.EXP11 / "interface" / "build",
            common.EXP13 / "build" / "truth", common.EXP14 / "build" / "truth",
            common.QUERYSETS, kits.OWNTRUTH, common.BUILD / "baselines",
            i / "jvm" / "truth", i / "jvm" / "producer-run", i / "jvm" / "consumer", i / "jvm" / "fixture",
            i / "jvm" / "kfixture",
            i / "ts" / "consumer-downloads", i / "ts" / "work", i / "rust" / "client",
            # The account's Maven and Elide caches (11/interface denies them around its compilers).
            *(Path(__import__("pwd").getpwuid(os.getuid()).pw_dir) / d for d in (".m2", ".elide"))]


def sandbox_profile(deny):
    rules = ["(version 1)", "(allow default)"]
    for root in sorted({os.path.realpath(d) for d in deny}):
        rules.append(f'(deny file-read* (subpath "{root}"))')
    return "".join(rules)


def strip_truth(q):
    return {k: v for k, v in q.items() if k not in ("truth", "path", "kind", "span")}


def client_request(eco, run, tier, mode, qs, own, work, out):
    wl = common.zload(common.EXP12 / "build" / "workload" / f"{eco}.json.zst")
    w12 = {}
    for q in qs:
        if "w12" in q:
            wq = wl["queries"][q["w12"]]
            w12[str(q["w12"])] = {"qi": wq["qi"], "scope": wq["scope"]}
    return {"eco": eco, "run": run, "tier": tier, "mode": mode, "work": str(work),
            "kit": str(kits.kit_dir(eco, run)), "clone": str(work / "clone"),
            "queries": [strip_truth(q) for q in qs] + [strip_truth(q) for q in own],
            "w12": w12, "out": str(out)}


def launch(req_path, log, timeout=3600):
    m = snap.iface_modules()
    dylib = m["paths"].AUDIT_LIB
    argv = ["/usr/bin/nice", "-n", "10", "/usr/bin/sandbox-exec", "-p", sandbox_profile(deny_roots()),
            "/usr/bin/env", f"ROTE11_OPENLOG={log}", f"DYLD_INSERT_LIBRARIES={dylib}",
            sys.executable, "-B", "-m", "rote15", "client", "--request", str(req_path)]
    env = common.tool_env(common.BUILD / "home")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if os.environ.get("ROTE_JVM_LINK"):
        # 14's JVM link switch (whole shards or 16's demand pages), for comparison runs.
        env["ROTE_JVM_LINK"] = os.environ["ROTE_JVM_LINK"]
    t0 = time.perf_counter()
    p = subprocess.run(argv, cwd=common.HERE, env=env, capture_output=True, timeout=timeout)
    wall = time.perf_counter() - t0
    if p.returncode != 0:
        raise RuntimeError(f"Rote client failed ({p.returncode}):\n{p.stderr.decode()[-4000:]}")
    return wall


def audit(work, log):
    h = snap.iface_modules()["harness"]
    allowed = {"published-12": common.EXP12 / "build", "published-13": common.EXP13 / "build",
               "published-14": common.EXP14 / "build", "published-16": common.EXP16 / "build" / "store",
               "code-16": common.EXP16 / "rote16", "interface-artifacts": common.L11I / "build",
               "client-work": work, "experiment-15": common.HERE}
    out = {"client": h.classify_openlog(log, deny_roots(), allowed)}
    own_log = work / "own.open.log"
    if own_log.is_file():
        out["own_tool"] = h.classify_openlog(own_log, deny_roots(), allowed)
    else:
        raise RuntimeError(f"own-code tool audit log missing: {own_log}")
    out["dependency_opened"] = sum(v["dependency_opened"] for v in out.values() if isinstance(v, dict))
    out["dependency_probed"] = sum(v["dependency_probed"] for v in out.values() if isinstance(v, dict))
    out["examples"] = sum((v["dependency_examples"] for k, v in out.items() if isinstance(v, dict)), [])[:20]
    return out


# ------------------------------------------------------------------ comparison with ground truth

def _site(h):
    return f"{h[0]}\x1f{h[1]}:{h[2]}:{h[3]}:{h[4]}"


def rust_own_answers(run, work, own):
    """Per own-code target: 11/interface's compare() verdicts over the client's SCIP index."""
    m = snap.iface_modules()
    ir, rp, rs = m["rust"], m["rust_plan"], m["rust_scip"]
    project, config = run.split("/")
    pl = rp.plan(project, config)
    with open(work / "rust-info.pickle", "rb") as h:
        info = pickle.load(h)
    cdir = work / "ra"
    docs = rs.read_index((cdir / "index.scip").read_bytes())
    cmp_ = ir.compare(pl, info, cdir, docs)
    bad = Counter()
    for e in cmp_["unbound_examples"]:
        bad[(f"{e['truth'][0]}|{e['truth'][1]}", "unbound")] += 1
    for e in cmp_["wrong_examples"]:
        bad[(f"{e['truth'][0]}|{e['truth'][1]}", "wrong")] += 1
    capped = len(cmp_["unbound_examples"]) >= 4000 or len(cmp_["wrong_examples"]) >= 40
    out = {}
    for q in own:
        n = sum(q["truth"].values())
        unb, wr = bad[(q["target"], "unbound")], bad[(q["target"], "wrong")]
        out[q["id"]] = {"truth": n, "equal": n - unb - wr, "unbound": unb, "wrong": wr}
    return out, {"references": cmp_["references"], "capped_examples": capped}


def compare(eco, run, qs, own, rec, ts_stub_units=None, rust_own=None, jpos=None):
    rows = []
    for q in qs + own:
        a = rec["answers"].get(q["id"], {})
        row = {"id": q["id"], "op": q["op"], "answered": bool(a.get("answered")), "verdict": None,
               "cause": a.get("cause"), "local_s": a.get("local_s"), "bytes": a.get("bytes"),
               "rtts": a.get("rtts")}
        if q["op"] in ("declaration", "prefix"):
            if a.get("answered"):
                row["verdict"] = "equal" if a["value"] == q["truth"] else "wrong"
                if q["op"] == "declaration" and row["verdict"] == "equal" and jpos:
                    # The span Rote publishes for the declaration against javac's range.
                    row["javac"] = javacpos.span_verdict(q.get("span"), jpos.get(q["id"]))
            else:
                row["verdict"] = "unbound"
        elif q["op"] == "references":
            truth = Counter(_site(h) for h in q["truth"])
            got = Counter(a.get("value") or [])
            eq = sum((truth & got).values())
            extra = got - truth
            redirected = 0
            if ts_stub_units:
                for s, n in list(extra.items()):
                    if s.split("\x1f", 1)[0] in ts_stub_units:
                        redirected += n
                        del extra[s]
            row.update(truth=sum(truth.values()), equal=eq, extra=sum(extra.values()), redirected=redirected)
            if a.get("answered"):
                row["verdict"] = "equal" if eq == sum(truth.values()) and not extra else "wrong"
            else:
                row["verdict"] = "wrong" if extra else "unbound"
        else:  # own
            if eco == "rust":
                v = rust_own[q["id"]]
                row.update(truth=v["truth"], equal=v["equal"])
                row["answered"] = v["unbound"] == 0 and v["wrong"] == 0
                row["verdict"] = "equal" if row["answered"] else ("wrong" if v["wrong"] else "unbound")
            else:
                truth = Counter(q["truth"])
                got = Counter(a.get("value") or {})
                eq = sum((truth & got).values())
                extra = sum((got - truth).values())
                row.update(truth=sum(truth.values()), equal=eq, extra=extra)
                row["answered"] = eq == sum(truth.values()) and not extra
                row["verdict"] = "equal" if row["answered"] else ("wrong" if extra else "unbound")
                if not row["answered"]:
                    row["cause"] = f"own index: {sum(truth.values()) - eq} positions unbound, {extra} other"
        rows.append(row)
    return rows


# ------------------------------------------------------------------ one configuration

def run_config(cfg, eco, run, qs, own, out_dir, log=print):
    results = []
    stub_units = None
    if eco == "ts":
        common.import_path(common.EXP14)
        from rote14 import truth as truth14
        common.import_path(common.L11)
        from rote11 import ts as t11
        g = truth14.Graph("ts", run)
        stubs = t11.stubs(run)
        stub_units = {k for k, u in g.by_key.items() if u.get("facts") in stubs}
    jpos = None
    if eco == "jvm":
        # javac's range of every declaration, the reference Rote's published spans are
        # scored against (the same reference the language servers are held to).
        from . import baselines
        inv_, units_ = baselines.jvm_inventory(run), baselines.unit_map("jvm", run)
        sources_of = {j["component"]: j["sources"] for j in inv_["jars"] if j.get("sources")}

        def src_of(u, units=units_, sources_of=sources_of):
            x = units.get(u)
            return None if x is None else sources_of.get(f"{x['name']}:{x['version']}")
        jpos = javacpos.positions(run, qs, src_of, common.tool_env(common.BUILD / "home"), log)
    for rep in range(cfg["run"]["repetitions"]):
        for tier in (1, 3):
            for mode in ("measured",):
                work = common.WORK / "rote" / eco / run.replace("/", "__") / f"t{tier}-{mode}"
                if work.exists():
                    shutil.rmtree(work)
                work.mkdir(parents=True)
                # Fresh clone: the consumer's own tree, copied before the clock starts.
                kd = kits.kit_dir(eco, run)
                shutil.copytree(kd / "clone", work / "clone", symlinks=True)
                req = client_request(eco, run, tier, mode, qs, own, work, work / "result.json")
                rp_ = work / "request.json"
                rp_.write_text(json.dumps(req))
                log_path = work / "client.open.log"
                outer_wall = launch(rp_, log_path)
                rec = common.load_json(work / "result.json")
                rec["outer_wall_s"] = outer_wall
                rec["audit"] = audit(work, log_path)
                rust_own = None
                if eco == "rust":
                    rust_own, rec["rust_own_compare"] = rust_own_answers(run, work, own)
                rec["rows"] = compare(eco, run, qs, own, rec, stub_units, rust_own, jpos)
                rec["rep"] = rep
                results.append(rec)
                n_ok = sum(1 for r in rec["rows"] if r["verdict"] == "equal")
                n_wrong = sum(1 for r in rec["rows"] if r["verdict"] == "wrong")
                log(f"  rote {eco} {run} tier {tier} {mode} rep {rep}: wall {rec['wall_s']:.2f} s, "
                    f"answered {n_ok}/{len(rec['rows'])}, wrong {n_wrong}, dependency files "
                    f"{rec['audit']['dependency_opened']}+{rec['audit']['dependency_probed']}")
                for p in (work / "clone", work / "ra" / "own", work / "cache", work / "own-out" / "classes"):
                    shutil.rmtree(p, ignore_errors=True)
    return results
