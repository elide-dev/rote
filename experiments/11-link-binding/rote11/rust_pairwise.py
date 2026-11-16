"""Round 3, Rust: pairwise binding tables (registry work, offline).

A table is keyed (release R, producer profile P, dependency D, D's witness class):
R is documented again under P with D's version pinned to another version D'
(`cargo update --precise` on P's lockfile; cargo may move D's own dependencies
too, and the table records the resulting closure). Facts are extracted with
experiment 00's wrappers and `extract_run_dir`, exactly as for P, and the table
is published as one more profile of R in R's condition class
(`pw~<D>@<D'>~<P>`), with its own interface slice. The binder needs no new
rule: a table is a profile whose closure differs from the consumer's in fewer
crates, and every remaining change is checked as for any profile.

Versions of D collapse to one table when their node digests over the
producer's slice keys for D are equal (`witness class`): the binder then binds
a consumer whose D is any member of the class through the table's own slice.
"""

import json
import os
import shutil
import subprocess
import time
import tomllib

from . import common, rust, rust_slices

OUT = rust.OUT / "pairwise"
FACTS = OUT / "facts"
RUNS = OUT / "runs"


def tid_of(pid, dname, dver):
    return f"pw~{dname}@{dver}~{pid}"


def parse_tid(tid):
    """(base profile, dependency name, version) of a table id; None for other profiles."""
    if not tid.startswith("pw~"):
        return None
    _, dep, pid = tid.split("~", 2)
    name, _, ver = dep.rpartition("@")
    return pid, name, ver


def _lock_rows(path):
    with open(path, "rb") as h:
        return {(p["name"], p["version"]) for p in tomllib.load(h).get("package", ())}


def produce_table(rid, pid, dname, dprod, dver, jobs=2):
    """Document R under profile pid with D = dname pinned from dprod to dver."""
    try:
        os.nice(5)
    except OSError:
        pass
    from . import rust_produce
    extract, factsmod, fetch, toolchain = rust_produce._rote00()
    tc = toolchain.require()
    tid = tid_of(pid, dname, dver)
    dest = FACTS / rid / tid
    status = dest / "table.json"
    if status.is_file():
        return json.loads(status.read_text())
    name, version = rust.split_release(rid)
    base, feat, target = rust.parse_pid(pid)
    rec = {"release": rid, "profile": pid, "table": tid, "dependency": dname,
           "from": dprod, "to": dver, "status": "failed", "cpu_s": 0.0}
    inp = rust_slices.profile_inputs(rid, pid)
    if inp is None:
        rec["reason"] = "no manifest/lockfile for the profile"
        return _done(dest, rec)
    manifest, lock, locked = inp
    gdir = RUNS / rid / target
    rdir = gdir / tid
    work = rdir / "work"
    shutil.rmtree(rdir, ignore_errors=True)
    work.mkdir(parents=True)
    (work / "Cargo.toml").write_text(manifest)
    (work / "lib.rs").write_text("")
    shutil.copyfile(lock, work / "Cargo.lock")
    tdir = gdir / "target-doc"
    home = rust.OUT / "home"
    env0 = rust_slices.tool_env(tc, home, tdir)
    t0 = time.perf_counter()
    up = subprocess.run([tc.cargo, "update", "--offline", "-p", f"{dname}@{dprod}",
                         "--precise", dver], cwd=work, env=env0, capture_output=True, text=True)
    if up.returncode != 0:
        rec["reason"] = "cargo update --precise failed"
        rec["detail"] = up.stderr.strip().splitlines()[-1:] if up.stderr else []
        return _done(dest, rec)
    before, after = _lock_rows(lock), _lock_rows(work / "Cargo.lock")
    rec["lock_added"] = sorted("@".join(x) for x in after - before)
    rec["lock_removed"] = sorted("@".join(x) for x in before - after)
    if (dname, dver) not in after:
        rec["reason"] = "pinned version not in the resolved lockfile"
        return _done(dest, rec)
    sysroot = subprocess.run([tc.rustc, "--print", "sysroot"], capture_output=True, text=True,
                             check=True).stdout.strip()
    home_c = rust_slices.rust_cargo_home()
    pairs = [(str(tdir), "$TARGET"), (str(rdir), "$RUN"), (str(work), "$PROJECT"),
             (str(home_c / "registry" / "src"), "$REGISTRY"),
             (str(common.EXP00 / "build" / "cargo-home" / "registry" / "src"), "$REGISTRY"),
             (str(home_c), "$CARGO_HOME"), (sysroot, "$SYSROOT")]
    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    # Invocation records are shared per (release, target), as in rust_produce: a
    # dependency compiled by an earlier table run is fresh and not invoked again,
    # but its record must still attribute the artifact rustdoc links to.
    logs = gdir / "invocations"
    logs.mkdir(exist_ok=True)
    (rdir / "invocations").symlink_to(logs)
    doc_out, refs_out = rdir / "rustdoc-json", rdir / "rustdoc-html"
    doc_out.mkdir()
    refs_out.mkdir()
    shims = {t: common.EXP00 / "build" / "shims" / f"{t}-wrapper" for t in ("rustc", "rustdoc")}
    env = dict(env0)
    env.update({"RUSTC_WRAPPER": str(shims["rustc"]), "RUSTDOC": str(shims["rustdoc"]),
                "ROTE00_LOG": str(logs), "ROTE00_DOC_OUT": str(doc_out),
                "ROTE00_REFS_OUT": str(refs_out), "ROTE00_REAL_RUSTDOC": tc.rustdoc,
                "ROTE00_NORMALIZE": json.dumps(pairs)})
    with open(rdir / "cargo-doc.log", "wb") as log:
        child = subprocess.Popen([tc.cargo, "doc", "--offline", "--locked", "-p",
                                  f"{name}@{version}", "--lib", "--no-deps", "-j", str(jobs),
                                  "--target", target], cwd=work, env=env, stdout=log,
                                 stderr=subprocess.STDOUT)
        _, st, usage = os.wait4(child.pid, 0)
    rec.update({"exit": os.waitstatus_to_exitcode(st),
                "cpu_s": usage.ru_utime + usage.ru_stime, "wall_s": time.perf_counter() - t0})
    if rec["exit"] != 0:
        rec["reason"] = "cargo doc failed"
        return _done(dest, rec)
    from compression import zstd
    for raw in doc_out.rglob("*.json"):
        raw.with_suffix(".json.zst").write_bytes(zstd.compress(raw.read_bytes(), level=9))
        raw.unlink()
    (rdir / "env-deps.json").write_text("{}")
    run = {"scheme": "rote11-pairwise-v1", "release": rid, "profile": tid, "target": target,
           "toolchain": tc.identity(), "target_cfgs": extract.target_cfgs(
               tc, sorted({target, extract.HOST})),
           "rustdoc": {"exit": rec["exit"], "wall_s": rec["wall_s"], "user_s": usage.ru_utime,
                       "sys_s": usage.ru_stime, "maxrss_bytes": usage.ru_maxrss,
                       "base_env": env}}
    (rdir / "run.json").write_text(json.dumps(run, indent=1))
    try:
        t1 = time.process_time()
        summary = factsmod.extract_run_dir(rdir, work, f"producer:{rid}", tid, target, dest)
        rec["extract_cpu_s"] = time.process_time() - t1
    except (Exception, SystemExit) as exc:
        rec["reason"] = f"facts: {type(exc).__name__}: {exc}"[:300]
        return _done(dest, rec)
    mine = [u for u in summary["units"] if u["tool"] == "rustdoc"
            and u.get("release_identity") == rid and u.get("release_facts")]
    if len(mine) != 1:
        rec["reason"] = "no facts for the release unit"
        return _done(dest, rec)
    facts = common.zload(dest / mine[0]["release_facts"])
    if "unproduced:" in common.canonical(facts):
        rec["reason"] = "a linked dependency artifact is not attributed to a unit"
        return _done(dest, rec)
    run["status"] = "ok"
    (dest / "run.json").write_text(json.dumps(run, indent=1))
    (dest / "rustdoc-json").mkdir(exist_ok=True)
    for raw in doc_out.rglob("*.json.zst"):
        shutil.copyfile(raw, dest / "rustdoc-json" / raw.name)
    shutil.copyfile(work / "Cargo.lock", dest / "Cargo.lock")
    (dest / "Cargo.toml").write_text(manifest)
    rec["status"] = "ok"
    shutil.rmtree(rdir, ignore_errors=True)
    return _done(dest, rec)


def _done(dest, rec):
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "table.json").write_text(json.dumps(rec, indent=1, sort_keys=True))
    return rec


def demand(clients):
    """Tables the corpus needs, grouped by witness class.

    From a binding with slices: every class-mode unit with a remaining effective
    change D (not a proc macro, a version change within the slot) asks for
    (R, P, D, D's witness class). Members of one class share a table."""
    from . import rust_graph
    groups, reasons, units_multi = {}, {}, 0
    for f in clients:
        b = rust.Binder(common.zload(f))
        for r in b.units():
            res = b.bind_unit(r)
            ex = res.get("extra") or {}
            eff = ex.get("effective_after_witness") or []
            if not eff or ex.get("mode") != "class":
                continue
            if len(eff) > 1:
                units_multi += 1
            pid = ex["pids"][0]
            shard = b.shard(res["release"])
            prof = shard["profiles"][pid]
            cslots = rust.closure_slots(b.rows, r["key"], b.rustc, b.vocab)
            sl = b.slices(res["release"]).get(pid) or {}
            for s in eff:
                c, p = cslots.get(s), prof["closure"].get(s)
                if c is None or p is None:
                    reasons["dependency absent on one side"] = reasons.get(
                        "dependency absent on one side", 0) + 1
                    continue
                if c[2] or p[2]:
                    reasons["proc-macro"] = reasons.get("proc-macro", 0) + 1
                    continue
                if c[0] == p[0]:
                    reasons["same release, other class (features)"] = reasons.get(
                        "same release, other class (features)", 0) + 1
                    continue
                dname, dprod = rust.split_release(p[0])
                dver = rust.split_release(c[0])[1]
                wclass = c[0]
                keys = (sl.get("crates") or {}).get(c[3])
                done, cpid, _ = b._dep_status(c[0], c[1])
                if keys and cpid:
                    wclass = rust_graph.slice_digest(
                        keys[1], lambda k: b.own_digest(c[0], cpid, k))
                g = groups.setdefault((res["release"], pid, dname, dprod, wclass), set())
                g.add(dver)
    return groups, reasons, units_multi


def summary():
    ok = failed = 0
    cpu = 0.0
    reasons, sizes = {}, 0
    for f in sorted(FACTS.glob("*/*/table.json")):
        d = json.loads(f.read_text())
        cpu += (d.get("cpu_s") or 0) + (d.get("extract_cpu_s") or 0)
        if d["status"] == "ok":
            ok += 1
            sizes += sum(p.stat().st_size for p in f.parent.rglob("*") if p.is_file())
        else:
            failed += 1
            k = (d.get("reason") or "?")[:60]
            reasons[k] = reasons.get(k, 0) + 1
    return {"pairwise_tables_built": ok, "pairwise_tables_failed": failed,
            "pairwise_failure_reasons": reasons, "pairwise_cpu_s": round(cpu, 1),
            "pairwise_store_bytes": sizes}
