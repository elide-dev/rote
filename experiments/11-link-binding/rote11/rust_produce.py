"""Round 2, Rust: producer-side feature-delta extraction (registry work, offline).

For every inventory release with observable features (the feature vocabulary
of rust.vocabulary, intersected with the release's declared features), and
for both producer targets, the producer documents R again under:

  none-<T>        no default features;
  default+<f>-<T> default features plus one feature f not already in default;
  none+<f>-<T>    no default features plus one feature f.

It reuses experiment 00's producer inputs and machinery read-only: the
publish-time `all` lockfile of R (00's `producer/plans/<R>/all/Cargo.lock`,
pruned by cargo to the profile's features, versions unchanged), 00's rustc and
rustdoc wrapper shims and `rote00.facts.extract_run_dir` for fact derivation,
so facts have exactly 00's form. Cargo runs with its own CARGO_HOME under
build/ whose registry index, crate cache and unpacked sources are symlinks to
00's (read only; no crate needs unpacking). The target directory persists per
(release, target), so dependencies compile once per group, not per profile.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

from . import common, rust

EXP00 = common.EXP00
PRODUCE = rust.OUT / "produce"
TARGETS = ("aarch64-apple-darwin", "x86_64-unknown-linux-gnu")
MAX_FEATURES = 40  # per release and base; larger feature sets are counted, not produced
FEATURE = 'feature="'


def _rote00():
    if str(EXP00) not in sys.path:
        sys.path.insert(0, str(EXP00))
    from rote00 import extract, facts, fetch, toolchain  # noqa: F401
    return extract, facts, fetch, toolchain


def cargo_home():
    home = rust.OUT / "cargo-home"
    reg = home / "registry"
    reg.mkdir(parents=True, exist_ok=True)
    for d in ("index", "cache", "src"):
        link = reg / d
        if not link.is_symlink():
            link.symlink_to(EXP00 / "build" / "cargo-home" / "registry" / d)
    return home


def profiles_for(rid, rec):
    """[(pid, base, feature)] this release gets, and the features left out by the cap."""
    name, version = rust.split_release(rid)
    vocab = set(rust.vocabulary(name, version) or ())
    allf = set((rec["modes"].get("all") or {}).get("features") or ())
    default = set()
    up = EXP00 / "build" / "producer" / "facts" / rid / f"default-{TARGETS[0]}" / "units.json"
    if up.is_file():
        for r in json.loads(up.read_text())["units"]:
            if r["tool"] == "rustdoc" and r.get("release_identity") == rid:
                default = {c[len(FEATURE):-1] for c in r["material"]["cfgs"]
                           if c.startswith(FEATURE)}
    feats = sorted(vocab & allf)
    # Profile directories are named by feature; on a case-insensitive filesystem
    # two features differing only in case would share one, so both are left out.
    lower = {}
    for f in feats:
        lower.setdefault(f.lower(), []).append(f)
    clash = {f for fs in lower.values() if len(fs) > 1 for f in fs}
    feats = [f for f in feats if f not in clash]
    out, capped = [], len(clash)
    for base in ("none", "default"):
        cand = [f for f in feats if base == "none" or f not in default]
        if len(cand) > MAX_FEATURES:
            capped += len(cand)
            cand = []
        out.append((base, None))
        out += [(base, f) for f in cand]
    out = [(b, f) for b, f in out if not (b == "default" and f is None)]  # 00 has default
    if not feats:
        out = [("none", None)]
    return out, capped


def manifest(name, version, base, feature):
    extra = "" if base == "default" else ", default-features = false"
    feats = f", features = [{json.dumps(feature)}]" if feature else ""
    return (f'[package]\nname = "rote-producer-root"\nversion = "0.0.0"\nedition = "2021"\n'
            f'publish = false\n\n[lib]\npath = "lib.rs"\n\n[dependencies]\n'
            f'{json.dumps(name)} = {{ version = "={version}"{extra}{feats} }}\n\n[workspace]\n')


def pid_of(base, feature, target):
    return f"{base}{'+' + feature if feature else ''}-{target}"


def produce_group(rid, rec, target, jobs):
    """Every profile of one (release, target), sharing one target directory."""
    try:
        os.nice(5)
    except OSError:
        pass
    extract, factsmod, fetch, toolchain = _rote00()
    tc = toolchain.require()
    name, version = rust.split_release(rid)
    lock = EXP00 / "build" / "producer" / "plans" / rid / "all" / "Cargo.lock"
    profiles, capped = profiles_for(rid, rec)
    gdir = PRODUCE / "runs" / rid / target
    tdir = gdir / "target-doc"
    shutil.rmtree(gdir, ignore_errors=True)
    gdir.mkdir(parents=True)
    home = cargo_home()
    shims = {t: EXP00 / "build" / "shims" / f"{t}-wrapper" for t in ("rustc", "rustdoc")}
    base_env = {k: v for k, v in fetch.cargo_env().items()}
    base_env.update({"CARGO_HOME": str(home), "RUSTUP_TOOLCHAIN": tc.name, "RUSTC": tc.rustc,
                     "CARGO_TERM_COLOR": "never", "CARGO_INCREMENTAL": "0"})
    sysroot = subprocess.run([tc.rustc, "--print", "sysroot"], capture_output=True, text=True,
                             check=True).stdout.strip()
    results = []
    tcfg = extract.target_cfgs(tc, sorted({target, extract.HOST}))
    for base, feature in profiles:
        pid = pid_of(base, feature, target)
        rdir = gdir / pid
        work = rdir / "work"
        work.mkdir(parents=True)
        (work / "Cargo.toml").write_text(manifest(name, version, base, feature))
        (work / "lib.rs").write_text("")
        rec_out = {"release": rid, "profile": pid, "target": target, "status": "failed"}
        if not lock.is_file():
            rec_out["reason"] = "no publish-time all-features lockfile in 00's plan"
            results.append(rec_out)
            continue
        shutil.copyfile(lock, work / "Cargo.lock")
        pairs = [(str(tdir), "$TARGET"), (str(rdir), "$RUN"), (str(work), "$PROJECT"),
                 (str(home / "registry" / "src"), "$REGISTRY"),
                 (str(EXP00 / "build" / "cargo-home" / "registry" / "src"), "$REGISTRY"),
                 (str(home), "$CARGO_HOME"), (sysroot, "$SYSROOT")]
        pairs.sort(key=lambda p: len(p[0]), reverse=True)
        # Invocation records are shared by the group: a dependency compiled for an
        # earlier profile is fresh now and is not invoked again, but its record
        # (matched by artifact path, which embeds the feature hash) still names it.
        logs = gdir / "invocations"
        logs.mkdir(exist_ok=True)
        (rdir / "invocations").symlink_to(logs)
        doc_out, refs_out = rdir / "rustdoc-json", rdir / "rustdoc-html"
        for d in (doc_out, refs_out):
            d.mkdir(parents=True)
        env = dict(base_env)
        env.update({"CARGO_TARGET_DIR": str(tdir), "RUSTC_WRAPPER": str(shims["rustc"]),
                    "RUSTDOC": str(shims["rustdoc"]), "ROTE00_LOG": str(logs),
                    "ROTE00_DOC_OUT": str(doc_out), "ROTE00_REFS_OUT": str(refs_out),
                    "ROTE00_REAL_RUSTDOC": tc.rustdoc, "ROTE00_NORMALIZE": json.dumps(pairs)})
        t0 = time.perf_counter()
        with open(rdir / "cargo-doc.log", "wb") as log:
            # Not --locked: cargo prunes the all-features lockfile to this
            # profile's packages; the versions it keeps are checked below.
            child = subprocess.Popen([tc.cargo, "doc", "--offline", "-p",
                                      f"{name}@{version}", "--lib", "--no-deps", "-j", str(jobs),
                                      "--target", target], cwd=work, env=env, stdout=log,
                                     stderr=subprocess.STDOUT)
            _, status, usage = os.wait4(child.pid, 0)
        rec_out.update({"exit": os.waitstatus_to_exitcode(status), "cpu_s": usage.ru_utime +
                        usage.ru_stime, "wall_s": time.perf_counter() - t0})
        old = {(p[0], p[1]) for p in _lock_rows(lock)}
        new = {(p[0], p[1]) for p in _lock_rows(work / "Cargo.lock")}
        if not new <= old:
            rec_out["exit"] = -1
            rec_out["reason_detail"] = sorted(new - old)[:5]
        for raw in doc_out.rglob("*.json"):
            raw.with_suffix(".json.zst").write_bytes(
                __import__("compression.zstd").zstd.compress(raw.read_bytes(), level=9))
            raw.unlink()
        env_deps = {}
        for dep_info in tdir.rglob("*.d"):
            if dep_info.is_file():
                lines = [l[len("# env-dep:"):] for l in
                         dep_info.read_text(errors="replace").splitlines()
                         if l.startswith("# env-dep:")]
                if lines:
                    env_deps[str(dep_info)] = lines
        (rdir / "env-deps.json").write_text(json.dumps(env_deps, indent=1, sort_keys=True))
        run = {"scheme": "rote11-feature-delta-v1", "release": rid, "profile": pid,
               "target": target, "toolchain": tc.identity(), "target_cfgs": tcfg,
               "rustdoc": {"exit": rec_out["exit"], "wall_s": rec_out["wall_s"],
                           "user_s": usage.ru_utime, "sys_s": usage.ru_stime,
                           "maxrss_bytes": usage.ru_maxrss, "base_env": env}}
        (rdir / "run.json").write_text(json.dumps(run, indent=1))
        if rec_out["exit"] != 0:
            rec_out["reason"] = "cargo doc failed" if rec_out["exit"] != -1 else \
                "pruned lockfile left the publish-time versions"
            results.append(rec_out)
            continue
        try:
            summary = factsmod.extract_run_dir(rdir, work, f"producer:{rid}", pid, target,
                                               PRODUCE / "facts" / rid / pid)
        except (Exception, SystemExit) as exc:
            rec_out["reason"] = f"facts: {type(exc).__name__}: {exc}"[:300]
            results.append(rec_out)
            continue
        mine = [u for u in summary["units"] if u["tool"] == "rustdoc"
                and u.get("release_identity") == rid and u.get("release_facts")]
        if len(mine) == 1:
            rec_out["status"] = "ok"
            run["status"] = "ok"
            (rdir / "run.json").write_text(json.dumps(run, indent=1))
            dest = PRODUCE / "facts" / rid / pid
            shutil.copyfile(rdir / "run.json", dest / "run.json")
            for raw in doc_out.rglob("*.json.zst"):
                (dest / "rustdoc-json").mkdir(exist_ok=True)
                shutil.copyfile(raw, dest / "rustdoc-json" / raw.name)
        else:
            rec_out["reason"] = "no facts for the release unit"
        results.append(rec_out)
        shutil.rmtree(refs_out, ignore_errors=True)
    shutil.rmtree(gdir, ignore_errors=True)
    return rid, target, results, capped


def _lock_rows(path):
    import tomllib
    with open(path, "rb") as h:
        return [(p["name"], p["version"]) for p in tomllib.load(h).get("package", ())]


def produce(workers, jobs=2, log=print, only=None):
    plan = json.loads((EXP00 / "build" / "producer" / "plan.json").read_text())
    tasks = []
    for rid, rec in sorted(plan["releases"].items()):
        if rec.get("status") != "ok" or (only and rid not in only):
            continue
        for target in TARGETS:
            done = PRODUCE / "groups" / f"{rid}__{target}.json"
            if done.is_file():
                continue
            tasks.append((rid, rec, target))
    (PRODUCE / "groups").mkdir(parents=True, exist_ok=True)
    cargo_home()
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(produce_group, rid, rec, t, jobs) for rid, rec, t in tasks]
        for i, fut in enumerate(as_completed(futs), 1):
            rid, target, results, capped = fut.result()
            (PRODUCE / "groups" / f"{rid}__{target}.json").write_text(
                json.dumps({"results": results, "capped": capped}))
            if i % 20 == 0 or i == len(futs):
                log(f"rust feature deltas {i}/{len(futs)} groups, {time.time() - t0:.0f} s")
    return summary()


def summary():
    ok = failed = capped = 0
    cpu = 0.0
    reasons = {}
    for f in sorted((PRODUCE / "groups").glob("*.json")):
        d = json.loads(f.read_text())
        capped += d["capped"]
        for r in d["results"]:
            cpu += r.get("cpu_s") or 0.0
            if r["status"] == "ok":
                ok += 1
            else:
                failed += 1
                k = (r.get("reason") or "?")[:60]
                reasons[k] = reasons.get(k, 0) + 1
    return {"delta_profiles_ok": ok, "delta_profiles_failed": failed,
            "delta_failure_reasons": reasons, "features_capped": capped,
            "delta_cargo_cpu_s": cpu}
