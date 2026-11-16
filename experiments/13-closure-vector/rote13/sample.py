"""Real public lockfiles (corpus/lockfiles-v1.toml): fetch (`build`, network) and analysis (`run`, offline).

Hosts, all HTTPS, `build` only: static.crates.io (.crate files, verified
against the sparse-index cksum pinned in the corpus), index.crates.io (sparse
index files for every package the sample's Cargo.lock files name: registry
metadata, the same rows Cargo fetches), raw.githubusercontent.com (npm and
Gradle lockfiles at pinned commits, verified by sha256). Nothing else.

Analysis per ecosystem:
  Rust   lock-only establishment (host target, default features) from the
         .crate's own Cargo.toml and Cargo.lock with release rows from the
         fetched index. Per-release manifest facts (lib name, proc-macro,
         build script) are known for releases 00 unpacked; for the rest they
         are inferred (counted): lib name from the package name, proc-macro
         when the name looks like a derive/macro crate and it depends on
         proc-macro2/syn/quote, build script when it has build-dependencies
         or `links`. Build-script outputs are not looked up (the node
         condition carries `build_outputs: null` for every sample node).
  npm    the lock graph (00's closure walk over the roots policy; each
         release keyed with its resolved lock edges). No producer tables
         exist for these releases, so the type-import program graph used for
         00's corpus is not available.
  Gradle releases only: a gradle.lockfile records no edges or checksums
         (one repository also commits verification metadata), so a node is
         a release and node sharing equals release sharing.
Store misses: releases with no facts in the store (12's paged store over
00's producer backfill), counted separately from sharing.
"""

import hashlib
import io
import json
import os
import tarfile
import tomllib
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import cargo, closure, common, evaluate, npm, rust_inputs, store12

HOSTS = ("static.crates.io", "index.crates.io", "raw.githubusercontent.com")
UA = "rote-experiments-sample/1"
FETCH_WORKERS = 6


def corpus():
    return tomllib.loads(common.SAMPLE_CORPUS.read_text())


def _get(url):
    host = url.split("/")[2]
    if host not in HOSTS:
        raise SystemExit(f"host {host} is not allowlisted")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def _fetch_verified(url, path, sha):
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
        return 0
    data = _get(url)
    got = hashlib.sha256(data).hexdigest()
    if got != sha:
        raise SystemExit(f"sha256 mismatch for {url}: {got} != {sha}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return len(data)


def index_url(name):
    n = name.lower()
    if len(n) <= 2:
        p = f"{len(n)}/{n}"
    elif len(n) == 3:
        p = f"3/{n[0]}/{n}"
    else:
        p = f"{n[:2]}/{n[2:4]}/{n}"
    return f"https://index.crates.io/{p}"


def fetch(log=print):
    c = corpus()
    base = common.SAMPLE
    jobs = []
    for e in c.get("rust", []):
        jobs.append((f"https://static.crates.io/crates/{e['name']}/{e['name']}-{e['version']}.crate",
                     base / "rust" / f"{e['name']}-{e['version']}.crate", e["cksum"]))
    for kind in ("npm", "gradle"):
        for e in c.get(kind, []):
            owner = e["repo"].replace("/", "__")
            jobs.append((f"https://raw.githubusercontent.com/{e['repo']}/{e['commit']}/{e['path']}",
                         base / kind / owner / os.path.basename(e["path"]), e["sha256"]))
            for p, s in ((e.get("tsconfig_path"), e.get("tsconfig_sha256")),
                         (e.get("verification_path"), e.get("verification_sha256"))):
                if p and s:
                    jobs.append((f"https://raw.githubusercontent.com/{e['repo']}/{e['commit']}/{p}",
                                 base / kind / owner / os.path.basename(p), s))
    with ThreadPoolExecutor(FETCH_WORKERS) as ex:
        got = sum(ex.map(lambda j: _fetch_verified(*j), jobs))
    log(f"sample: {len(jobs)} pinned files verified ({got} bytes downloaded this build)")
    # Sparse index files for every package the Rust sample locks name (not pinned:
    # the index is append-only for existing versions; the rows used are recorded).
    names = set()
    for e in c.get("rust", []):
        lock, _ = crate_files(base / "rust" / f"{e['name']}-{e['version']}.crate", e)
        _, pkgs = cargo.parse_lock(lock)
        names |= {n for (n, _), p in pkgs.items() if p["source"] == cargo.CRATES_IO}
    idx = base / "index"
    idx.mkdir(parents=True, exist_ok=True)
    todo = sorted(n for n in names if not (idx / n.lower()).is_file())

    def one(n):
        data = _get(index_url(n))
        (idx / n.lower()).write_bytes(data)
        return len(data)
    with ThreadPoolExecutor(FETCH_WORKERS) as ex:
        nb = sum(ex.map(one, todo))
    log(f"sample: {len(names)} index files ({len(todo)} fetched, {nb} bytes)")
    common.save_json(base / "index-digests.json",
                     {n: common.sha((idx / n.lower()).read_bytes()) for n in sorted(names)})
    return {"pinned_files": len(jobs), "index_files": len(names), "index_fetched": len(todo),
            "bytes": got + nb}


def crate_files(path, e):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != e["cksum"]:
        raise SystemExit(f"{path.name}: checksum mismatch")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        pre = f"{e['name']}-{e['version']}/"
        lock = t.extractfile(pre + "Cargo.lock").read().decode()
        man = t.extractfile(pre + "Cargo.toml").read().decode()
    return lock, man


# ------------------------------------------------------------------ analysis

MACRO_DEPS = {"proc-macro2", "syn", "quote"}


def sample_release_rows(names, known):
    """Release rows from the fetched index; manifest facts from 00 when known, else inferred."""
    rows, inferred = {}, 0
    for n in sorted(names):
        f = common.SAMPLE / "index" / n.lower()
        if not f.is_file():
            continue
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            rid = f"{row['name']}@{row['vers']}"
            if rid in known and not known[rid].get("unknown"):
                rows[rid] = known[rid]
                continue
            deps = {d["name"] for d in row.get("deps") or ()}
            nm = row["name"].replace("_", "-")
            macro = (nm.endswith(("-derive", "-macros", "-macro", "-impl", "-codegen-macros"))
                     and bool(deps & MACRO_DEPS))
            has_build = bool(row.get("links")) or any(d.get("kind") == "build" for d in row.get("deps") or ())
            facts = {"lib_name": row["name"].replace("-", "_"), "proc_macro": macro,
                     "build_script": has_build, "links": row.get("links"), "unknown": True}
            rows[rid] = cargo.index_row_to_release(row, facts)
            inferred += 1
    return rows


def analyze(log=print):
    c = corpus()
    out = {}
    warm = corpus_nodes()
    # Rust
    known = common.zload(common.TABLES / "rust" / "releases.json.zst")
    cfgs = rust_inputs.load_tables()["cfgs"]
    store_rel = {k.split("/")[3] for k in store12.Store("rust").objects}
    locks, names, parsed = [], set(), []
    for e in c.get("rust", []):
        lock, man = crate_files(common.SAMPLE / "rust" / f"{e['name']}-{e['version']}.crate", e)
        _, pkgs = cargo.parse_lock(lock)
        names |= {n for (n, _), p in pkgs.items() if p["source"] == cargo.CRATES_IO}
        parsed.append((e, lock, man))
    rows = sample_release_rows(names, known)
    fails, inferred_units, units_total = [], 0, 0
    for e, lock, man in parsed:
        client = {"lock": lock, "manifest": man, "target": cargo.HOST, "features": [],
                  "no_default_features": False}
        try:
            cfg = cargo.establish(client, {"releases": rows, "cfgs": cfgs, "build_outputs": {}})
        except (cargo.Unresolvable, ValueError, KeyError) as ex:
            fails.append({"crate": f"{e['name']}@{e['version']}", "error": str(ex)[:200]})
            continue
        for u in cfg["units"]:
            u["build_outputs"] = None
            units_total += 1
            inferred_units += bool(u.get("unknown_manifest"))
        g = closure.rust_graph(cfg)
        keys, _ = closure.node_keys(g)
        rels = {n["release"] for n in g["nodes"].values()}
        locks.append({"id": e["name"], "project": e["name"],
                      "lock_key": closure.lock_key("rust", lock.encode(), {"target": cargo.HOST}),
                      "keys": set(keys.values()), "releases": rels,
                      "store_hits": len(rels & store_rel)})
    out["rust"] = summarize(locks, {"lock_only_failures": fails,
                                    "units": units_total, "units_with_inferred_manifest": inferred_units},
                            warm["rust"])
    log(f"sample rust: {len(locks)} locks established, {len(fails)} failed")
    # npm
    lockfile = npm._lockfile_mod()
    policy = tomllib.loads((common.EXP00 / "ts" / "corpus" / "projects-v1.toml").read_text())["roots"]
    ts_rel = {k.split("/")[4].replace("%2f", "/") for k in store12.Store("ts").objects}
    locks = []
    for e in c.get("npm", []):
        p = common.SAMPLE / "npm" / e["repo"].replace("/", "__") / "package-lock.json"
        lk = json.loads(p.read_text())
        g = closure.lock_graph_npm(lk, lockfile, policy)
        keys, cyc = closure.node_keys(g)
        rels = {n["release"] for n in g["nodes"].values()}
        locks.append({"id": e["repo"], "project": e["repo"],
                      "lock_key": closure.lock_key("ts", p.read_bytes(), {}),
                      "keys": set(keys.values()), "releases": rels,
                      "store_hits": len(rels & ts_rel), "cyclic": cyc})
    out["npm"] = summarize(locks, {"cyclic_components_total": sum(x["cyclic"] for x in locks)},
                           warm["npm"])
    log(f"sample npm: {len(locks)} locks")
    # Gradle
    jtab = common.zload(common.TABLES / "jvm" / "releases.json.zst")
    from . import jvm  # noqa: PLC0415
    locks = []
    for e in c.get("gradle", []):
        p = common.SAMPLE / "gradle" / e["repo"].replace("/", "__") / os.path.basename(e["path"])
        coords = set(jvm.parse_gradle_lock(p.read_text()))
        locks.append({"id": e["repo"], "project": e["repo"],
                      "lock_key": closure.lock_key("jvm", p.read_bytes(), {}),
                      "keys": {closure._h("release", r) for r in coords}, "releases": coords,
                      "store_hits": len(coords & set(jtab))})
    out["gradle"] = summarize(locks, {"note": "releases only: gradle.lockfile has no edges"},
                              warm["gradle"])
    log(f"sample gradle: {len(locks)} locks")
    return out


def summarize(locks, extra, warm=None):
    s = evaluate.sharing(locks) if locks else {}
    if warm is not None:
        fr = [len(x["keys"] & warm) / max(1, len(x["keys"])) for x in locks]
        s["node_hit_vs_corpus_cache"] = {"median": common.median(fr), "max": max(fr) if fr else None,
                                         "corpus_nodes": len(warm)}
    rels = [x["releases"] for x in locks]
    hits = sum(x["store_hits"] for x in locks)
    total = sum(len(r) for r in rels)
    s["store_hit_fraction"] = hits / total if total else None
    s["store_hit_fraction_per_lock_median"] = common.median(
        [x["store_hits"] / max(1, len(x["releases"])) for x in locks])
    s.update(extra)
    return s


def corpus_nodes(log=print):
    """Node keys of 00's corpus locks under the sample's keying (cache warmed by the corpus)."""
    from . import build, jvm  # noqa: PLC0415
    out = {"rust": set(), "npm": set(), "gradle": set()}
    for cdir in build.clients("rust"):
        cfg = json.loads((build.CONFIGS / "rust" / f"{cdir.name}.json").read_text())
        if cfg["target"] != cargo.HOST:
            continue
        for u in cfg["units"]:
            u["build_outputs"] = None
        keys, _ = closure.node_keys(closure.rust_graph(cfg))
        out["rust"] |= set(keys.values())
    lockfile = npm._lockfile_mod()
    policy = tomllib.loads((common.EXP00 / "ts" / "corpus" / "projects-v1.toml").read_text())["roots"]
    seen = set()
    for cdir in build.clients("ts"):
        p = cdir / "package-lock.json"
        if p.read_bytes() in seen:
            continue
        seen.add(p.read_bytes())
        keys, _ = closure.node_keys(closure.lock_graph_npm(json.loads(p.read_text()), lockfile, policy))
        out["npm"] |= set(keys.values())
    for cdir in build.clients("jvm"):
        p = cdir / "gradle.lockfile"
        if p.is_file():
            out["gradle"] |= {closure._h("release", r) for r in jvm.parse_gradle_lock(p.read_text())}
    return out
