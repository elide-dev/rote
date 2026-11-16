"""Round 3, Rust: interface slices per (release, producer profile) — registry work, offline.

For a profile of R, the producer documents R's whole dependency closure as raw
rustdoc JSON (the same manifest, lockfile, features and target as the profile;
`cargo doc` without `--no-deps`, real rustdoc, JSON output), builds each
dependency's interface graph (rust_graph.Graph) and closes R's start set over
them (rust_graph.slice_of). The start set is everything R names: reference
targets and items in declarations and exports (from the shard), external ids
and re-exports in R's own raw rustdoc JSON, `use` paths and glob imports in R's
library sources resolved through the module tables, `#[macro_use]` crates.

Published per release (`build/rust/slices/<release>.json.zst`), per profile:
`crates` {crate: [digest, keys]} (the witness), `unwitnessed` crates (a start
item or reached edge the graph does not document, transitively with the
crate's dependencies), `releases` {crate: release} and the run's cost. The
documenting run's graphs are checked against each dependency release's own
graph where that release was produced under the same class (`verify`).

Consumer-side graphs (`build/rust/graphs/<release>.json.zst`, node digests per
profile, from each release's own raw rustdoc JSON) are written by the shard
build (rust.build_release).
"""

import glob
import json
import os
import re
import shutil
import subprocess
import time

from . import common, rust, rust_graph

OUT = rust.OUT
SLICES = OUT / "slices"
GRAPHS = OUT / "graphs"
RUNS = OUT / "slice-runs"
PLANS = common.EXP00 / "build" / "producer" / "plans"
ENV_KEEP = ("PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG", "RUSTUP_HOME")
SLOT_REF = re.compile(r"(?<![A-Za-z0-9_.@~-])([A-Za-z0-9_-]+@~[0-9A-Za-z.+-]+?)\|([^\"|\s,\]}]+)")


def tool_env(tc, home, target_dir, extra=None):
    """Allowlisted environment (README): no credentials, HOME under build/."""
    env = {k: v for k, v in os.environ.items() if k in ENV_KEEP or k.startswith("LC_")}
    env["PATH"] = os.path.dirname(tc.cargo) + os.pathsep + "/usr/bin:/bin:/usr/sbin:/sbin"
    env.update({"HOME": str(home), "CARGO_HOME": str(rust_cargo_home()),
                "RUSTUP_TOOLCHAIN": tc.name, "RUSTC": tc.rustc, "RUSTDOC": tc.rustdoc,
                "CARGO_TARGET_DIR": str(target_dir), "CARGO_INCREMENTAL": "0",
                "CARGO_TERM_COLOR": "never", "CARGO_NET_OFFLINE": "true"})
    env.update(extra or {})
    return env


def rust_cargo_home():
    from . import rust_produce
    return rust_produce.cargo_home()


def read_source(filename, begin, end):
    """Lines begin..end of a source file (macro_rules! definitions; rustdoc elides bodies)."""
    text = rust._read(filename)
    if text is None:
        return None
    lines = text.split("\n")
    return "\n".join(lines[begin[0] - 1:end[0]])


def own_graph(doc):
    return rust_graph.Graph(doc, read_source)


# ------------------------------------------------------------------ start set

def page_path(page):
    it = rust.url_item(page)
    return None if it is None else it[0]


def start_from_text(text, slot_crate, self_slot, out, unresolved):
    """Items a fact value names: `slot|page` and `slot|path|kind` forms."""
    for m in SLOT_REF.finditer(text):
        slot, rest = m[1], m[2]
        if slot == self_slot:
            continue
        crate = slot_crate.get(slot)
        if crate is None:
            unresolved.add(slot)
            continue
        rest = rest.partition("#")[0]
        if rest.startswith("src:"):
            out.add((crate, "src:"))  # a source link names no item: the crate is unwitnessed
            continue
        if rest.endswith(".html"):
            p = page_path(rest)
            if p is None:
                out.add((crate, "src:"))
                continue
            out.add((crate, p))
        else:
            out.add((crate, rest))


def start_set(shard, pid, prof, doc, src_files, extern_crates, graphs):
    """(start items {(crate, path)}, unresolved crates {crate: reason})."""
    self_slot = rust.slot_of(*rust.split_release(shard["release"]))
    slot_crate = {s: e[3] for s, e in prof["closure"].items() if e}
    out, unres_slots, unw = set(), set(), {}
    for part in common.PARTS:
        for vals in shard[part].values():
            for v, ps in vals:
                if pid not in ps:
                    continue
                if part == "references":
                    for t in v:
                        start_from_text(t[1:], slot_crate, self_slot, out, unres_slots)
                else:
                    text = v if isinstance(v, str) else common.canonical(v)
                    start_from_text(text, slot_crate, self_slot, out, unres_slots)
    for s in unres_slots:
        unw[s] = "slot not in the profile's closure"
    if doc is not None:
        g = own_graph(doc)
        for key, (_, edges) in g.nodes.items():
            for e in edges:
                c, _, p = e.partition("\t")
                if c != g.crate:
                    out.add((c, p))
        for names in g.mods.values():
            for ts in names.values():
                for t in ts:
                    c, _, p = t.partition("\t")
                    if c != g.crate and t != "?":
                        out.add((c, p))
    for f in src_files:
        text = rust._read(f) or ""
        uses, aliases, macro_use = rust_graph.scan_uses(text)
        names = dict(extern_crates)
        for a, c in aliases.items():
            if c in names:
                names[a] = names[c]
        for c in macro_use:
            if c in names:
                out.add((names[c], names[c]))
        for segs, is_glob in uses:
            if not segs or segs[0] not in names:
                continue
            crate = names[segs[0]]
            if len(segs) == 1:
                out.add((crate, crate))
                continue
            got = rust_graph.resolve(graphs, crate, segs[1:]) if crate in graphs else None
            if got is None:
                unw.setdefault(crate, "use path not documented: " + "::".join(segs))
                continue
            for t in got:
                c, _, p = t.partition("\t")
                out.add((c, p))
    bad = {c for c, p in out if p == "src:"}
    for c in bad:
        unw.setdefault(c, "source link names no item")
    return {(c, p) for c, p in out if p != "src:"}, unw


# ------------------------------------------------------------------ documenting run

def profile_inputs(rid, pid):
    """(Cargo.toml text, lockfile path, locked) reproducing a profile's build."""
    from . import rust_produce
    name, version = rust.split_release(rid)
    if pid.startswith("pw~"):
        d = rust.PAIRWISE / "facts" / rid / pid
        if (d / "Cargo.toml").is_file() and (d / "Cargo.lock").is_file():
            return (d / "Cargo.toml").read_text(), d / "Cargo.lock", True
        return None
    base, feat, target = rust.parse_pid(pid)
    if feat is None and base in ("default", "all"):
        d = PLANS / rid / base
        if (d / "Cargo.toml").is_file() and (d / "Cargo.lock").is_file():
            return (d / "Cargo.toml").read_text(), d / "Cargo.lock", True
        return None
    lock = PLANS / rid / "all" / "Cargo.lock"
    if not lock.is_file():
        return None
    return rust_produce.manifest(name, version, base, feat), lock, False


def document_closure(rid, pid, closure, tc, jobs=2):
    """Document R's dependency closure for one profile; {crate: Loaded graph}, stats."""
    base, feat, target = rust.parse_pid(pid)
    inp = profile_inputs(rid, pid)
    stats = {"status": "failed"}
    if inp is None:
        stats["reason"] = "no manifest/lockfile for the profile"
        return None, stats
    manifest, lock, locked = inp
    gdir = RUNS / rid / target
    work = gdir / f"work-{pid}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    (work / "Cargo.toml").write_text(manifest)
    (work / "lib.rs").write_text("")
    shutil.copyfile(lock, work / "Cargo.lock")
    tdir = gdir / "target"
    docdir = tdir / target / "doc"
    shutil.rmtree(docdir, ignore_errors=True)
    env = tool_env(tc, OUT / "home", tdir,
                   {"RUSTDOCFLAGS": "-Z unstable-options --output-format json"})
    cmd = [tc.cargo, "doc", "--offline", "--lib", "-j", str(jobs), "--target", target]
    if locked:
        cmd.insert(3, "--locked")
    t0 = time.perf_counter()
    with open(work / "cargo-doc.log", "wb") as log:
        child = subprocess.Popen(cmd, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)
        _, status, usage = os.wait4(child.pid, 0)
    stats.update({"exit": os.waitstatus_to_exitcode(status),
                  "cpu_s": usage.ru_utime + usage.ru_stime, "wall_s": time.perf_counter() - t0})
    if stats["exit"] != 0:
        stats["reason"] = "cargo doc failed"
        return None, stats
    import tomllib
    with open(work / "Cargo.lock", "rb") as h:
        locked_rows = {(p["name"], p["version"]) for p in tomllib.load(h).get("package", ())}
    want = {rust.split_release(e[0]) for e in closure.values() if e}
    if not want <= locked_rows:
        stats["reason"] = "documenting run resolved other versions than the profile"
        stats["missing"] = sorted("@".join(x) for x in want - locked_rows)[:5]
        return None, stats
    by_crate = {}
    for e in closure.values():
        if e:
            by_crate.setdefault(e[3], set()).add(e[0])
    graphs, t1 = {}, time.process_time()
    for f in sorted(docdir.glob("*.json")):
        doc = json.loads(f.read_bytes())
        g = own_graph(doc)
        rels = by_crate.get(g.crate) or set()
        if len(rels) != 1 or doc.get("crate_version") != rust.split_release(next(iter(rels)))[1]:
            continue  # R itself, the root, or a crate name with several versions
        lg = rust_graph.Loaded(g.to_json())
        lg.release = next(iter(rels))
        graphs[g.crate] = lg
    stats["graph_cpu_s"] = time.process_time() - t1
    stats["graphs"] = len(graphs)
    stats["status"] = "ok"
    shutil.rmtree(docdir, ignore_errors=True)
    return graphs, stats


# ------------------------------------------------------------------ per release

def own_digest(rid, pid, key, cache):
    """Node digest of `key` in a release's own published graph under profile pid."""
    if rid not in cache:
        p = GRAPHS / f"{rid}.json.zst"
        cache[rid] = common.zload(p) if p.is_file() else None
    g = cache[rid]
    if g is None:
        return None
    try:
        i = g["pids"].index(pid)
    except ValueError:
        return None
    for d, ps in g["nodes"].get(key, ()):
        if i in ps:
            return d
    return "absent"


def slice_release(rid, pids, jobs=2):
    """Slices for the given profiles of one release (resumable: existing ones kept)."""
    try:
        os.nice(5)
    except OSError:
        pass
    from . import rust_produce
    _, _, _, toolchain = rust_produce._rote00()
    tc = toolchain.require()
    path = SLICES / f"{rid}.json.zst"
    done = common.zload(path) if path.is_file() else {}
    todo = [p for p in pids if p not in done]
    if not todo:
        return rid, {}
    shard = rust.load_shard(rust.SHARDS / f"{rid}.json.zst")
    name, version = rust.split_release(rid)
    src = rust._lib_sources(rust.package_dir(name, version))
    cache, out = {}, {}
    for pid in todo:
        prof = shard["profiles"].get(pid)
        if prof is None:
            continue
        got = rust._profile_inputs(rid, pid)
        rows = got[1] if got else []
        row = got[2] if got else None
        by_key = {r["key"]: r for r in rows}
        externs = {}
        if row:
            for n, k in zip(row.get("extern_names") or (), row.get("externs") or ()):
                r = by_key.get(k)
                if r and r.get("crate"):
                    externs[n] = r["crate"]
        graphs, stats = document_closure(rid, pid, prof["closure"], tc, jobs)
        rec = {"stats": stats}
        if graphs is None:
            out[pid] = rec
            continue
        doc = rust._raw_json(rid, pid)
        start, unw = start_set(shard, pid, prof, doc, src, externs, graphs)
        proc = {e[3] for e in prof["closure"].values() if e and e[2]}
        reached, unw2, reasons = rust_graph.slice_of(start, graphs, unavailable_ok=proc)
        for c, why in reasons.items():
            unw.setdefault(c, why)
        # An unwitnessed crate's items are unknown: so is what they name in its dependencies.
        deps_of = {}
        for r in rows:
            if r.get("crate") and r.get("tool") in ("rustc", "rustdoc"):
                deps_of.setdefault(r["crate"], set()).update(
                    by_key[k]["crate"] for k in r.get("externs") or () if k in by_key)
        frontier = list(unw)
        while frontier:
            c = frontier.pop()
            for d in deps_of.get(c, ()):
                if d not in unw:
                    unw[d] = f"dependency of unwitnessed {c}"
                    frontier.append(d)
        crates = {}
        for c, keys in reached.items():
            if c in unw:
                continue
            g = graphs[c]
            crates[c] = [rust_graph.slice_digest(keys, lambda k: g.nodes[k][0]), keys]
        # Check the documenting run against each dependency's own published graph
        # where that release was produced under the same class.
        ver = {"compared": 0, "differ": 0}
        for slot, e in prof["closure"].items():
            if not e or e[3] not in crates:
                continue
            dsh = rust.SHARDS / f"{e[0]}.json.zst"
            if not dsh.is_file():
                continue
            dprofs = cache.setdefault(("p", e[0]), common.zload(dsh)["profiles"])
            dp = next((p for p, v in sorted(dprofs.items()) if v["class"] == e[1]), None)
            if dp is None:
                continue
            ver["compared"] += 1
            d2 = rust_graph.slice_digest(crates[e[3]][1],
                                         lambda k: own_digest(e[0], dp, k, cache))
            if d2 != crates[e[3]][0]:
                ver["differ"] += 1
        # Toolchain crates the dependencies load (R's own loads are the profile's
        # set less these: a lower bound the binder uses).
        dsys = set()
        for g in graphs.values():
            dsys |= set(g.sysroot or ())
        rec.update({"crates": crates, "unwitnessed": unw, "deps_sysroot": sorted(dsys),
                    "releases": {c: graphs[c].release for c in crates},
                    "start": len(start), "verify": ver})
        out[pid] = rec
    done.update(out)
    common.zsave(path, done)
    return rid, {p: r["stats"] for p, r in out.items()}


def summary():
    runs = ok = 0
    cpu = 0.0
    keys, sizes, crates, unw, ver = [], [], 0, 0, {"compared": 0, "differ": 0}
    for f in sorted(SLICES.glob("*.json.zst")):
        sizes.append(f.stat().st_size)
        for pid, rec in common.zload(f).items():
            runs += 1
            cpu += (rec["stats"].get("cpu_s") or 0) + (rec["stats"].get("graph_cpu_s") or 0)
            if rec["stats"].get("status") != "ok":
                continue
            ok += 1
            for c, (_, ks) in rec["crates"].items():
                crates += 1
                keys.append(len(ks))
            unw += len(rec["unwitnessed"])
            for k in ver:
                ver[k] += rec["verify"][k]
    keys.sort()
    return {"slice_runs": runs, "slice_runs_ok": ok, "slice_cpu_s": round(cpu, 1),
            "slice_files_bytes": sum(sizes), "witness_crates": crates,
            "witness_keys_median": keys[len(keys) // 2] if keys else 0,
            "witness_keys_p95": keys[int(len(keys) * 0.95)] if keys else 0,
            "witness_keys_max": keys[-1] if keys else 0,
            "unwitnessed_crate_entries": unw, "graph_verify": ver}
