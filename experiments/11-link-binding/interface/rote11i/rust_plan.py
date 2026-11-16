"""Experiment 00 inputs for the Rust interface proof (read-only).

Per consumer configuration this assembles what a client may know without any
dependency file: Cargo's unit graph (planning output from Cargo.lock and the
manifests), the consumer's own crates, and, for the comparison only, the
ground-truth rustdoc invocations and the artifact-name -> release map.
"""

import json
import os
import re
from pathlib import Path

from . import paths

EXP00_BUILD = paths.EXP00 / "build"
RUNS = EXP00_BUILD / "runs"
FACTS = EXP00_BUILD / "facts"
PROJECTS = EXP00_BUILD / "projects"
CARGO_HOME = EXP00_BUILD / "cargo-home"
PRODUCER = EXP00_BUILD / "producer"
TOOLCHAIN = "nightly-2026-10-09"


def configs():
    """(project, config) pairs 00 built (rustdoc exit 0 with facts)."""
    out = []
    if not RUNS.is_dir():
        return out
    for pdir in sorted(RUNS.iterdir()):
        for cdir in sorted(pdir.iterdir()) if pdir.is_dir() else ():
            run = cdir / "run.json"
            if not run.is_file() or not (FACTS / pdir.name / cdir.name / "units.json").is_file():
                continue
            r = json.loads(run.read_text())
            if r.get("rustdoc", {}).get("exit") == 0:
                out.append((pdir.name, cdir.name))
    return out


def pkg_of(pkg_id):
    """(kind, name, version) from a Cargo package id."""
    kind = "registry" if pkg_id.startswith("registry+") else "private"
    tail = pkg_id.rsplit("#", 1)[-1]
    if "@" in tail:
        name, version = tail.rsplit("@", 1)
    else:  # path+file:///x/name#version form
        name, version = pkg_id.rsplit("#", 1)[0].rstrip("/").rsplit("/", 1)[-1], tail
    return kind, name, version


def _arg(args, flag):
    out = []
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            out.append(args[i + 1])
        elif a.startswith(flag + "="):
            out.append(a[len(flag) + 1:])
    return out


def invocations(run_dir):
    inv = {}
    for f in (run_dir / "invocations").glob("*.json"):
        d = json.loads(f.read_text())
        inv[d["id"]] = d
    return inv


ARTIFACT = re.compile(r"^lib(?P<crate>[A-Za-z0-9_]+)(?P<extra>-[0-9a-f]+)\.(rmeta|rlib|dylib|so)$")


def artifact_map(invs):
    """'lib<crate>-<hash>.<ext>' (the stem) -> 'name@version' for every compiled unit."""
    out = {}
    for d in invs.values():
        if d.get("tool") != "rustc":
            continue
        args = d.get("args", [])
        crate = (_arg(args, "--crate-name") or [None])[0]
        extra = next((c.split("=", 1)[1] for c in _arg(args, "-C") if c.startswith("extra-filename=")), "")
        env = d.get("env", {})
        if not crate or "CARGO_PKG_NAME" not in env:
            continue
        out[f"lib{crate}{extra}"] = f"{env['CARGO_PKG_NAME']}@{env['CARGO_PKG_VERSION']}"
    return out


def plan(project, config):
    """Everything per configuration; see module docstring."""
    run_dir = RUNS / project / config
    run = json.loads((run_dir / "run.json").read_text())
    ug = json.loads((run_dir / "unit-graph.json").read_text())
    units_doc = json.loads((FACTS / project / config / "units.json").read_text())
    invs = invocations(run_dir)
    project_dir = PROJECTS / project
    units = ug["units"]

    def key(i):
        u = units[i]
        return (u["pkg_id"], u["target"]["name"], "pm" if "proc-macro" in u["target"]["kind"] else "lib")

    # Merge duplicate units (doc/check modes) of one crate; drop build scripts.
    crates = {}
    for i, u in enumerate(units):
        kinds = u["target"]["kind"]
        if "custom-build" in kinds or u["mode"] == "run-custom-build":
            continue
        k = key(i)
        c = crates.setdefault(k, {"pkg_id": u["pkg_id"], "crate": u["target"]["name"].replace("-", "_"),
                                  "kinds": kinds, "edition": u["target"]["edition"],
                                  "src_path": u["target"]["src_path"], "features": set(),
                                  "deps": {}, "platform": set()})
        c["features"].update(u.get("features", []))
        c["platform"].add(u.get("platform"))
        for d in u["dependencies"]:
            du = units[d["index"]]
            if "custom-build" in du["target"]["kind"] or du["mode"] == "run-custom-build":
                continue
            c["deps"][d["extern_crate_name"]] = key(d["index"])
    # Reachable from roots through normal dependencies.
    roots = [key(i) for i in ug["roots"]]
    seen, stack = set(), list(roots)
    while stack:
        k = stack.pop()
        if k in seen or k not in crates:
            continue
        seen.add(k)
        stack.extend(crates[k]["deps"].values())
    graph = {k: crates[k] for k in seen}
    for c in graph.values():
        c["features"] = sorted(c["features"])
        kind, name, version = pkg_of(c["pkg_id"])
        c["kind"], c["name"], c["version"] = kind, name, version
        c["release"] = f"{name}@{version}"
        c["proc_macro"] = "proc-macro" in c["kinds"]

    # Own crates: private units 00 documented (rustdoc invocations with link-to-definition pages).
    own = []
    for u in units_doc["units"]:
        if u["package"].get("kind") != "private" or u["tool"] != "rustdoc":
            continue
        d = invs.get(u["unit"])
        if d is None or d.get("exit") != 0:
            continue
        args = d["args"]
        crate = _arg(args, "--crate-name")[0]
        src_rel = next(a for a in args if a.endswith(".rs") and not a.startswith("-"))
        own.append({"crate": crate, "invocation": u["unit"], "args": args, "env": d["env"],
                    "cwd": d["cwd"], "src_rel": src_rel,
                    "cfgs": _arg(args, "--cfg"),
                    "edition": (_arg(args, "--edition") or ["2015"])[0],
                    "externs": _arg(args, "--extern"),
                    "html": run_dir / "rustdoc-html" / u["unit"] / "src" / crate,
                    "json": next((run_dir / "rustdoc-json" / u["unit"]).glob("*.json.zst"), None),
                    "doc_cpu_s": u.get("cpu_s"), "refs_cpu_s": u.get("refs_cpu_s"),
                    "doc_wall_s": u.get("wall_s"), "refs_wall_s": u.get("refs_wall_s")})
    return {"project": project, "config": config, "target": run["target"], "run": run,
            "run_dir": run_dir, "project_dir": project_dir, "graph": graph, "roots": roots,
            "own": own, "units": units_doc["units"], "invocations": invs,
            "artifacts": artifact_map(invs),
            "target_cfgs": run.get("target_cfgs", {}).get(run["target"], [])}


def build_script_wall(run_dir):
    path = Path(run_dir) / "cargo-timing.html"
    if not path.is_file():
        return None
    text = path.read_text()
    start = text.index("UNIT_DATA = ") + len("UNIT_DATA = ")
    data = json.loads(text[start:text.index("];", start) + 1])
    return sum(u["duration"] for u in data if u["mode"] == "run-custom-build")


# ------------------------------------------------------------------ producer store

def producer_profiles():
    plan_path = PRODUCER / "plan.json"
    return [tuple(p) for p in json.loads(plan_path.read_text())["profiles"]] if plan_path.is_file() else []


def producer_rustdoc_json(release, profile):
    run = PRODUCER / "runs" / release / profile
    rj = run / "run.json"
    if not rj.is_file():
        return None, None
    rec = json.loads(rj.read_text())
    if rec.get("status") != "ok":
        return None, rec
    files = sorted((run / "rustdoc-json").glob("*/*.json.zst"))
    return (files[0] if files else None), rec


def producer_features(release, profile):
    """Features Cargo enabled for R in the producer's own plan (its unit graph)."""
    ug = PRODUCER / "runs" / release / profile / "unit-graph.json"
    if not ug.is_file():
        return None
    data = json.loads(ug.read_text())
    name, version = release.rsplit("@", 1)
    feats = set()
    found = False
    for u in data["units"]:
        _k, n, v = pkg_of(u["pkg_id"])
        if n == name and v == version and "custom-build" not in u["target"]["kind"]:
            feats.update(u.get("features", []))
            found = True
    return sorted(feats) if found else None


def producer_rustdoc_cost(release, profile):
    """CPU of the producer's rustdoc invocation for R itself (the JSON the stub is cut from)."""
    run = PRODUCER / "runs" / release / profile
    total = 0.0
    found = False
    for f in (run / "invocations").glob("*.json"):
        d = json.loads(f.read_text())
        if d.get("tool") == "rustdoc" and d.get("doc_out"):
            total += (d.get("user_s") or 0) + (d.get("sys_s") or 0)
            found = True
    return total if found else None


def choose_profile(release, target, features):
    """Producer profile for this consumer crate: same target, features covering the consumer's.

    Inputs are the consumer's own plan (target, Cargo-resolved features) and
    the producer's published profile records; never a dependency file.
    """
    cands = []
    for pid, _mode, ptarget in producer_profiles():
        path, _rec = producer_rustdoc_json(release, pid)
        if path is None:
            continue
        pf = producer_features(release, pid)
        if pf is None:
            continue
        missing = sorted(set(features) - set(pf))
        cands.append({"profile": pid, "target_match": ptarget == target, "missing": missing,
                      "extra": sorted(set(pf) - set(features)), "path": path})
    if not cands:
        return None
    cands.sort(key=lambda c: (not c["target_match"], len(c["missing"]), len(c["extra"]), c["profile"]))
    return cands[0]


def rel_home(p):
    """A path for records with the home directory elided."""
    s = str(p)
    home = os.path.expanduser("~")
    return s.replace(home, "~") if s.startswith(home) else s
