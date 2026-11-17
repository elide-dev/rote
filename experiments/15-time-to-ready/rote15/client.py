"""The Rote client: one configuration, from a fresh clone with a lockfile to every query answered.

`run` launches this module as its own process under `sandbox-exec` with reads
of every dependency location on the machine denied, and with 11/interface's
open logger (`audit/openlog.c`, DYLD-injected) recording every open/stat of
this process and of every tool it starts. The stages, each timed (wall,
this process's CPU, children's CPU) and charged bytes and round trips:

1. **establish** (13): lock-only context from the lockfile and own manifests
   plus the published tables. No Cargo, Maven, Elide, npm or TypeScript
   planner runs.
2. **manifest** (13): tier 1, the closure manifest by lock key (fetched,
   every embedded release manifest verified against its signed root); tier 3,
   every instance's release manifest fetched in one batch, verified and joined
   with the lock-only graph on the client.
3. **link** (11, split by 14): 11's binder over the client inputs and the
   published interface tables (link state, declarations and exports bound;
   references skipped) plus every closure release's outbound manifest and
   filter (14), verified.
4. **own** (11/interface): the consumer's own code indexed against
   producer-published interface artifacts only (JVM: javac over ABI stub jars;
   TypeScript: the compiler over declaration bundles; Rust: rust-analyzer
   scip over stub crates), each artifact sha256-verified on fetch.
5. **queries**: declaration and prefix answered from the binder's bound
   declarations and exports, with transfer charged as 12's pages through the
   13 manifest for the same query (11's facts are not re-cut into 12's pages;
   13 lists that as unmeasured); closure-wide references through 14's
   outbound shards, filters and per-edge binding; own-code references from
   the own index. A query the binder does not bind completely is reported
   unanswered, with its cause; nothing is guessed.

Network is modeled from bytes and round trips (common.transfer_s); local work
is measured. The parent compares answers with ground truth afterwards.
"""

import json
import os
import pickle
import resource
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

from . import common


def _children_cpu():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


class Stage:
    def __init__(self, rec, name):
        self.rec, self.name = rec, name

    def __enter__(self):
        self.w0, self.c0, self.k0 = time.perf_counter(), time.process_time(), _children_cpu()
        self.row = {"bytes": 0, "rtts": 0}
        return self.row

    def __exit__(self, *exc):
        self.row["wall_s"] = time.perf_counter() - self.w0
        self.row["cpu_s"] = time.process_time() - self.c0
        self.row["children_cpu_s"] = _children_cpu() - self.k0
        self.rec["stages"][self.name] = self.row
        return False


# ------------------------------------------------------------------ imports (outside the stages)

def modules():
    common.import_path(common.EXP13)
    common.import_path(common.EXP14)
    from rote13 import build as b13, closure as cl13, manifest as m13, npm as n13
    from rote13 import query as q13, store12 as s13
    from rote14 import l11 as l14, outbound as ob14, query as q14
    from . import snap
    mods11 = l14.modules()
    return {"b13": b13, "cl13": cl13, "m13": m13, "n13": n13, "q13": q13, "s13": s13,
            "l14": l14, "ob14": ob14, "q14": q14, "m11": mods11, "i": snap.iface_modules()}


# ------------------------------------------------------------------ stage helpers

def jvm_parts(b, u):
    """11's JVM `Binder.bind_unit`, declarations and exports only (verbatim rules, no references)."""
    res = {"release": f"{u['name']}@{u['version']}", "parts": {}, "unit_cause": None}
    sh = b.shard(u["sha"])
    if sh is None:
        res["unit_cause"] = "release not produced"
        return res
    if u["sources"] != sh["sources"]:
        res["unit_cause"] = "sources jar is not the release's own"
        return res
    mr = str(u["mr_selected"])
    if mr not in sh["iface"]:
        res["unit_cause"] = "multi-release selection not produced"
        return res
    # 11: declarations of Java-sourced releases are conditioned on (selection, --release).
    m11 = sys.modules[type(b).__module__]
    dc = m11.decl_cond(sh, mr, u["release"]) if hasattr(m11, "decl_cond") else mr
    if dc is None:
        res["unit_cause"] = "declarations not produced at this --release"
        return res
    # 11 (f06551e): javadoc-joined declarations bind only where their types resolve alike.
    doc_ok = b.doc_check(u, sh) if "@" in dc and hasattr(b, "doc_check") else None
    for part in ("declarations", "exports"):
        bound, unbound = {}, {}
        for key, vals in sh[part].items():
            v = next((x for x, ms in vals if dc in ms), None)
            if v is None:
                continue
            cause = doc_ok(key, v) if doc_ok else None
            if cause:
                unbound[key] = cause
            else:
                bound[key] = v
        res["parts"][part] = {"bound": bound, "unbound": unbound, "complete": not unbound}
    return res


def demand(c):
    """True when the JVM link step is 16's demand binder (14's `jvm_link` switch)."""
    return hasattr(c.link, "session")


def unit_parts(eco, c, key, cache):
    if key in cache:
        return cache[key]
    if eco == "jvm":
        u = c.link.b.by_key.get(key)
        res = jvm_parts(c.link.b, u) if u else {"parts": {}, "unit_cause": "unit not in the lock"}
    else:
        res = c.link.b.results.get(key) or {"parts": {}, "unit_cause": "unit not in the lock"}
    cache[key] = res
    return res


def leaf(path):
    return path.rsplit("::", 1)[-1]


# ------------------------------------------------------------------ own-code index (11/interface clients)

def own_jvm(i, kit, work, clone, rec):
    # 11/interface sandboxes its compiler with the account's Maven/Elide caches denied. This
    # client already runs under sandbox-exec (no nesting allowed), whose deny list holds them.
    i["jvm"].account_caches = lambda: []
    if kit.get("language") == "kotlin":
        return own_jvm_kotlin(i, kit, work, clone, rec)
    ij = i["jvm"]
    tc = ij.toolchain()
    cache = work / "cache"
    scheme = kit.get("jvm_stub_scheme", "jvm-abi-stub-v1")
    if scheme == "jvm-abi-stub-v2":
        # Round 2 of 11/interface: abi-v2 stubs as zstd frames, unpacked into stored jars.
        manifest = json.loads(ij.MANIFEST_V2.read_text())
        cp, nbytes, fetch_cost = ij.fetch_v2({"jars": kit["jars"]}, manifest, cache)
    else:
        manifest = json.loads(ij.MANIFEST.read_text())
        cp, nbytes, fetch_cost = ij.fetch({"jars": kit["jars"]}, manifest, cache)
    files = [str(clone / f) for f in kit["files"]]
    r = ij.run_javac(tc, cp, files, work / "own-out", clone, kit["jvm"], audit=True,
                     log=work / "own.open.log")
    rec["own_tool"] = {"cpu_s": r["cpu_s"], "wall_s": r["wall_s"], "errors": r["errors"],
                       "artifact_bytes": nbytes, "artifacts": len(cp), "fetch_verify_cpu_s": fetch_cost["cpu_s"],
                       "interface_text_parsed_cpu_s": 0.0, "stub_scheme": scheme}
    cmap = {os.path.realpath(x): j["release"] for x, j in zip(cp, kit["jars"])}
    occ, _ = ij.targets(work / "own-out" / "index.json", cmap)
    by_t = {}
    for (f, line, col, ln), ts in occ.items():
        for t in ts:
            fr = os.path.relpath(f, clone) if os.path.isabs(f) else f
            by_t.setdefault("\x1f".join(t), Counter())[f"{fr}:{line}:{col}:{ln}"] += 1
    return nbytes, by_t


def own_jvm_kotlin(i, kit, work, clone, rec):
    """A Kotlin consumer's own code: kotlinc + RoteKotlinIndex over the verified stub jars (11/interface)."""
    ij, ik = i["jvm"], i["jvm_kotlin"]
    tc = ij.toolchain()
    manifest = json.loads(ij.MANIFEST.read_text())
    cache = work / "cache"
    cp, nbytes, fetch_cost = ij.fetch({"jars": kit["jars"]}, manifest, cache)
    kt = [str(clone / f) for f in kit["kotlin_files"]]
    java = [str(clone / f) for f in kit["java_files"]]
    r = ik.run_kotlinc(tc, cp, clone, kt, java, work / "own-out", kit["jvm"], audit=True,
                       log=work / "own.open.log")
    rec["own_tool"] = {"cpu_s": r["cpu_s"], "wall_s": r["wall_s"], "errors": r["errors"],
                       "artifact_bytes": nbytes, "artifacts": len(cp), "fetch_verify_cpu_s": fetch_cost["cpu_s"],
                       "interface_text_parsed_cpu_s": 0.0, "tool": "kotlinc"}
    cmap = {os.path.realpath(x): j["release"] for x, j in zip(cp, kit["jars"])}
    occ, _ = ij.targets(work / "own-out" / "kindex.json", cmap)
    by_t = {}
    for (f, line, col, ln), ts in occ.items():
        for t in ts:
            fr = os.path.relpath(f, clone) if os.path.isabs(f) else f
            by_t.setdefault("\x1f".join(t), Counter())[f"{fr}:{line}:{col}:{ln}"] += 1
    return nbytes, by_t


def own_ts(i, kit, work, clone, rec):
    its, harness = i["ts"], i["harness"]
    n = its.node()
    req = dict(kit["request"])
    req["root"] = str(clone)
    req["own"] = [str(clone / f) for f in req["own"]]
    req["out"] = str(work / "client.json")
    rq = work / "client.request.json"
    rq.write_text(json.dumps(req))
    r = harness.measured([n, its.INDEXER, rq], cwd=work, audit=True, log=work / "own.open.log")
    if r["exit"] != 0:
        raise RuntimeError(f"TS client failed: {r['stderr'][-2000:]}")
    out = json.loads((work / "client.json").read_text())
    rec["own_tool"] = {"cpu_s": r["cpu_s"], "wall_s": r["wall_s"], "artifact_bytes": out["artifact_bytes"],
                       "artifacts": len(req["packages"]),
                       "interface_text_parsed_cpu_s": its.dep_cpu(out) + out["timing"]["artifact_load_cpu_s"],
                       "diagnostics": out["diagnostics"]}
    by_t = {}
    for f, line, col, ln, t in out["refs"]:
        fr = os.path.relpath(f, clone) if os.path.isabs(f) else f
        by_t.setdefault(t, Counter())[f"{fr}:{line}:{col}:{ln}"] += 1
    return out["artifact_bytes"], by_t


def own_rust(i, kit, work, clone, rec):
    ir, rp, harness = i["rust"], i["rust_plan"], i["harness"]
    tc = ir.Toolchain()
    manifest = json.loads(ir.MANIFEST.read_text())
    plan = kit["plan"]
    graph = {tuple(k.split("\x1f")): {**v, "deps": {e: tuple(d) for e, d in v["deps"].items()}}
             for k, v in plan["graph"].items()}
    pl = {**plan, "graph": graph, "project_dir": Path(plan["project_dir"])}
    choices = kit["profiles"]
    rp.choose_profile = lambda release, target, features: choices.get(release)  # published profile table
    cdir = work / "ra"
    info = ir.client_project(pl, tc, cdir, manifest)
    out = cdir / "index.scip"
    r = harness.measured([tc.ra, "scip", ".", "--output", out, "--exclude-vendored-libraries"],
                         cwd=cdir, env=tc.env, audit=True, log=work / "own.open.log", timeout=1800)
    if r["exit"] != 0 or not out.is_file():
        raise RuntimeError(f"rust-analyzer scip failed: {r['stderr'][-2000:]}")
    rec["own_tool"] = {"cpu_s": r["cpu_s"], "wall_s": r["wall_s"], "artifact_bytes": info["fetched_bytes"],
                       "artifacts": len(info["selection"]), "missing_artifacts": len(info["missing"]),
                       "fetch_verify_cpu_s": info["fetch_cpu_s"],
                       "interface_text_parsed_cpu_s": kit.get("iface_only_cpu_s")}
    with open(work / "rust-info.pickle", "wb") as h:
        pickle.dump(info, h)
    return info["fetched_bytes"], None   # per-target answers are derived by the parent (compare())


OWN = {"jvm": own_jvm, "ts": own_ts, "rust": own_rust}


# ------------------------------------------------------------------ main

def main(request_path):
    req = json.loads(Path(request_path).read_text())
    if req.get("selftest_read"):
        # `make check`: a client that reads a dependency file must be stopped (sandbox)
        # and counted (open log).
        out = {"selftest": req["selftest_read"]}
        try:
            with open(req["selftest_read"], "rb") as h:
                out["read_bytes"] = len(h.read())
        except OSError as e:
            out["error"] = f"{type(e).__name__}: {e.errno}"
        common.save_json(Path(req["out"]), out)
        return 0
    eco, run, tier = req["eco"], req["run"], req["tier"]
    cid = run.replace("/", "__")
    work = Path(req["work"])
    kit = json.loads((Path(req["kit"]) / "kit.json").read_text())
    clone = Path(req["clone"])
    rec = {"eco": eco, "run": run, "tier": tier, "mode": req["mode"], "stages": {}, "answers": {}}
    t_start = time.perf_counter()
    with Stage(rec, "startup"):
        M = modules()
        linkbytes = common.load_json(common.LINKBYTES / f"{eco}.json")
    # 1. lock-only establishment (13)
    b13 = M["b13"]
    with Stage(rec, "establish") as st:
        lockfile = M["n13"]._lockfile_mod() if eco == "ts" else None
        tables = b13.load_tables(eco)
        cdir13 = common.EXP13 / "build" / "clients" / eco / cid
        client13 = b13.load_client(eco, cdir13)
        cfg13 = b13.establish(eco, client13, tables, lockfile)
        st["bytes"] = common.du(common.EXP13 / "build" / "tables" / eco)
        st["rtts"] = 1
        st["units"] = len(cfg13["units"])
    # 2. closure manifest (13), tier 1 or tier 3
    store12 = M["s13"].Store(eco)
    roots = {dg: s["root"] for dg, s in store12.shards.items()}
    blob = (b13.MANIFESTS / eco / f"{cid}.r13c").read_bytes()
    cm_ref = None
    if tier == 3:
        # The instance -> object binding (12's rule) is taken from the built manifest's
        # header, as 13's tier-3 measurement does; not timed.
        cm_ref = M["m13"].open_closure_manifest(blob, roots, store12)
    with Stage(rec, "manifest") as st:
        if tier == 1:
            cm = M["m13"].open_closure_manifest(blob, roots, store12)
            st["bytes"] = len(blob)
            names = (b13.MANIFESTS / eco / f"{cid}.names").read_bytes()
            sizes = json.loads((b13.MANIFESTS / eco / f"{cid}.names.json").read_text())
            name_pages, pos = [], 0
            for n in sizes:
                name_pages.append(names[pos:pos + n])
                pos += n
        else:
            graph = M["cl13"].graph_of(eco, cfg13)
            objs = {inst["id"]: {p: o["digest"] for p, o in inst["objects"].items()}
                    for inst in cm_ref["header"]["instances"]}
            batch = {}
            for o in objs.values():
                for dg in o.values():
                    batch[dg] = (b13.RELEASES / eco / f"{dg}.r13r").read_bytes()
            links = {"pairwise": cm_ref["header"]["links"].get("pairwise_tables", []),
                     "merge_key": cm_ref["header"]["links"].get("merge_key"),
                     "env": cm_ref["header"]["links"].get("env", [])}
            cm = M["m13"].assemble_tier3(eco, cid, graph, objs, batch, roots, store12, links)
            st["bytes"] = sum(len(x) for x in batch.values())
            name_pages = None
        st["rtts"] = 1
        st["instances"] = len(cm["header"]["instances"])
    # 3. link step (11's binder, split by 14) + outbound manifests and filters (14)
    store14 = M["ob14"].Store(eco)
    with Stage(rec, "link") as st:
        client11 = common.zload(common.L11 / "build" / eco / "clients" / f"{cid}.json.zst")
        c = M["q14"].Client(eco, client11, store14, M["m11"])
        rels = sorted(set(c.units.values()))
        stem = (lambda r: M["m11"]["ts"].safe(r)) if eco == "ts" else (lambda r: r)
        lb = sum(linkbytes["releases"].get(stem(r), {}).get("link_bytes", 0) for r in rels)
        extra = 0
        if eco == "ts":
            mk = client11.get("merge_key")
            p = common.L11 / "build" / "ts" / "merge" / f"{mk}.json.zst"
            extra = p.stat().st_size if mk and p.is_file() else 0
        st["bytes"] = lb + c.manifest_bytes + c.filter_bytes + extra
        st["link_input_bytes"] = lb
        st["outbound_manifest_bytes"] = c.manifest_bytes
        st["filter_bytes"] = c.filter_bytes
        st["merge_table_bytes"] = extra
        st["rtts"] = 1
        st["link_cpu_s"] = c.link_cpu_s
        if eco == "jvm" and demand(c):
            # Demand link: nothing is fetched up front; binding pages are charged per query.
            st["bytes"] -= lb
            lb = c.link.session.stats["bytes"]
            st["bytes"] += lb
            st["link_input_bytes"] = lb
            st["link_mode"] = "demand"
        elif eco == "jvm":
            st["link_mode"] = "whole"
        st["releases"] = len(rels)
        st["units"] = len(c.units)
    # 4. own-code index (11/interface)
    with Stage(rec, "own") as st:
        nbytes, own_index = OWN[eco](M["i"], kit, work, clone, rec)
        st["bytes"] = nbytes
        st["rtts"] = 1
    # 5. queries
    q13 = M["q13"]
    parts_cache = {}
    cached = q13.Client(store12, cm, name_pages)
    store12.nocache(True)
    with Stage(rec, "queries") as st:
        nbytes = 0
        rounds = 0
        per_query = []
        for q in req["queries"]:
            t0 = time.perf_counter()
            ph = q13.Phases()
            cached.reset()
            op = q["op"]
            ans = {"op": op}
            if op in ("declaration", "prefix"):
                # Transfer: 12's pages for the same captured query through the manifest.
                wq = req["w12"][str(q["w12"])]
                arg = wq["qi"][1] if op == "declaration" else wq["qi"]
                try:
                    cached.answer(op, arg, wq["scope"], ph, tier == 1)
                except KeyError:
                    ans["transfer_note"] = "scope object not in this manifest"
                dem0 = c.link.session.stats["bytes"] if eco == "jvm" and demand(c) else None
                if dem0 is not None and op == "declaration":
                    u = c.link.b.by_key.get(q["unit"])
                    v, cause = (None, "unit not in the lock") if u is None else \
                        c.link.b.part_value(u, "declarations", q["identity"])
                    if v is not None:
                        ans.update(answered=True, value=v)
                    else:
                        ans.update(answered=False, cause=cause or "absent at this condition")
                elif dem0 is not None:
                    hits, causes = [], []
                    for k, label in zip(q["scope"], q["labels"]):
                        u = c.link.b.by_key.get(k)
                        if u is None:
                            causes.append(f"{label}: unit not in the lock")
                            continue
                        dst = c.link.b.unit_decl(u)
                        if "cause" in dst:
                            causes.append(f"{label}: {dst['cause']}")
                            continue
                        bound, unbound = c.link.b.exports_under(u, q["prefix"])
                        for s_ in bound.values():
                            e = json.loads(s_)
                            if leaf(e["path"]).startswith(q["prefix"]):
                                hits.append([label, e["path"], e["kind"]])
                        under = [cz for kk, cz in unbound.items()
                                 if leaf(kk.split("|", 1)[0]).startswith(q["prefix"])]
                        if under:
                            causes.append(f"{label}: {sorted(Counter(under))[0]}")
                    ans.update(answered=not causes, value=sorted(hits), cause="; ".join(causes[:3]) or None)
                elif op == "declaration":
                    res = unit_parts(eco, c, q["unit"], parts_cache)
                    p = res.get("parts", {}).get("declarations")
                    if p is None:
                        ans.update(answered=False, cause=res.get("unit_cause") or "unit not bound")
                    elif q["identity"] in p["bound"]:
                        ans.update(answered=True, value=p["bound"][q["identity"]])
                    else:
                        ans.update(answered=False, cause=p["unbound"].get(q["identity"]) or
                                   ("not in the producer facts of this class" if not p["complete"] else
                                    "absent from a complete part"))
                else:
                    hits, causes = [], []
                    for k, label in zip(q["scope"], q["labels"]):
                        res = unit_parts(eco, c, k, parts_cache)
                        p = res.get("parts", {}).get("exports")
                        if p is None:
                            causes.append(f"{label}: {res.get('unit_cause') or 'unit not bound'}")
                            continue
                        for s in p["bound"].values():
                            e = json.loads(s)
                            if leaf(e["path"]).startswith(q["prefix"]):
                                hits.append([label, e["path"], e["kind"]])
                        if p["complete"]:
                            continue
                        # Prefix-complete: 11's binder lists every producer export it did
                        # not bind; none under this prefix means the answer is complete,
                        # except in Rust sandwich mode (facts outside both profiles are
                        # not listed). The comparison with ground truth checks the rule.
                        if eco == "rust" and (res.get("extra") or {}).get("mode") == "sandwich":
                            causes.append(f"{label}: exports not complete (sandwich mode)")
                            continue
                        under = [cz for k, cz in p["unbound"].items()
                                 if leaf(k.split("|", 1)[0]).startswith(q["prefix"])]
                        if under:
                            causes.append(f"{label}: {sorted(Counter(under))[0]}")
                        elif not p["unbound"]:
                            causes.append(f"{label}: exports not complete (facts absent under this class)")
                    ans.update(answered=not causes, value=sorted(hits), cause="; ".join(causes[:3]) or None)
                rtt = ph.rtt
                qb = ph.bytes
                if dem0 is not None:
                    # Demand: the bytes are the verified pages fetched; 12's transfer kept apart.
                    ans["w12_bytes"] = qb
                    qb = c.link.session.stats["bytes"] - dem0
            elif op == "references":
                a, unb, info, stq = c.query(q["t"], q["d"])
                causes = Counter(unb.values())
                ans.update(answered=not unb, value=sorted(f"{u}\x1f{s}" for (u, s), n in a.items() for _ in range(n)),
                           cause=causes.most_common(1)[0][0] if causes else None,
                           unbound_sites=len(unb))
                rtt = info["rounds"]
                qb = stq["bytes"]
            else:  # own
                if own_index is None:
                    ans.update(answered=None)   # derived by the parent (Rust)
                else:
                    key = "\x1f".join(q["target"]) if isinstance(q["target"], list) else q["target"]
                    ans.update(answered=True, value=dict(own_index.get(key, {})))
                rtt, qb = 0, 0
            ans["local_s"] = time.perf_counter() - t0
            ans["bytes"], ans["rtts"] = qb, rtt
            nbytes += qb
            rounds = max(rounds, rtt)
            rec["answers"][q["id"]] = ans
            per_query.append(ans["local_s"])
        st["bytes"] = nbytes
        st["rtts"] = rounds
        st["queries"] = len(per_query)
    store12.nocache(False)
    rec["wall_s"] = time.perf_counter() - t_start
    ru = resource.getrusage(resource.RUSAGE_SELF)
    rec["process_cpu_s"] = ru.ru_utime + ru.ru_stime
    rec["children_cpu_s"] = _children_cpu()
    rec["maxrss_bytes"] = ru.ru_maxrss
    common.save_json(Path(req["out"]), rec)
    return 0
