"""Producer-backfill store, producer side ("cargo-producer-v1"; evaluation-v2).

A registry-side producer extracts facts for every crate release, once per
producer profile, without seeing any consumer. This module simulates one for
every release in the corpus closures.

`plan` (make build; network: index.crates.io, static.crates.io):
  * inventory: every registry package that some corpus configuration
    documents (doc-mode library units of `cargo doc --unit-graph`);
  * the sparse-index file of every inventory crate (publish times, checksums,
    features, and the version list used for the ecosystem-scale estimate);
  * per release R and feature mode, a synthetic root package whose only
    dependency is `R = "=<version>"` with that mode's features, resolved by
    `cargo generate-lockfile --publish-time <R's pubtime>` (Cargo's own
    resolver: the newest semver-compatible, non-yanked version of every
    dependency published at or before R), then `cargo fetch` for the
    producer targets. Cargo checks every .crate against the index checksum.

`run` (make run; offline): for every release, feature mode and target, a cold
`cargo doc -p R --no-deps` of the planned root through the same wrappers as
the consumers (build scripts run on the producer), then facts for R's unit,
named by release identity, and the manifest a client checks applicability
against. Failures are recorded, never dropped.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from concurrent.futures import ProcessPoolExecutor, as_completed
from compression import zstd
from dataclasses import dataclass

from . import extract, facts as factsmod, fetch, keys, manifest, paths, toolchain

SCHEME = "cargo-producer-v1"
POLICY = "publish-time-max-v1"
ROOT_NAME = "rote-producer-root"
INDEX_URL = "https://index.crates.io/{path}"
PRODUCER = paths.BUILD / "producer"
INDEX = PRODUCER / "index"
PLANS = PRODUCER / "plans"
RUNS = PRODUCER / "runs"
FACTS = PRODUCER / "facts"
PLAN = PRODUCER / "plan.json"


def contract():
    return manifest.load_evaluation(manifest.EVALUATION_V2)["producer"]


def profiles(spec=None):
    """[(profile id, feature mode, target)] in contract order."""
    spec = spec or contract()
    return [(f"{mode}-{target}", mode, target) for mode in spec["feature_modes"]
            for target in spec["targets"]]


def release_id(name, version):
    return f"{name}@{version}"


# ---------------------------------------------------------------- index

def index_path(name):
    """Sparse-index path of a crate name (cargo's layout)."""
    n = name.lower()
    if len(n) <= 2:
        return f"{len(n)}/{n}"
    if len(n) == 3:
        return f"3/{n[0]}/{n}"
    return f"{n[:2]}/{n[2:4]}/{n}"


def index_entries(name):
    """Every version entry of `name` from the stored sparse-index file."""
    path = INDEX / f"{name.lower()}.json"
    with path.open() as handle:
        return [json.loads(line) for line in handle if line.strip()]


def fetch_index(name):
    path = INDEX / f"{name.lower()}.json"
    if path.is_file():
        return path
    request = urllib.request.Request(INDEX_URL.format(path=index_path(name)),
                                     headers={"User-Agent": fetch.USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
    INDEX.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.rename(path)
    return path


def all_features(entry):
    """`--all-features` for a dependency: explicit features plus implicit ones.

    An optional dependency gets an implicit feature of its (renamed) name
    unless some feature refers to it as `dep:<name>`.
    """
    explicit = {**entry.get("features", {}), **entry.get("features2", {})}
    named = {v[len("dep:"):] for vals in explicit.values() for v in vals if v.startswith("dep:")}
    implicit = {d["name"] for d in entry.get("deps", ())
                if d.get("optional") and d["name"] not in named}
    return sorted(set(explicit) | implicit)


# ---------------------------------------------------------------- plans

def root_manifest(name, version, mode, features):
    """Synthetic root: one dependency on exactly R, with the mode's features."""
    feats = "" if mode == "default" else \
        ", features = [" + ", ".join(json.dumps(f) for f in features) + "]"
    return (f'[package]\nname = "{ROOT_NAME}"\nversion = "0.0.0"\nedition = "2021"\n'
            f'publish = false\n\n[lib]\npath = "lib.rs"\n\n[dependencies]\n'
            f'{json.dumps(name)} = {{ version = "={version}"{feats} }}\n\n[workspace]\n')


def lock_rows(lock_path):
    """Registry packages of a lockfile as sorted (name, version, checksum) rows."""
    with open(lock_path, "rb") as handle:
        lock = tomllib.load(handle)
    return sorted([p["name"], p["version"], p.get("checksum")] for p in lock.get("package", ())
                  if p.get("source", "").startswith("registry+"))


def producer_key(release, cksum, profile_id, mode, target, features, publish_time, rows,
                 rustc):
    """Digest naming one producer run's whole context (cargo-producer-v1)."""
    return keys._digest({"scheme": SCHEME, "release": release, "checksum": cksum,
                         "profile": {"id": profile_id, "features": mode,
                                     "feature_list": features, "target": target},
                         "policy": POLICY, "publish_time": publish_time,
                         "toolchain": rustc, "lock": rows})


def inventory(tc, corpus):
    """Releases documented by some configuration, and the lockfiles' other packages."""
    docs, locked = {}, set()
    for project, config in corpus.runs():
        src = paths.PROJECTS / project.id
        out = subprocess.run([tc.cargo, "-Zunstable-options", "doc", "--locked", "--offline",
                              "--unit-graph", *config.cargo_args()], cwd=src,
                             env=extract._base_env(tc), capture_output=True, text=True)
        if out.returncode:
            raise SystemExit(f"{project.id}/{config.id}: unit graph failed\n{out.stderr}")
        for u in json.loads(out.stdout)["units"]:
            kind, name, version = pkg_of(u["pkg_id"])
            if u["mode"] == "doc" and kind == "registry":
                docs.setdefault(release_id(name, version), set()).add(f"{project.id}/{config.id}")
        for name, version in keys.lock_checksums(str(src)):
            locked.add(release_id(name, version))
    return docs, sorted(locked - set(docs))


def pkg_of(pkg_id):
    source, _, nv = pkg_id.partition("#")
    name, _, version = nv.rpartition("@")
    return ("registry" if source.startswith("registry+") else "other", name, version)


def plan_release(tc, rid, spec):
    """Index entry, then one publish-time lockfile per feature mode, fetched."""
    name, _, version = rid.rpartition("@")
    entry = next((e for e in index_entries(name) if e["vers"] == version), None)
    rec = {"release": rid, "name": name, "version": version, "modes": {}}
    if entry is None:
        rec["status"] = "failed: version not in the sparse index"
        return rec
    rec.update(cksum=entry["cksum"], pubtime=entry.get("pubtime"), yanked=entry["yanked"])
    if not rec["pubtime"]:
        rec["status"] = "failed: no publish time in the sparse index"
        return rec
    rec["status"] = "ok"
    env = extract._base_env(tc)
    for mode in spec["feature_modes"]:
        features = [] if mode == "default" else all_features(entry)
        d = PLANS / rid / mode
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        (d / "Cargo.toml").write_text(root_manifest(name, version, mode, features))
        (d / "lib.rs").write_text("")
        m = {"features": features}
        gen = subprocess.run([tc.cargo, "-Zunstable-options", "generate-lockfile",
                              "--publish-time", rec["pubtime"]], cwd=d, env=env,
                             capture_output=True, text=True)
        (d / "plan.log").write_text(gen.stderr)
        if gen.returncode:
            # The index records whether a version is yanked, not when. Cargo
            # never selects a yanked version afresh, so a backfill cannot
            # reproduce a publish-time resolution once a needed version (or R
            # itself) was yanked later.
            m["status"] = "failed: resolution (yanked since publish)" \
                if "is yanked" in gen.stderr else "failed: resolution"
            m["error"] = gen.stderr.strip().splitlines()[-6:]
        else:
            targets = [a for t in spec["targets"] for a in ("--target", t)]
            got = subprocess.run([tc.cargo, "fetch", "--locked", *targets], cwd=d, env=env,
                                 capture_output=True, text=True)
            with (d / "plan.log").open("a") as log:
                log.write(got.stderr)
            if got.returncode:
                m["status"] = "failed: fetch"
                m["error"] = got.stderr.strip().splitlines()[-6:]
            else:
                rows = lock_rows(d / "Cargo.lock")
                mine = [r for r in rows if r[0] == name and r[1] == version]
                if len(mine) != 1 or mine[0][2] != entry["cksum"]:
                    m["status"] = "failed: release checksum differs from the index"
                else:
                    m["status"] = "ok"
                    m["lock"] = rows
        rec["modes"][mode] = m
    return rec


def plan_main():
    """make build: inventory, index files, per-release publish-time plans."""
    tc = toolchain.require()
    corpus = manifest.load_corpus()
    spec = contract()
    docs, lock_only = inventory(tc, corpus)
    print(f"producer plan: {len(docs)} documented releases, {len(lock_only)} lock-only",
          flush=True)
    names = sorted({rid.rpartition("@")[0] for rid in docs})
    for i, name in enumerate(names):
        fetch_index(name)
    previous = json.loads(PLAN.read_text()) if PLAN.is_file() else {}
    releases = {}
    for i, rid in enumerate(sorted(docs)):
        old = previous.get("releases", {}).get(rid)
        if old and all((PLANS / rid / m / "Cargo.lock").is_file()
                       or not v["status"] == "ok" for m, v in old["modes"].items()) \
                and set(old["modes"]) == set(spec["feature_modes"]) \
                and old.get("policy") == POLICY:
            releases[rid] = old
            continue
        rec = plan_release(tc, rid, spec)
        rec["policy"] = POLICY
        rec["consumers"] = sorted(docs[rid])
        releases[rid] = rec
        print(f"producer plan {i + 1}/{len(docs)} {rid}: " +
              ", ".join(f"{m} {v['status']}" for m, v in rec["modes"].items()), flush=True)
    PLAN.write_text(json.dumps({"scheme": SCHEME, "policy": POLICY,
                                "profiles": profiles(spec), "releases": releases,
                                "lock_only": lock_only}, indent=1, sort_keys=True))


# ---------------------------------------------------------------- production

@dataclass(frozen=True)
class _Project:
    id: str


_TC = None


def _toolchain():
    global _TC
    if _TC is None:
        _TC = toolchain.require()
    return _TC


def run_dir(rid, profile_id):
    return RUNS / rid / profile_id


def facts_dir(rid, profile_id):
    return FACTS / rid / profile_id


def produce_one(rid, rec, profile_id, mode, target, jobs):
    """One cold producer run of release `rid` under one profile."""
    tc = _toolchain()
    shims = {t: paths.BUILD / "shims" / f"{t}-wrapper" for t in ("rustc", "rustdoc")}
    rdir = run_dir(rid, profile_id)
    shutil.rmtree(rdir, ignore_errors=True)
    rdir.mkdir(parents=True)
    plan = rec["modes"].get(mode, {})
    record = {"scheme": SCHEME, "release": rid, "profile": profile_id, "mode": mode,
              "target": target, "policy": POLICY, "publish_time": rec.get("pubtime"),
              "checksum": rec.get("cksum"), "features": plan.get("features"),
              "toolchain": tc.identity(), "cpu_count": os.cpu_count()}
    if rec["status"] != "ok" or plan.get("status") != "ok":
        record["status"] = "failed"
        record["reason"] = rec["status"] if rec["status"] != "ok" else plan.get("status")
        write_manifest(record, None)  # a refusal is published too
        (rdir / "run.json").write_text(json.dumps(record, indent=1))
        return record
    work = rdir / "work"
    work.mkdir()
    for f in ("Cargo.toml", "lib.rs", "Cargo.lock"):
        shutil.copyfile(PLANS / rid / mode / f, work / f)
    record["producer_key"] = producer_key(rid, rec["cksum"], profile_id, mode, target,
                                          plan["features"], rec["pubtime"], plan["lock"],
                                          tc.rustc_vv)
    record["target_cfgs"] = extract.target_cfgs(tc, sorted({target, extract.HOST}))
    config = manifest.Config(profile_id, target, (), False)
    name, _, version = rid.rpartition("@")
    record["rustdoc"] = extract.run_rustdoc(tc, shims, _Project(f"producer:{rid}"), config, rdir,
                                            src=work,
                                            doc_args=["-p", f"{name}@{version}", "--lib", "--no-deps",
                                                      "-j", str(jobs)])
    record["unit_graph"] = record["rustdoc"].pop("planning")
    ok = record["rustdoc"]["exit"] == 0
    record["status"] = "ok" if ok else "failed"
    if not ok:
        log = (rdir / "cargo-doc.log").read_text(errors="replace").strip().splitlines()
        record["reason"] = "failed: build"
        record["error"] = [l for l in log if l.startswith("error")][:4] or log[-4:]
    (rdir / "run.json").write_text(json.dumps(record, indent=1))
    try:
        summary = factsmod.extract_run_dir(rdir, work, f"producer:{rid}", profile_id, target,
                                           facts_dir(rid, profile_id))
    except (Exception, SystemExit) as exc:
        summary = {"units": []}
        record["facts_error"] = f"{type(exc).__name__}: {exc}"
    mine = [u for u in summary["units"] if u["tool"] == "rustdoc"
            and u["package"].get("kind") == "registry"
            and release_id(u["package"]["name"], u["package"]["version"]) == rid]
    unit = mine[0] if len(mine) == 1 else None
    if ok and (unit is None or not unit.get("release_facts")):
        record["status"] = "failed"
        record["reason"] = "failed: no facts for the release unit"
    write_manifest(record, unit)
    (rdir / "run.json").write_text(json.dumps(record, indent=1))
    # Rendered source pages are parsed into references already; the raw
    # rustdoc JSON stays (compressed) for audit.
    shutil.rmtree(rdir / "rustdoc-html", ignore_errors=True)
    return record


def write_manifest(record, unit):
    """What a producer publishes next to the facts for a client's applicability check."""
    m = {"scheme": SCHEME, "release": record["release"], "profile": record["profile"],
         "status": record["status"], "producer_key": record.get("producer_key"),
         "policy": POLICY, "publish_time": record["publish_time"]}
    if unit is not None and record["status"] == "ok":
        m.update(exact_key=unit["key"], projected_key=unit["projected_key"],
                 facts_digest=unit["release_digest"],
                 facts_zst_bytes=unit["release_zst_bytes"])
    out = facts_dir(record["release"], record["profile"])
    out.mkdir(parents=True, exist_ok=True)
    blob = factsmod.canonical_bytes(m)
    (out / "manifest.json.zst").write_bytes(zstd.compress(blob, level=19))
    record["manifest_zst_bytes"] = (out / "manifest.json.zst").stat().st_size


def produce_main(only=None):
    """make run: every planned release under every producer profile, cold."""
    if not PLAN.is_file():
        raise SystemExit("producer plan missing: run `make build` first")
    plan = json.loads(PLAN.read_text())
    if plan.get("policy") != POLICY:
        raise SystemExit("producer plan was made under another policy; rerun `make build`")
    tc = toolchain.require()
    extract._shims(tc)
    workers = int(os.environ.get("ROTE_PRODUCE_WORKERS", "6"))
    jobs = int(os.environ.get("ROTE_PRODUCE_JOBS", "3"))
    resume = os.environ.get("ROTE_RESUME") == "1"  # development only (make RESUME=1)
    tasks = [(rid, rec, pid, mode, target) for rid, rec in sorted(plan["releases"].items())
             for pid, mode, target in profiles()
             if (not only or rid in only or rid.partition("@")[0] in only)
             and not (resume and (run_dir(rid, pid) / "run.json").is_file()
                      and (facts_dir(rid, pid) / "manifest.json.zst").is_file())]
    done = 0
    counts = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(produce_one, *t, jobs): t for t in tasks}
        for future in as_completed(futures):
            rid, _, pid, _, _ = futures[future]
            try:
                status = future.result()["status"]
            except Exception as exc:  # recorded as failed, never dropped
                status = "failed"
                rdir = run_dir(rid, pid)
                rdir.mkdir(parents=True, exist_ok=True)
                (rdir / "run.json").write_text(json.dumps(
                    {"scheme": SCHEME, "release": rid, "profile": pid, "status": "failed",
                     "reason": f"failed: harness error {type(exc).__name__}: {exc}"}))
            counts[status] = counts.get(status, 0) + 1
            done += 1
            if done % 50 == 0 or done == len(tasks):
                print(f"produce {done}/{len(tasks)}: {counts}", flush=True)
