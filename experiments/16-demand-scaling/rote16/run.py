"""`make run`: consumer cost of the whole-release path against the demand path.

Two clients answer the same queries over the same producer data (11's JVM
shards at the pinned commit):

* **whole** (11 / 14 / 15's clients today): fetch every release object a
  query touches, whole (11's `*.json.zst` shard: read, decompress, parse),
  and build 11's tables over it; binding a site links its unit against every
  closure jar's full interface table.
* **demand** (this experiment): fetch, verify and decode only the pages the
  query's lookups name (`client.Session`), and bind through
  `client.DemandBinder` (11's `bind_target` over lookups).

Each scenario runs in a fresh process (`python -m rote16 measure`), so peak
RSS, CPU and wall belong to it alone. Inside, every query starts cold: a new
session with no page cache, pages read with `F_NOCACHE`; per-query latency is
the wall time from query to answer (local work only: network is reported as
bytes and round-trip levels, not simulated). Scenarios:

1. **Corpus workload**, per configuration: declaration lookups (one unit, one
   key), exported-name prefix queries (one unit), closure-wide reference
   queries (a target in a release; every unit whose closure holds it binds
   the sites that name it), own-code resolution (each dependency target the
   consumer's own code names, from 11/interface's ground truth: which jar
   defines it and whether that jar declares it).
2. **Dependency size ladder**: the same single-release queries (declarations,
   prefixes, binding sites) against releases from the smallest to the largest
   shards (kotlin-stdlib, Guava, jackson-databind).
3. **Fraction used**: bind k sites and look up k declarations of one large
   release (k = 1 ... all).

Answers of the two clients are compared (they must be equal).
"""

import json
import os
import random
import subprocess
import sys
import time
from collections import Counter
from compression import zstd
from datetime import datetime, timezone

from . import client, common, l11, store

SEED = 20261116


# ------------------------------------------------------------------ whole client

class Whole:
    """11's whole-shard client path: shards fetched whole, tables built over them."""

    def __init__(self, jvm, c):
        self.jvm = jvm
        self.c = c
        self.stats = Counter()
        self.b = None

    def shard_bytes(self, sha):
        p = self.jvm.SHARDS / f"{sha}.json.zst"
        if not p.is_file():
            return None
        fd = common.open_nocache(str(p))
        try:
            data = os.pread(fd, p.stat().st_size, 0)
        finally:
            os.close(fd)
        self.stats["bytes"] += len(data)
        self.stats["objects"] += 1
        return json.loads(zstd.decompress(data))

    def binder(self):
        """A fresh 11 Binder whose shard loads are counted (each query starts cold)."""
        b = self.jvm.Binder(self.c)
        orig = b.shard

        def shard(sha):
            if sha not in b.shards:
                b.shards[sha] = self.shard_bytes(sha) if sha else None
            return orig(sha)
        b.shard = shard
        return b


def whole_link(b, u, jk):
    """11's `bind_refs` context for one unit (14's split), over whole shards."""
    jvm = sys.modules[type(b).__module__]
    sh = b.shard(u["sha"])
    if sh is None or u["sources"] != sh["sources"] or str(u["mr_selected"]) not in sh["iface"]:
        return None
    n = str(u["release"])
    var = sh["variants"].get(n)
    if var is None or not var["refs"]:
        return None
    order = [u] + [b.by_key[k] for k in u["closure_keys"] if k in b.by_key]
    table, unknown = {}, []
    for jar in order:
        it = b.iface(jar)
        if it is None:
            unknown.append(jar["name"])
            continue
        for cls in it["classes"]:
            table.setdefault(cls, jar)
        for name, ms in it["members"].items():
            for cls, _, _ in ms:
                table.setdefault(cls, jar)
    parents = {}
    for jar in order:
        it = b.iface(jar)
        for cls, (sup, ifs) in (it or {}).get("classes", {}).items():
            parents.setdefault(cls, [x for x in [sup, *ifs] if x])
    children = {}
    for cls, ps in parents.items():
        for x in ps:
            children.setdefault(x, []).append(cls)
    rc = {}

    def related(cls):
        if cls not in rc:
            subs, stack = {cls}, [cls]
            while stack:
                for c in children.get(stack.pop(), ()):
                    if c not in subs:
                        subs.add(c)
                        stack.append(c)
            out_, stack = set(subs), list(subs)
            while stack:
                for x in parents.get(stack.pop(), ()):
                    if x not in out_:
                        out_.add(x)
                        stack.append(x)
            rc[cls] = out_
        return rc[cls]
    kpkg = jk.package_members(order, b.iface)
    classpath = var["classpath"]
    prod_shas = {b.sha_of.get(c) for c in classpath}
    prod_by_ga = {jvm.ga(c): c for c in classpath}
    changed = [j for j in order[1:] if j["sha"] not in prod_shas]
    same = not changed and not unknown and {j["sha"] for j in order[1:]} == prod_shas - {None}
    fam = {}

    def family_ok(name, cls):
        if (name, cls) not in fam:
            ok, rel = True, None
            for j in changed:
                it = b.iface(j)
                if it is None:
                    ok = False
                    break
                fc = it["members"].get(name) or []
                if not fc:
                    continue
                rel = rel or related(cls)
                fc = sorted(tuple(x) for x in fc if x[0] in rel)
                if not fc:
                    continue
                pc = prod_by_ga.get(j["name"])
                psh = None if pc is None else b._shard_by_coords(pc)
                pit = None if psh is None else psh["iface"].get(b._prod_mr(psh, n))
                if pit is None or fc != sorted(tuple(x) for x in pit["members"].get(name) or [] if x[0] in rel):
                    ok = False
                    break
            fam[(name, cls)] = ok
        return fam[(name, cls)]
    ctx = {"changed": changed, "same": same, "family_ok": family_ok,
           "by_ga": {j["name"]: j for j in order[1:]},
           **jk.ctx_extras(b, kpkg, changed, prod_by_ga, n)}
    return {"u": u, "n": n, "table": table, "unknown": unknown, "ctx": ctx, "sh": sh}


def whole_bind(b, st, site, jk):
    """Bound values of one site under 11's base context (pairwise tables not consulted)."""
    sh = st["sh"]
    stored = next((x for x, ns in sh["references"].get(site, ()) if st["n"] in ns), None)
    if stored is None:
        return Counter(), "site not stored at this --release"
    got, cause = Counter(), None
    ctx = jk.site_ctx(site, st["ctx"])
    for t in stored:
        v, c = b.bind_target(t, st["u"], st["table"], st["unknown"], ctx)
        if v is None:
            cause = c
        else:
            got[v] += 1
    return got, cause


def demand_bind(d, u, site, jk):
    """The demand binder's site binding under the base context (same rule as whole_bind)."""
    st = d.link(u)
    if "cause" in st:
        return Counter(), st["cause"]
    stored = d.stored(u, site)
    if stored is None:
        return Counter(), "site not stored at this --release"
    got, cause = Counter(), None
    ctx = jk.site_ctx(site, st["base"])
    for t in stored:
        v, c = d.bind_target(t, u, st["table"], st["unknown"], ctx)
        if v is None:
            cause = c
        else:
            got[v] += 1
    return got, cause


# ------------------------------------------------------------------ queries

def declaration(mode, env, q):
    u = env["units"][q["unit"]]
    if mode == "whole":
        sh = env["whole"].shard_bytes(u["sha"])
        vals = None if sh is None else sh["declarations"].get(q["key"])
    else:
        v = env["session"].get(u["sha"], "d", q["key"])
        vals = None if v is None else json.loads(v)
    mr = str(u["mr_selected"])
    return next((x for x, ms in vals or () if mr in ms), None)


def prefix(mode, env, q):
    u = env["units"][q["unit"]]
    mr = str(u["mr_selected"])
    out = []
    if mode == "whole":
        sh = env["whole"].shard_bytes(u["sha"])
        for key, vals in (sh or {}).get("exports", {}).items():
            v = next((x for x, ms in vals if mr in ms), None)
            if v is not None and json.loads(v)["path"].rsplit("::", 1)[-1].startswith(q["prefix"]):
                out.append(key)
    else:
        s = env["session"]
        keys = sorted({k.split("\0", 1)[1] for k, _ in s.prefix(u["sha"], "n", q["prefix"])})
        for key in keys:
            vals = json.loads(s.get(u["sha"], "e", key))
            v = next((x for x, ms in vals if mr in ms), None)
            if v is not None and json.loads(v)["path"].rsplit("::", 1)[-1].startswith(q["prefix"]):
                out.append(key)
    return sorted(out)


def bind_sites(mode, env, q):
    """Bind given sites of one unit (the demand a query or own-code index puts on the binder)."""
    u = env["units"][q["unit"]]
    jk = env["jk"]
    out = []
    if mode == "whole":
        b = env["whole"].binder()
        st = whole_link(b, u, jk)
        for site in q["sites"]:
            got, cause = (Counter(), "no link") if st is None else whole_bind(b, st, site, jk)
            out.append([site, sorted(got.items()), cause])
    else:
        d = env["demand"]()
        for site in q["sites"]:
            got, cause = demand_bind(d, u, site, jk)
            if cause and "cause" in d.link(u):
                got, cause = Counter(), "no link"
            out.append([site, sorted(got.items()), cause])
    return out


def references(mode, env, q):
    """Closure-wide usage sites of target `sym|kind` defined in release D (unit key q['d'])."""
    jk = env["jk"]
    want_suffix = f"|{q['sym']}|{q['kind']}"
    out = []
    for ukey in q["scope"]:
        u = env["units"][ukey]
        slot = ("self" if ukey == q["d"] else "x") + want_suffix
        if mode == "whole":
            b = env["whole"].binder()
            st = whole_link(b, u, jk)
            if st is None:
                continue
            sh = st["sh"]
            sites = sorted(s for s, vals in sh["references"].items()
                           for ts, ns in vals if st["n"] in ns and any(
                               (t if t.startswith(("self|", "toolchain|", "unresolved|")) else store.slot_target(t))
                               == slot for t in ts))
            for site in sites:
                got, _ = whole_bind(b, st, site, jk)
                for v, c in got.items():
                    if v == q["d"] + want_suffix:
                        out.append([ukey, site, c])
        else:
            d = env["demand"]()
            if "cause" in d.link(u):
                continue
            for site in d.sites_for(u, slot):
                got, _ = demand_bind(d, u, site, jk)
                for v, c in got.items():
                    if v == q["d"] + want_suffix:
                        out.append([ukey, site, c])
    return sorted(out)


def own(mode, env, q):
    """Which closure jar defines each dependency target the own code names (and declares it)."""
    root = env["root"]
    out = []
    if mode == "whole":
        b = env["whole"].binder()
        order = [b.by_key[k] for k in root["closure"] if k in b.by_key]
        table = {}
        for jar in order:
            it = b.iface(jar)
            for cls in (it or {}).get("classes", {}):
                table.setdefault(cls, jar)
            for name, ms in (it or {}).get("members", {}).items():
                for cls, _, _ in ms:
                    table.setdefault(cls, jar)
        for sym, kind in q["targets"]:
            cls = sym.split("#", 1)[0]
            jar = table.get(cls)
            ok = None
            if jar is not None:
                name = sym.split("#", 1)[1].split("(", 1)[0] if "#" in sym else None
                ok = name is None or any(k == f"{sym}|{kind}" for _, k, _ in b.iface(jar)["members"].get(name, ()))
            out.append([sym, kind, jar["key"] if jar else None, ok])
    else:
        d = env["demand"]()
        order = [d.by_key[k] for k in root["closure"] if k in d.by_key]
        for sym, kind in q["targets"]:
            cls = sym.split("#", 1)[0]
            jar = next((j for j in order if (it := d.iface(j)) is not None
                        and it["classes"].entry(cls) is not None), None)
            ok = None
            if jar is not None:
                name = sym.split("#", 1)[1].split("(", 1)[0] if "#" in sym else None
                ok = name is None or any(k == f"{sym}|{kind}" for _, k, _ in d.iface(jar)["members"].get(name, ()))
            out.append([sym, kind, jar["key"] if jar else None, ok])
    return out


OPS = {"declaration": declaration, "prefix": prefix, "bind": bind_sites, "references": references, "own": own}


# ------------------------------------------------------------------ measured child

def measure_child(spec_path):
    """One scenario in this process: every query cold, then the process's peak RSS and CPU."""
    spec = json.loads(open(spec_path).read())
    t_start = time.process_time()
    m = l11.modules()
    jvm, jk = m["jvm"], m["jvm_kotlin"]
    c = common.zload(spec["client"])
    units = {u["key"]: u for u in c["units"] if u.get("key")}
    server = store.Server()
    Demand = client.demand_binder_class(jvm, jk)
    base_cpu = time.process_time() - t_start
    base_rss = client.rss_bytes()
    rows, answers = [], []
    total = Counter()
    for q in spec["queries"]:
        env = {"units": units, "jk": jk, "root": spec.get("root")}
        sess = client.Session(server, {})
        w = Whole(jvm, c)
        env["session"] = sess
        env["whole"] = w
        env["demand"] = lambda: Demand(c, sess)
        t0 = time.perf_counter()
        c0 = time.process_time()
        ans = OPS[q["op"]](spec["mode"], env, q)
        wall, cpu = time.perf_counter() - t0, time.process_time() - c0
        st = sess.stats if spec["mode"] == "demand" else w.stats
        rows.append({"id": q["id"], "op": q["op"], "wall_ms": wall * 1000, "cpu_ms": cpu * 1000,
                     "bytes": st["bytes"], "pages": st.get("pages", 0) + st.get("manifests", 0),
                     "objects": st.get("objects", 0)})
        total.update(st)
        answers.append([q["id"], common.sha(common.cbytes(ans).decode().encode() if False else common.cbytes(ans))])
    out = {"mode": spec["mode"], "rows": rows, "answers": answers, "rss_bytes": client.rss_bytes(),
           "baseline_rss_bytes": base_rss, "setup_cpu_s": base_cpu, "cpu_s": time.process_time() - t_start,
           "totals": dict(total)}
    with open(spec["out"], "w") as f:
        json.dump(out, f)


def measure(scenario, mode, client_path, queries, root=None):
    WORK = common.WORK / "specs"
    WORK.mkdir(parents=True, exist_ok=True)
    tag = f"{scenario}-{mode}"
    spec = {"mode": mode, "client": str(client_path), "queries": queries, "root": root,
            "out": str(WORK / f"{tag}.out.json")}
    sp = WORK / f"{tag}.json"
    sp.write_text(json.dumps(spec))
    env = common.tool_env(PYTHONDONTWRITEBYTECODE="1")
    t0 = time.perf_counter()
    subprocess.run(["nice", "-n", "10", sys.executable, "-B", "-m", "rote16", "measure", str(sp)],
                   cwd=common.HERE, env=env, check=True)
    res = json.loads(open(spec["out"]).read())
    res["process_wall_s"] = time.perf_counter() - t0
    return res


# ------------------------------------------------------------------ workloads

def load_shard(jvm, sha):
    p = jvm.SHARDS / f"{sha}.json.zst"
    return common.zload(p) if p.is_file() else None


def own_targets(project, config, units, jvm):
    """Dependency targets the own code names (11/interface ground truth; never read by a client)."""
    base = common.EXP11 / "interface" / "build" / "jvm" / "truth"
    for p in (base / project / config / "index.json", base / "kotlin" / project / config / "kindex.json"):
        if p.is_file():
            idx = json.loads(p.read_text())
            out = set()
            for o in idx["occurrences"]:
                origin = idx["origins"][o[6]]
                if origin.startswith("jar:file:") and "/lib/ct.sym" not in origin and \
                        not o[4].startswith(("local:", "local-type:", "unresolved:")):
                    out.add((o[4], o[5]))
            return sorted(out)
    return None


def corpus_queries(jvm, c, rng, n_decl=20, n_prefix=10, n_refs=5):
    units = [u for u in c["units"] if u.get("documented") and u.get("kind") == "registry" and u.get("key")]
    shards = {u["key"]: load_shard(jvm, u["sha"]) for u in units}
    units = [u for u in units if shards[u["key"]] is not None]
    qs = []
    for i in range(n_decl):
        u = rng.choice(units)
        keys = sorted(shards[u["key"]]["declarations"])
        if keys:
            qs.append({"id": f"d{i}", "op": "declaration", "unit": u["key"], "key": rng.choice(keys)})
    for i in range(n_prefix):
        u = rng.choice(units)
        names = sorted({json.loads(v[0][0])["path"].rsplit("::", 1)[-1]
                        for v in shards[u["key"]]["exports"].values()})
        if names:
            nm = rng.choice(names)
            qs.append({"id": f"p{i}", "op": "prefix", "unit": u["key"], "prefix": nm[:min(len(nm), 3)]})
    # references: targets in a release D that sites of the closure name ("x|..." stored targets)
    users = {}
    for u in units:
        sh = shards[u["key"]]
        n = str(u["release"])
        for site, vals in sh["references"].items():
            for ts, ns in vals:
                if n in ns:
                    for t in ts:
                        if t.startswith("x|"):
                            users.setdefault(store.slot_target(t), set()).add(u["key"])
    cands = sorted(t for t, us in users.items() if len(us) >= 1)
    by_cls = {}
    for u in units:
        it = shards[u["key"]]["iface"].get(str(u["mr_selected"])) or {}
        for cls in it.get("classes", {}):
            by_cls.setdefault(cls, u["key"])
        for ms in it.get("members", {}).values():
            for owner, _, _ in ms:
                by_cls.setdefault(owner, u["key"])
    picked = 0
    for t in rng.sample(cands, min(len(cands), 200)):
        _, sym, kind = t.split("|", 2)
        dkey = by_cls.get(sym.split("#", 1)[0])
        if dkey is None:
            continue
        scope = [u["key"] for u in units if dkey in u["closure_keys"] or u["key"] == dkey]
        qs.append({"id": f"r{picked}", "op": "references", "d": dkey, "sym": sym, "kind": kind, "scope": scope})
        picked += 1
        if picked >= n_refs:
            break
    return qs, shards


# ------------------------------------------------------------------ main

def main(args):
    m = l11.modules()
    jvm = m["jvm"]
    rng = random.Random(SEED)
    configs = args or ["ktor-client-okhttp-3.6.1/gradle-jvm21", "jib-core-0.28.2/gradle-jvm21",
                       "okhttp-5.5.1/gradle-jvm21", "retrofit-3.0.0/gradle-jvm21"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    head = subprocess.run(["git", "rev-parse", "--short=8", "HEAD"], cwd=common.REPO, capture_output=True,
                          text=True).stdout.strip()
    out_dir = common.RESULTS / f"{stamp}-{head}"
    out_dir.mkdir(parents=True, exist_ok=True)
    results = {"corpus": {}, "ladder": {}, "fraction": {}}
    store_meta = json.loads((common.STORE / "store.json").read_text())

    # 1. corpus workload
    for run in configs:
        cpath = l11.clients()[0].parent / f"{run.replace('/', '__')}.json.zst"
        c = common.zload(cpath)
        qs, shards = corpus_queries(jvm, c, rng)
        project, config = run.split("/")
        root_closure = sorted({k for u in c["units"] if u.get("kind") == "registry" for k in [u["key"]] if k})
        tg = own_targets(project, config, None, jvm)
        if tg:
            qs.append({"id": "own", "op": "own", "targets": [list(x) for x in tg]})
        res = {mode: measure(f"corpus-{run.replace('/', '__')}", mode, cpath, qs,
                             root={"closure": root_closure}) for mode in ("whole", "demand")}
        res["equal_answers"] = res["whole"]["answers"] == res["demand"]["answers"]
        results["corpus"][run] = res
        print(f"corpus {run}: equal {res['equal_answers']}; RSS whole {res['whole']['rss_bytes']/2**20:.0f} "
              f"MiB demand {res['demand']['rss_bytes']/2**20:.0f} MiB", flush=True)

    # 2. size ladder and 3. fraction used, over every release a client configuration has
    ladder_client = {}
    for f in l11.clients():
        c = common.zload(f)
        for u in c["units"]:
            if u.get("documented") and u.get("kind") == "registry" and u.get("sha") in store_meta["releases"]:
                ladder_client.setdefault(u["sha"], (f, u))
    by_size = sorted(ladder_client, key=lambda s: store_meta["releases"][s]["shard_bytes"])
    pick = sorted({by_size[int(i * (len(by_size) - 1) / 7)] for i in range(8)} |
                  {s for s in by_size if any(x in store_meta["releases"][s]["release"] for x in
                                             ("kotlin-stdlib:2.2", "guava:33", "jackson-databind:2.22"))},
                  key=lambda s: store_meta["releases"][s]["shard_bytes"])
    for sha in pick:
        f, u = ladder_client[sha]
        sh = load_shard(jvm, sha)
        n = str(u["release"])
        sites = sorted(s for s, vals in sh["references"].items() if any(n in ns for _, ns in vals))
        keys = sorted(sh["declarations"])
        r2 = random.Random(f"{SEED}:{sha}")
        names = sorted({json.loads(v[0][0])["path"].rsplit("::", 1)[-1] for v in sh["exports"].values()})
        qs = [{"id": f"d{i}", "op": "declaration", "unit": u["key"], "key": k}
              for i, k in enumerate(r2.sample(keys, min(10, len(keys))))]
        qs += [{"id": f"p{i}", "op": "prefix", "unit": u["key"], "prefix": nm[:3]}
               for i, nm in enumerate(r2.sample(names, min(5, len(names))))]
        if sites:
            qs.append({"id": "b10", "op": "bind", "unit": u["key"], "sites": r2.sample(sites, min(10, len(sites)))})
        res = {mode: measure(f"ladder-{sha[:12]}", mode, f, qs) for mode in ("whole", "demand")}
        res["equal_answers"] = res["whole"]["answers"] == res["demand"]["answers"]
        res["release"] = store_meta["releases"][sha]
        res["sites"] = len(sites)
        res["declarations"] = len(keys)
        results["ladder"][sha] = res
        print(f"ladder {res['release']['release']}: {res['release']['shard_bytes']/2**10:.0f} KiB, equal "
              f"{res['equal_answers']}", flush=True)

    big = [s for s in pick if "kotlin-stdlib" in store_meta["releases"][s]["release"]] + \
          [s for s in pick if "guava" in store_meta["releases"][s]["release"]]
    for sha in big[:1] + big[-1:]:
        f, u = ladder_client[sha]
        sh = load_shard(jvm, sha)
        n = str(u["release"])
        sites = sorted(s for s, vals in sh["references"].items() if any(n in ns for _, ns in vals))
        r2 = random.Random(f"{SEED}:fraction:{sha}")
        r2.shuffle(sites)
        series = {}
        for k in (1, 10, 100, 1000, 10000, len(sites)):
            if k > len(sites):
                continue
            qs = [{"id": "bind", "op": "bind", "unit": u["key"], "sites": sorted(sites[:k])}]
            series[k] = {mode: measure(f"fraction-{sha[:12]}-{k}", mode, f, qs) for mode in ("whole", "demand")}
            series[k]["equal_answers"] = series[k]["whole"]["answers"] == series[k]["demand"]["answers"]
            print(f"fraction {store_meta['releases'][sha]['release']} k={k}: equal {series[k]['equal_answers']}",
                  flush=True)
        results["fraction"][sha] = {"release": store_meta["releases"][sha], "sites": len(sites), "series": series}

    from . import lazyclasspath
    results["kotlinc"] = lazyclasspath.main([])
    (out_dir / "summary.json").write_text(json.dumps(results, indent=1, sort_keys=True))
    from . import report
    (out_dir / "report.md").write_text(report.render(results, store_meta))
    print(f"results: {common.rel(out_dir)}")
