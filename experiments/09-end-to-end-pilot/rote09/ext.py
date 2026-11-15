"""Read-only use of experiments 00-06: prerequisites, imports and provenance.

The pilot imports the sibling harnesses as packages (each experiment directory
is put on sys.path; package names rote00..rote06 are distinct) and runs two
sibling binaries in place (01's truffledata Bebop driver on the JVM, 06's Rust
engine). It never writes into a sibling directory. Every run records, for each
sibling, the last commit touching it, whether its tree is dirty, and the sha256
of every module file and binary the pilot used, so a change in a sibling is
visible in the pilot's results instead of silently changing them.
"""

import hashlib
import subprocess
import sys

from . import paths

# What the pilot uses from each sibling. Paths are relative to the sibling directory.
USED = {
    "00": ["rote00/analyze.py", "rote00/manifest.py", "rote00/paths.py", "rote00/facts.py",
           "config/evaluation-v1.toml", "corpus/projects-v1.toml"],
    "01": ["rote01/workloads.py", "rote01/reference.py", "rote01/drivers.py", "rote01/paths.py",
           "bebop-driver/src/dev/elide/truffledata/bebop/Rote01Driver.java",
           "corpus/upstreams-v1.toml", "mise.toml"],
    "02": ["rote02/cut.py", "rote02/objects.py", "config/evaluation-v1.toml"],
    "03": ["rote03/tree.py", "rote03/select.py", "rote03/query.py", "rote03/model.py",
           "rote03/ext.py", "rote03/normalize.py", "config/evaluation-v1.toml"],
    "04": ["rote04/model.py", "rote04/derive.py", "rote04/harness.py", "rote04/sequences.py",
           "rote04/workload.py", "config/evaluation-v1.toml"],
    "05": ["rote05/world.py", "rote05/client.py", "rote05/authority.py", "rote05/keys.py",
           "rote05/envelope.py", "rote05/records.py", "rote05/merkle.py", "rote05/canon.py",
           "config/evaluation-v1.toml", "uv.lock"],
    "06": ["rote06/leaf.py", "schema/leaves-v1.json", "engine/Cargo.lock",
           "engine/src/exec.rs", "engine/src/query.rs", "engine/src/wire.rs",
           "engine/src/bench.rs", "config/evaluation-v1.toml"],
}

RUN_FIRST = "mise exec -- make -C experiments run ONLY={}"


def _rel(p):
    return p.relative_to(paths.EXPERIMENTS.parent)


def require(stage="run"):
    """Fail with the experiment to run first when a required input is missing."""
    problems = []
    if not paths.EXP00_FACTS.is_dir() or not any(paths.EXP00_FACTS.glob("*/*/units.json")):
        problems.append((f"{_rel(paths.EXP00_FACTS)} (00's extracted facts)", "00-useful-coverage"))
    if not any(paths.EXP00_EVIDENCE.glob("*/summary.json")):
        problems.append((f"{_rel(paths.EXP00_EVIDENCE)} (00's scored evidence)",
                         "00-useful-coverage"))
    if not (paths.EXP01_CLASSES / "dev").is_dir() or not any(paths.EXP01_JARS.glob("*.jar")):
        problems.append((f"{_rel(paths.EXP01_CLASSES)} and jars (01's truffledata Bebop driver)",
                         "01-canonical-codecs"))
    if not paths.EXP06_ENGINE.is_file():
        problems.append((f"{_rel(paths.EXP06_ENGINE)} (06's scalar query engine)",
                         "06-query-execution"))
    for k in ("02", "03", "04", "05"):
        for f in USED[k]:
            if not (paths.EXP[k] / f).is_file():
                problems.append((f"{_rel(paths.EXP[k] / f)} (source)", paths.EXP[k].name))
    if problems:
        lines = [f"experiment 09 ({stage}) is missing inputs it does not substitute:"]
        for what, exp in problems:
            lines.append(f"  - {what}: run {exp} first: {RUN_FIRST.format(exp)}")
        raise SystemExit("\n".join(lines))


def install():
    """Put the sibling harnesses on sys.path (read-only imports)."""
    for k in ("00", "01", "02", "03", "04", "05", "06"):
        p = str(paths.EXP[k])
        if p not in sys.path:
            sys.path.append(p)


def _git(*args):
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True,
                              cwd=paths.HERE).stdout.strip()
    except OSError:
        return None


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def provenance():
    out = {}
    for k, files in USED.items():
        d = paths.EXP[k]
        out[d.name] = {
            "last_commit": _git("log", "-1", "--format=%H", "--", str(d)),
            "dirty": bool(_git("status", "--porcelain", "--", str(d))),
            "files": {f: sha256_file(d / f) for f in files if (d / f).is_file()},
        }
    out["01-canonical-codecs"]["classes_digest"] = _tree_digest(paths.EXP01_CLASSES)
    out["01-canonical-codecs"]["jars"] = {p.name: sha256_file(p)
                                          for p in sorted(paths.EXP01_JARS.glob("*.jar"))}
    out["06-query-execution"]["engine_binary_sha256"] = sha256_file(paths.EXP06_ENGINE)
    out["08-evolution-and-compatibility"] = {
        "status": "pending: implemented concurrently; its supported-matrix output is not used",
        "last_commit": _git("log", "-1", "--format=%H", "--", str(paths.EXP["08"])),
        "has_makefile": (paths.EXP["08"] / "Makefile").is_file()}
    return out


def _tree_digest(root):
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode() + b"\0" + sha256_file(p).encode())
    return h.hexdigest()
