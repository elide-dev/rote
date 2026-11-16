"""Shared plumbing: locations, canonical bytes, storage, measured subprocesses.

Inputs are read-only: experiment 11's committed code at a pinned commit (its
JVM producer side re-run into `build/l11/`), 12's layout primitives (entry
lists, cuts, Merkle proofs), 12's captured JVM workload, 00's JVM consumer
facts (ground truth, never read by a client) and 11/interface's stub jars and
open-audit shim. Everything this experiment writes goes to its own `build/`
and `results/`.
"""

import fcntl
import hashlib
import importlib
import json
import os
import sys
from compression import zstd
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENTS = HERE.parent
REPO = EXPERIMENTS.parent
EXP00 = EXPERIMENTS / "00-useful-coverage"
EXP11 = EXPERIMENTS / "11-link-binding"
EXP12 = EXPERIMENTS / "12-shard-layout"
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config" / "evaluation-v1.toml"
L11 = BUILD / "l11"                 # 11's committed code, re-run here (JVM producer side)
L11_BUILD = L11 / "build"
STORE = BUILD / "store"             # demand-addressed release objects (registry side)
WORK = BUILD / "work"
ENV_ALLOW = {"PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG"}
F_NOCACHE = 48                      # macOS fcntl: bypass the unified buffer cache for this fd


def rel(path):
    try:
        return str(Path(path).resolve().relative_to(REPO))
    except ValueError:
        return str(path)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def cbytes(obj):
    return canonical(obj).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def zload(path):
    return json.loads(zstd.decompress(Path(path).read_bytes()))


def zsave(path, obj, level=19):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = zstd.compress(cbytes(obj), level=level)
    path.write_bytes(data)
    return len(data)


def tool_env(**extra):
    env = {k: v for k, v in os.environ.items() if k in ENV_ALLOW or k.startswith("LC_")}
    home = BUILD / "home"
    home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home)
    env.update({k: str(v) for k, v in extra.items()})
    return env


def layout12():
    """12's page primitives (entry lists, cuts, Merkle tree), imported read-only."""
    sys.dont_write_bytecode = True
    if str(EXP12) not in sys.path:
        sys.path.insert(0, str(EXP12))
    return importlib.import_module("rote12.layout")


def open_nocache(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.fcntl(fd, F_NOCACHE, 1)
    except OSError:
        pass
    return fd


def require(paths, make):
    missing = [p for p in paths if not Path(p).exists()]
    if missing:
        raise SystemExit("missing inputs (" + ", ".join(rel(m) for m in missing[:3]) + f"); run: {make}")


def percentile(values, q):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = max(0, min(len(v) - 1, int(round(q / 100 * (len(v) - 1)))))
    return v[k]


def median(values):
    return percentile(values, 50)
