"""`make build`, registry / cache side: tables, clients, ground truth, closure manifests.

Everything here is a function of public data (00's registry metadata and
producer outputs, 11's shards, 12's pages) plus each consumer's lock, so any
party could run it. The client-side measurements (`run`) only read the
client's own files, the published tables and the manifests built here.
"""

import glob
import hashlib
import json
import os
import time
from compression import zstd

from . import cargo, closure, common, jvm, manifest, npm, rust_inputs, store12

MANIFESTS = common.BUILD / "manifests"
RELEASES = common.BUILD / "releases"
CONFIGS = common.BUILD / "configs"


# ------------------------------------------------------------------ establishment (shared by build and run)

def load_tables(eco):
    return {"rust": rust_inputs.load_tables, "jvm": jvm.load_tables, "ts": npm.load_tables}[eco]()


def load_client(eco, cdir):
    if eco == "rust":
        req = json.loads((cdir / "request.json").read_text())
        return {"lock": (cdir / "Cargo.lock").read_text(),
                "manifest": (cdir / "Cargo.toml").read_text(), **req}
    return (jvm if eco == "jvm" else npm).load_client(cdir)


def establish(eco, client, tables, lockfile=None):
    if eco == "rust":
        return cargo.establish(client, tables)
    if eco == "jvm":
        return jvm.establish(client, tables)
    return npm.establish(client, tables, lockfile)


def lock_bytes(eco, client):
    if eco == "rust":
        return client["lock"].encode()
    if eco == "jvm":
        return "".join(client["files"][f] for f in sorted(client["files"])).encode()
    return client["files"]["package-lock.json"].encode()


def request_of(eco, client):
    if eco == "rust":
        return {k: client[k] for k in ("target", "features", "no_default_features")}
    return client["request"]


def clients(eco):
    return sorted(p for p in (common.CLIENTS / eco).iterdir() if p.is_dir())


def run_id(cid):
    return cid.replace("__", "/", 1)


# ------------------------------------------------------------------ 12's captured bindings

def jvm_variant_paths(store):
    """relpath -> release coordinates, and release -> [(release N, iface, refs)] (00's JVM producer)."""
    prod = json.loads((common.EXP00 / "jvm" / "build" / "producer" / "facts" / "producer.json").read_text())
    by_file = {os.path.basename(r): r for r in store.objects}
    rel_of, variants = {}, {}
    for r in prod["releases"]:
        for v in r.get("variants") or ():
            iface, refs = by_file.get(v.get("iface") or ""), by_file.get(v.get("refs") or "")
            for x in (iface, refs):
                if x:
                    rel_of[x] = r["release"]
            variants.setdefault(r["release"], []).append((v.get("release"), iface, refs))
    return rel_of, variants


def release_of(eco, rel, jvm_rel):
    parts = rel.split("/")
    if eco == "rust":
        return parts[3]
    if eco == "ts":
        return parts[4].replace("%2f", "/")
    return jvm_rel.get(rel)


def captured_scopes(eco, workload, jvm_rel):
    """run -> release -> part -> {relpath} over every captured query's scope."""
    out = {}
    for q in workload["queries"]:
        for _, rel in q["scope"]:
            if not rel:
                continue
            part = "main" if eco != "jvm" else ("iface" if rel.endswith(".iface.json.zst") else "refs")
            r = release_of(eco, rel, jvm_rel)
            out.setdefault(q["run"], {}).setdefault(r, {}).setdefault(part, set()).add(rel)
    return out


def rule(eco, store, jvm_variants, cfg):
    """12's binding rule for instances no captured query touched."""
    by_release = {}
    if eco == "rust":
        for rel in store.objects:
            p = rel.split("/")
            by_release.setdefault(p[3], []).append((p[4], rel))

    def rust_rule(n):
        plat = n["condition"]["platform"]
        cands = sorted(by_release.get(n["release"], []),
                       key=lambda x: (not x[0].startswith("default"), x[0]))
        cands = [r for prof, r in cands if prof.endswith(plat)]
        return {"main": cands[0]} if cands else {}

    def ts_rule(n):
        name, _, ver = n["release"].rpartition("@")
        rel = f"ts/build/producer/out/{name.replace('/', '%2f')}@{ver}/{cfg['profile']}.json.zst"
        return {"main": rel} if rel in store.objects else {}

    def jvm_rule(n):
        vs = jvm_variants.get(n["release"]) or []
        at = [v for v in vs if v[0] == n["condition"]["release"]] or vs
        out = {}
        for _, iface, refs in at:
            if iface and "iface" not in out:
                out["iface"] = iface
            if refs and "refs" not in out:
                out["refs"] = refs
        return out

    return {"rust": rust_rule, "ts": ts_rule, "jvm": jvm_rule}[eco]


# ------------------------------------------------------------------ link rows and references to 11

def shard11_digests(eco, releases):
    out = {}
    base = common.EXP11 / "build" / eco / "shards"
    for r in releases:
        if eco == "rust":
            f = base / f"{r}.json.zst"
        elif eco == "ts":
            f = base / f"{r.replace('/', '%2f')}.json.zst"
        else:
            continue
        if f.is_file():
            out[r] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def jvm_link_rows(cfg):
    """Per jar: class names (11's published interface tables), and 11's shard digest."""
    rows = {}
    for u in cfg["units"]:
        if u["kind"] != "registry":
            continue
        f = common.EXP11 / "build" / "jvm" / "shards" / f"{u['sha']}.json.zst"
        if not f.is_file():
            continue
        data = f.read_bytes()
        sh = json.loads(zstd.decompress(data))
        cls = sorted({c for v in (sh.get("iface") or {}).values() for c in (v.get("classes") or {})})
        rows[u.get("identity") or u["coords"]] = {"classes": cls,
                                                  "shard11": hashlib.sha256(data).hexdigest()}
    return rows


def jvm_pairwise(cfg):
    shas = {u["sha"] for u in cfg["units"]}
    out = []
    for f in sorted(glob.glob(str(common.EXP11 / "build" / "jvm" / "pairwise" / "*.json.zst"))):
        name = os.path.basename(f)[:-len(".json.zst")]
        r, _, d = name.partition("-r")
        d = d.partition("-")[2]
        if r in shas and d in shas:
            out.append(name)
    return out


def merge_key_11(cid):
    f = common.EXP11 / "build" / "ts" / "clients" / f"{cid}.json.zst"
    return common.zload(f).get("merge_key") if f.is_file() else None


# ------------------------------------------------------------------ main

def build(only, log=print):
    out = {}
    store12.require(only)
    for eco in only:
        t0, c0 = time.time(), time.process_time()
        mod = {"rust": rust_inputs, "jvm": jvm, "ts": npm}[eco]
        mod.require()
        st = {"tables": mod.build_tables(log=log), "clients": mod.build_clients_and_truth(log=log)}
        tables = load_tables(eco)
        lockfile = npm._lockfile_mod() if eco == "ts" else None
        store = store12.Store(eco)
        workload = common.zload(common.EXP12 / "build" / "workload" / f"{eco}.json.zst")
        jvm_rel, jvm_vars = jvm_variant_paths(store) if eco == "jvm" else ({}, {})
        scopes = captured_scopes(eco, workload, jvm_rel)
        runs_with_queries = {q["run"] for q in workload["queries"]}
        rows = []
        for cdir in clients(eco):
            cid = cdir.name
            client = load_client(eco, cdir)
            cfg = establish(eco, client, tables, lockfile)
            common.save_json(CONFIGS / eco / f"{cid}.json", cfg)
            graph = closure.graph_of(eco, cfg)
            objects, source = manifest.bind_objects(eco, graph, scopes.get(run_id(cid), {}),
                                                    rule(eco, store, jvm_vars, cfg))
            lk = closure.lock_key(eco, lock_bytes(eco, client), request_of(eco, client))
            links, link_rows = {}, {}
            releases = sorted({n["release"] for n in graph["nodes"].values()})
            if eco == "jvm":
                link_rows = jvm_link_rows(cfg)
                links["pairwise"] = jvm_pairwise(cfg)
            elif eco == "ts":
                links = {"merge_key": cfg["merge_key"], "env": cfg["env"],
                         "merge_table": (cfg["merge_key"] if (common.EXP11 / "build" / "ts" / "merge" /
                                                              f"{cfg['merge_key']}.json.zst").is_file()
                                         else None)}
            s11 = shard11_digests(eco, releases)
            for r, d in s11.items():
                link_rows.setdefault(r, {})["shard11"] = d
            blob, name_pages, stats, embedded = manifest.build_closure_manifest(
                eco, cid, graph, objects, store, lk, links, link_rows)
            d = MANIFESTS / eco
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{cid}.r13c").write_bytes(blob)
            (d / f"{cid}.names").write_bytes(b"".join(name_pages))
            common.save_json(d / f"{cid}.names.json", [len(p) for p in name_pages])
            rd = RELEASES / eco
            rd.mkdir(parents=True, exist_ok=True)
            for dg, data in embedded.items():
                p = rd / f"{dg}.r13r"
                # Rewrite when the content changed: the digest names 12's object, whose
                # manifest changes when 00's facts do (2026-12-04: declaration end positions).
                if not p.exists() or p.read_bytes() != data:
                    p.write_bytes(data)
            stats.update({"config": cid, "binding": source, "lock_key": lk,
                          "has_queries": run_id(cid) in runs_with_queries,
                          "merge_key_equals_11": (cfg["merge_key"] == merge_key_11(cid))
                          if eco == "ts" else None,
                          "shard11_refs": len(s11) + sum(1 for r in link_rows.values()
                                                         if r.get("shard11") and eco == "jvm")})
            rows.append(stats)
            log(f"manifest {eco} {cid}: {stats['instances']} instances, "
                f"{stats['manifest_bytes'] / 1024:.0f} KiB (+{stats['name_bytes'] / 1024:.0f} KiB names), "
                f"binding {source}")
        store.close()
        st["manifests"] = rows
        st["wall_s"] = time.time() - t0
        st["cpu_s"] = time.process_time() - c0
        out[eco] = st
    prev_path = common.BUILD / "build-summary.json"
    prev = json.loads(prev_path.read_text()) if prev_path.is_file() else {}
    prev.update(out)
    common.save_json(prev_path, prev)
    return out
