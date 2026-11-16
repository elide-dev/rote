"""TypeScript: index a consumer's own files against producer-published
declaration bundles only (see README.md, "TypeScript").

build   verify node 24.22.1 and 00's pinned compilers; fetch + verify the
        consumers' own sources; generate every release's interface artifact
check   fixtures: a hand-written consumer + mini packages, truth vs client,
        expected targets checked by hand; and an audit self-test
run     per consumer configuration: truth (real node_modules), client over the
        `full` and `reached` artifacts (sandboxed + audited), comparison
"""

import json
import os
import shutil
import tempfile
from pathlib import Path

from . import harness, paths, ts_producer, ts_sources

TS_BUILD = paths.ECO_BUILD["ts"]
WORK = TS_BUILD / "work"
INDEXER = paths.HERE / "ts" / "indexer.cjs"
FIXTURES = paths.HERE / "ts" / "fixtures"
TOOLS00 = paths.EXP00_TS / "tools" / "node_modules"
NODE_VERSION = "v24.22.1"
COMPILERS = {"5.9": "5.9.3", "6.0": "6.0.3"}
EXP00_BUILD = paths.EXP00_TS / "build"
# Every dependency location on this machine; the client may read none of them.
DENY = [EXP00_BUILD / "projects", EXP00_BUILD / "downloads", EXP00_BUILD / "producer",
        EXP00_BUILD / "npm-cache", EXP00_BUILD / "runs", EXP00_BUILD / "facts",
        TS_BUILD / "consumer-downloads"]
VARIANTS = ("full", "reached")


def node():
    n = harness.which("node")
    v = harness.run_measured([n, "--version"], nice=False)["stdout"].strip()
    if v != NODE_VERSION:
        raise SystemExit(f"node {v} != pinned {NODE_VERSION}; run under `mise exec --` in interface/")
    return n


def compiler(major):
    d = TOOLS00 / f"typescript-{major}"
    pkg = d / "package.json"
    if not pkg.is_file():
        raise SystemExit(f"missing {paths.rel(d)}; run: {paths.MAKE_00['ts']}")
    v = json.loads(pkg.read_text())["version"]
    if v != COMPILERS[major]:
        raise SystemExit(f"{paths.rel(d)} is {v}, expected {COMPILERS[major]}")
    return d


def build():
    n = node()
    for m in COMPILERS:
        compiler(m)
    ts_sources.fetch()
    ts_producer.produce(n, compiler("5.9"))


# ---------------------------------------------------------------- comparison

def is_dep_target(t):
    return any(p.split("|", 1)[0] not in ("own", "toolchain", "other") and "@" in p.split("|", 1)[0]
               for p in t.split(" & ") if not p.startswith("unresolved:"))


def kind_of(t):
    if t.startswith("unresolved:"):
        return "unresolved"
    owners = {p.split("|", 1)[0] for p in t.split(" & ")}
    if owners == {"own"}:
        return "own"
    if owners == {"toolchain"}:
        return "toolchain"
    return "dependency" if is_dep_target(t) else "other"


def item_ok(t, tables):
    """Every dependency part of target `t` is an item of that release's producer table."""
    for part in t.split(" & "):
        owner, _, rest = part.partition("|")
        if owner in ("own", "toolchain", "other"):
            continue
        items, files = tables.get(owner, (None, None))
        if items is None:
            return False
        if rest.startswith("src:"):
            if rest[4:].rsplit("#", 1)[0] not in files:
                return False
        elif rest not in items:
            return False
    return True


def compare(truth, client, tables):
    t_refs = {tuple(r[:4]): r[4] for r in truth["refs"]}
    c_refs = {tuple(r[:4]): r[4] for r in client["refs"]}
    refs = {"truth_dep": 0, "bound": 0, "bound_no_item": 0, "unbound": 0, "wrong": 0}
    other = {}
    wrong_examples, unbound_examples = [], []
    for k, t in t_refs.items():
        kind = kind_of(t)
        c = c_refs.get(k)
        if kind != "dependency":
            o = other.setdefault(kind, {"truth": 0, "equal": 0})
            o["truth"] += 1
            o["equal"] += c == t
            continue
        refs["truth_dep"] += 1
        if c is None or c.startswith("unresolved:"):
            refs["unbound"] += 1
            if len(unbound_examples) < 10:
                unbound_examples.append([*k, t, c])
        elif c == t:
            refs["bound" if item_ok(t, tables) else "bound_no_item"] += 1
        else:
            refs["wrong"] += 1
            if len(wrong_examples) < 20:
                wrong_examples.append([*k, t, c])
    extra = sum(1 for k in c_refs if k not in t_refs)
    td, cd = truth["decls"], client["decls"]
    decl = {"truth": len(td), "client": len(cd),
            "equal": sum(1 for k, v in td.items() if cd.get(k) == v),
            "missing": sum(1 for k in td if k not in cd), "extra": sum(1 for k in cd if k not in td)}
    decl["differing_examples"] = [[k, td[k], cd.get(k)] for k in td if cd.get(k) != td[k]][:10]
    refs["bound_fraction"] = refs["bound"] / refs["truth_dep"] if refs["truth_dep"] else None
    return {"declarations": decl, "references": refs, "other_references": other,
            "client_only_occurrences": extra, "wrong_examples": wrong_examples,
            "unbound_examples": unbound_examples}


# ---------------------------------------------------------------- one config

def request(pid, config, mode, packages, out, manifest=None, variant=None):
    root = ts_sources.SOURCES / pid
    req = {"mode": mode, "typescript": str(compiler(config["typescript"])),
           "root": str(root), "own": ts_sources.own_files(pid), "options": config["options"],
           "out": str(out)}
    if mode == "truth":
        req["node_modules"] = str(EXP00_BUILD / "projects" / pid / "node_modules")
        req["packages"] = [{k: p[k] for k in ("path", "name", "version")} for p in packages]
    else:
        pk = []
        for p in packages:
            m = manifest["releases"][f"{p['name']}@{p['version']}"]
            if m["integrity"] != p["integrity"]:
                raise SystemExit(f"{pid}: lockfile integrity differs from the producer's for {p['path']}")
            a = m[variant]
            pk.append({"path": p["path"], "name": p["name"], "version": p["version"],
                       "artifact": str(paths.REPO / a["path"]), "sha256": a["sha256"]})
        req["packages"] = pk
    return req


def run_index(n, req, work, name, client):
    rq = work / f"{name}.request.json"
    rq.write_text(json.dumps(req))
    kw = {}
    if client:
        kw = {"deny": DENY, "audit": True, "log": work / f"{name}.open.log"}
    r = harness.measured([n, INDEXER, rq], cwd=work, **kw)
    if r["exit"] != 0:
        raise RuntimeError(f"{name} failed ({r['exit']}):\n{r['stderr'][-3000:]}")
    out = json.loads(Path(req["out"]).read_text())
    out["process"] = {"cpu_s": r["cpu_s"], "wall_s": r["wall_s"]}
    if client:
        out["audit"] = harness.classify_openlog(
            r["log"], DENY, {"artifacts": ts_producer.ARTIFACTS, "own": ts_sources.SOURCES,
                             "compiler": TOOLS00})
    return out


def dep_cpu(o):
    return o["timing"]["parse_cpu_s"]["dependency"] + o["timing"]["bind_cpu_s"]["dependency"]


def run_config(n, pid, config, manifest, tables):
    work = WORK / pid / config["id"]
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    packages = ts_producer.install_packages(pid)
    truth = run_index(n, request(pid, config, "truth", packages, work / "truth.json"), work,
                      "truth", False)
    row = {"project": pid, "config": config["id"], "typescript": truth["typescript"],
           "own_files": len(ts_sources.own_files(pid)), "packages": len(packages),
           "baseline": {"cpu_s": truth["process"]["cpu_s"], "wall_s": truth["process"]["wall_s"],
                        "dependency_cpu_s": dep_cpu(truth),
                        "lib_cpu_s": truth["timing"]["parse_cpu_s"]["lib"] + truth["timing"]["bind_cpu_s"]["lib"],
                        "dependency_files": truth["files"]["dependency"],
                        "dependency_bytes_read": truth["reads"]["dependency_bytes"],
                        "diagnostics": truth["diagnostics"], "timing": truth["timing"]},
           "variants": {}}
    for v in VARIANTS:
        c = run_index(n, request(pid, config, "client", packages, work / f"client-{v}.json",
                                 manifest, v), work, f"client-{v}", True)
        cmp = compare(truth, c, tables)
        row["variants"][v] = {
            **cmp,
            "client": {"cpu_s": c["process"]["cpu_s"], "wall_s": c["process"]["wall_s"],
                       "artifact_bytes": c["artifact_bytes"], "artifact_files": c["artifact_files"],
                       "artifacts": len(packages),
                       "interface_parse_cpu_s": dep_cpu(c) + c["timing"]["artifact_load_cpu_s"],
                       "artifact_load_cpu_s": c["timing"]["artifact_load_cpu_s"],
                       "dependency_files_parsed": c["files"]["dependency"],
                       "lib_cpu_s": c["timing"]["parse_cpu_s"]["lib"] + c["timing"]["bind_cpu_s"]["lib"],
                       "diagnostics": c["diagnostics"], "timing": c["timing"]},
            "audit": c["audit"]}
        for f in work.glob(f"client-{v}.json"):
            f.unlink()
    (work / "truth.json").unlink()
    return row


def run(out_dir):
    n = node()
    manifest = ts_producer.load_manifest()
    tables = {k: ts_producer.load_items(m) for k, m in manifest["releases"].items()}
    rows = []
    for pid in ts_sources.PROJECTS:
        for config in ts_sources.project00(pid)["config"]:
            print(f"ts {pid}/{config['id']}", flush=True)
            rows.append(run_config(n, pid, config, manifest, tables))
    used = sorted({f"{p['name']}@{p['version']}" for pid in ts_sources.PROJECTS
                   for p in ts_producer.install_packages(pid)})
    nm_bytes = {pid: _du(EXP00_BUILD / "projects" / pid / "node_modules") for pid in ts_sources.PROJECTS}
    from . import ts_report
    return ts_report.summarize(rows, manifest, used, nm_bytes)


def _du(d):
    total = 0
    for root, _, files in os.walk(d):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


# ---------------------------------------------------------------- check

def check():
    """Fixture: hand-written consumer + three mini packages; expected targets by hand."""
    from . import ts_check
    ts_check.run_fixture(node(), compiler("5.9"))
