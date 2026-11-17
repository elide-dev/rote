"""Per-configuration client kits and own-code ground truth (`make build`, parent side).

A **kit** is what a consumer has after a fresh clone with a lockfile: its own
source tree and the inputs 11/interface's client derives from the lockfile and
the consumer's manifests (JVM: the resolved closure's jar identities by
sha256 and `--release`; TypeScript: the lockfile's packages with integrity,
the compiler options; Rust: Cargo's unit graph as 11/interface records it,
with the consumer's own build-script `OUT_DIR` copied in, because 15 runs no
consumer build script). The kit names no dependency file: every path in it is
under the kit or is a producer-published artifact. Experiment 13 computes the
same configuration lock-only; 13 measured the two to agree (15/18, 22/24,
19/30 exact).

**Own-code ground truth** (never shown to the client) comes from
11/interface's ground-truth side over the real dependencies: JVM javac +
RoteIndex over the real jars, TypeScript the compiler API over the real
`node_modules`, Rust 00's rustdoc link-to-definition pages of the own crates.
The `own` queries are the dependency targets the consumer's own code uses
most (config `[queries] own`), answered by every position that names them.
"""

import json
import os
import shutil
from collections import Counter
from pathlib import Path

from . import common, snap

OWNTRUTH = common.BUILD / "owntruth"


def kit_dir(eco, run):
    return common.KITS / eco / run.replace("/", "__")


def _top(counter_by_target, k):
    ranked = sorted(counter_by_target.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
    return ranked[:k]


# ------------------------------------------------------------------ JVM

def jvm_kit(m, run, k):
    ij = m["jvm"]
    project, config = run.split("/")
    tc = ij.toolchain()
    projects = ij.inputs()
    if not any(x["id"] == project for x in projects):
        return jvm_kotlin_kit(m, run, k)
    p = next(x for x in projects if x["id"] == project)
    cfg = ij.load_config(p, config)
    root_dir, files = ij.unpack_consumer(cfg["root"])
    kd = kit_dir("jvm", run)
    if kd.exists():
        shutil.rmtree(kd)
    clone = kd / "clone"
    shutil.copytree(root_dir, clone)
    rel_files = [os.path.relpath(f, root_dir) for f in files]
    common.save_json(kd / "kit.json", {
        "eco": "jvm", "run": run, "jvm": cfg["jvm"],
        "jars": [{"release": j["release"], "sha256": j["sha256"]} for j in cfg["jars"]],
        "files": rel_files,
        # 11/interface's published stub form the client fetches (config [client]).
        "jvm_stub_scheme": common.config().get("client", {}).get("jvm_stub_scheme", "jvm-abi-stub-v1")})
    # Own-code truth: javac + RoteIndex over the real closure jars (11/interface's truth).
    tdir = OWNTRUTH / "jvm" / run.replace("/", "__") / "javac"
    tr = ij.run_javac(tc, [j["file"] for j in cfg["jars"]], files, tdir, root_dir, cfg["jvm"])
    jar_release = {os.path.realpath(j["file"]): j["release"] for j in cfg["jars"]}
    occ, _ = ij.targets(tdir / "index.json", jar_release)
    releases = {j["release"] for j in cfg["jars"]}
    by_t = {}
    for (f, line, col, ln), ts in occ.items():
        for t in ts:
            if t[0] in releases:
                by_t.setdefault(tuple(t), Counter())[f"{os.path.relpath(f, root_dir) if os.path.isabs(f) else f}:{line}:{col}:{ln}"] += 1
    own = [{"id": f"o{i}", "op": "own", "target": list(t), "truth": dict(c)}
           for i, (t, c) in enumerate(_top(by_t, k))]
    return own, {"truth_javac_cpu_s": tr["cpu_s"], "truth_javac_wall_s": tr["wall_s"],
                 "own_files": len(files), "dependency_targets": len(by_t)}


def jvm_kotlin_kit(m, run, k):
    """A Kotlin consumer: own sources (Kotlin and Java) and 11/interface's kotlinc truth."""
    ij, ik = m["jvm"], m["jvm_kotlin"]
    project, config = run.split("/")
    tc = ij.toolchain()
    _, kotlin = ij.corpus()
    p = next(x for x in kotlin if x["id"] == project)
    cfg = ik.load_config(p, config)
    if cfg["own"] is None or cfg["own_class_entries"] == 0:
        raise SystemExit(f"{run}: the own unit is not a JVM compilation unit")
    root_dir, kt, java = ik.unpack_own(cfg["own"]["sources"])
    kd = kit_dir("jvm", run)
    if kd.exists():
        shutil.rmtree(kd)
    clone = kd / "clone"
    shutil.copytree(root_dir, clone)
    common.save_json(kd / "kit.json", {
        "eco": "jvm", "language": "kotlin", "run": run, "jvm": cfg["jvm"],
        "jars": [{"release": j["release"], "sha256": j["sha256"]} for j in cfg["jars"]],
        "kotlin_files": [os.path.relpath(f, root_dir) for f in kt],
        "java_files": [os.path.relpath(f, root_dir) for f in java]})
    # Own-code truth: kotlinc + RoteKotlinIndex over the real closure jars (11/interface's truth).
    tdir = OWNTRUTH / "jvm" / run.replace("/", "__") / "kotlinc"
    tr = ik.run_kotlinc(tc, [j["file"] for j in cfg["jars"]], root_dir, kt, java, tdir, cfg["jvm"])
    jar_release = {os.path.realpath(j["file"]): j["release"] for j in cfg["jars"]}
    occ, _ = ij.targets(tdir / "kindex.json", jar_release)
    releases = {j["release"] for j in cfg["jars"]}
    by_t = {}
    for (f, line, col, ln), ts in occ.items():
        for t in ts:
            if t[0] in releases:
                by_t.setdefault(tuple(t), Counter())[f"{f}:{line}:{col}:{ln}"] += 1
    own = [{"id": f"o{i}", "op": "own", "target": list(t), "truth": dict(c)}
           for i, (t, c) in enumerate(_top(by_t, k))]
    return own, {"language": "kotlin", "truth_kotlinc_cpu_s": tr["cpu_s"], "truth_kotlinc_wall_s": tr["wall_s"],
                 "own_files": len(kt) + len(java), "dependency_targets": len(by_t)}


# ------------------------------------------------------------------ TypeScript

def ts_kit(m, run, k):
    its, src, prod = m["ts"], m["ts_sources"], m["ts_producer"]
    pid, cid = run.split("/")
    config = next(c for c in src.project00(pid)["config"] if c["id"] == cid)
    packages = prod.install_packages(pid)
    manifest = prod.load_manifest()
    kd = kit_dir("ts", run)
    if kd.exists():
        shutil.rmtree(kd)
    base = src.SOURCES / pid
    clone = kd / "clone"
    shutil.copytree(base, clone)
    own = src.own_files(pid)
    req = its.request(pid, config, "client", packages, Path("OUT"), manifest, "full")
    req["root"] = "CLONE"
    req["own"] = [os.path.relpath(f, base) for f in own]
    req["artifacts_digest_checked_by"] = "indexer.cjs (sha256 per artifact)"
    common.save_json(kd / "kit.json", {"eco": "ts", "run": run, "typescript": config["typescript"],
                                       "options": config["options"], "request": req,
                                       "own_dir": (base / ".own-dir").read_text().strip()})
    # Own-code truth: the compiler API over the real node_modules (11/interface's truth).
    n = its.node()
    tdir = OWNTRUTH / "ts" / run.replace("/", "__")
    tdir.mkdir(parents=True, exist_ok=True)
    treq = its.request(pid, config, "truth", packages, tdir / "truth.json")
    truth = its.run_index(n, treq, tdir, "truth", False)
    by_t = {}
    for f, line, col, ln, t in truth["refs"]:
        if its.kind_of(t) == "dependency":
            by_t.setdefault(t, Counter())[f"{os.path.relpath(f, base) if os.path.isabs(f) else f}:{line}:{col}:{ln}"] += 1
    (tdir / "truth.json").unlink(missing_ok=True)
    out = [{"id": f"o{i}", "op": "own", "target": t, "truth": dict(c)}
           for i, (t, c) in enumerate(_top(by_t, k))]
    return out, {"truth_cpu_s": truth["process"]["cpu_s"], "truth_wall_s": truth["process"]["wall_s"],
                 "own_files": len(own), "dependency_targets": len(by_t),
                 "baseline_dependency_files": truth["files"]["dependency"],
                 "baseline_dependency_bytes_read": truth["reads"]["dependency_bytes"]}


# ------------------------------------------------------------------ Rust

def _jsonable(x):
    if isinstance(x, Path):
        return str(x)
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [_jsonable(v) for v in x]
    return x


def rust_plan_for_kit(pl, clone, outdirs, ir=None):
    """The parts of 11/interface's plan its client_project() reads, re-rooted on the kit."""
    proj = str(pl["project_dir"])
    graph = {}
    for k, c in pl["graph"].items():
        c = dict(c)
        if c["kind"] == "private":
            c["src_path"] = str(clone / os.path.relpath(c["src_path"], proj))
        else:
            c["src_path"] = None    # a registry crate's source is never the client's (stubs replace it)
        graph["\x1f".join(k)] = c
    own = []
    for o in pl["own"]:
        # 11/interface's own-env filter (drops Cargo's and the harness's variables),
        # then the two paths re-rooted on the kit.
        env = {k: v for k, v in o["env"].items()
               if not (k in ir.AMBIENT or k in ir.OWN_ENV_DROP or k.startswith(("ROTE00_", "RUSTC_", "LC_", "DYLD_")))}
        src_out = env.get("OUT_DIR")
        if src_out in outdirs:
            # OUT_DIR and build-script rustc-env values that point inside it.
            env = {k: (outdirs[src_out] + v[len(src_out):] if isinstance(v, str) and v.startswith(src_out) else v)
                   for k, v in env.items()}
        if "CARGO_MANIFEST_DIR" in env:
            env["CARGO_MANIFEST_DIR"] = str(clone)
        own.append({"crate": o["crate"], "env": env, "cfgs": o["cfgs"]})
    return {"project": pl["project"], "config": pl["config"], "target": pl["target"],
            "project_dir": str(clone), "graph": graph, "own": own,
            "target_cfgs": pl["target_cfgs"]}


def rust_kit(m, run, k):
    rp, rt = m["rust_plan"], m["rust_truth"]
    project, config = run.split("/")
    pl = rp.plan(project, config)
    kd = kit_dir("rust", run)
    if kd.exists():
        shutil.rmtree(kd)
    clone = kd / "clone"
    shutil.copytree(pl["project_dir"], clone, symlinks=False,
                    ignore=shutil.ignore_patterns("target", "target-*", ".git"))
    # The consumer's own build-script outputs (15 runs no build script; 11/interface
    # copies 00's OUT_DIR likewise). Charged as not measured.
    outdirs, copied = {}, 0
    for i, o in enumerate(pl["own"]):
        src = o["env"].get("OUT_DIR")
        if not src:
            continue
        dst = kd / "own-out" / f"{o['crate']}_{i}"
        if os.path.isdir(src):
            shutil.copytree(src, dst)
            copied += 1
        else:
            dst.mkdir(parents=True)   # 00 deleted this target dir; the client gets an empty OUT_DIR
        outdirs[src] = str(dst)
    # The producer's published profile records (which profile covers the consumer's
    # target and features), looked up here because they sit in 00's producer tree.
    profiles = {}
    for c in pl["graph"].values():
        if c["kind"] == "registry":
            ch = rp.choose_profile(c["release"], pl["target"], c["features"])
            profiles[c["release"]] = None if ch is None else {k: v for k, v in ch.items() if k != "path"}
    common.save_json(kd / "kit.json", {"eco": "rust", "run": run, "profiles": profiles,
                                       "plan": _jsonable(rust_plan_for_kit(pl, clone, outdirs, m["rust"]))})
    # Own-code truth: 00's rustdoc link-to-definition pages of the own crates,
    # classified like 11/interface's compare() (dependency targets only;
    # pages of generated own code are left out, as there).
    crate_releases = {}
    for c in pl["graph"].values():
        if c["kind"] == "registry":
            crate_releases.setdefault(c["crate"], set()).add(c["release"])
    by_t = {}
    for o in pl["own"]:
        src_dir = os.path.dirname(o["src_rel"])
        refs, _ = rt.references(o["html"])
        for rel, line, col, ln, href in refs:
            cls, release, url = rt.classify_target(href, pl["artifacts"], crate_releases)
            if cls != "dependency":
                continue
            file_rel = os.path.normpath(os.path.join(src_dir, rel))
            if file_rel.startswith("..") or not (Path(pl["project_dir"]) / file_rel).is_file():
                continue
            by_t.setdefault(f"{release}|{url}", Counter())[f"{file_rel}:{line}:{col}:{ln}"] += 1
    own = [{"id": f"o{i}", "op": "own", "target": t, "truth": dict(c)}
           for i, (t, c) in enumerate(_top(by_t, k))]
    return own, {"own_crates": [o["crate"] for o in pl["own"]], "dependency_targets": len(by_t),
                 "own_outdirs_copied": copied}


KIT = {"jvm": jvm_kit, "ts": ts_kit, "rust": rust_kit}


def build(cfg, ecos, runs_by_eco, log=print):
    m = snap.iface_modules()
    for eco in ecos:
        out = {}
        for run in runs_by_eco[eco]:
            own, info = KIT[eco](m, run, cfg["queries"]["own"])
            out[run] = {"own": own, "info": info}
            log(f"  kit {eco} {run}: {len(own)} own queries ({info.get('dependency_targets')} own "
                f"dependency targets)")
        common.zsave(OWNTRUTH / f"{eco}.json.zst", out)


def load_own(eco):
    return common.zload(OWNTRUTH / f"{eco}.json.zst")
