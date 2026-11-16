"""Shared plumbing: locations, canonical bytes, storage, CPU timing, the client audit.

Inputs are read-only: experiment 00's build outputs (lockfiles, registry
metadata, producer-backfill records, consumer ground truth, baselines),
experiment 11's published shards (their digests become instance-table shard
references) and experiment 12's paged store and captured queries. Everything
this experiment writes goes to its own `build/` and `results/`.
"""

import hashlib
import json
import os
import sys
import time
from collections import Counter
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
SAMPLE_CORPUS = HERE / "corpus" / "lockfiles-v1.toml"
TABLES = BUILD / "tables"      # producer-published tables (registry side)
CLIENTS = BUILD / "clients"    # what a client holds: its lockfile and own manifests
TRUTH = BUILD / "truth"        # ground truth from 00's planners (never read by the client)
SAMPLE = BUILD / "sample"      # downloaded real lockfiles (network, `build` only)
ECOSYSTEMS = ("rust", "jvm", "ts")

MAKE_00 = {
    "rust": "mise exec -- make -C experiments/00-useful-coverage build run ECOSYSTEMS=",
    "jvm": "make -C experiments/00-useful-coverage/jvm build run",
    "ts": "make -C experiments/00-useful-coverage/ts build run",
}


def rel(path):
    """Repository-relative path for messages and reports (never a home path)."""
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


def digest(obj, n=64):
    data = obj if isinstance(obj, (bytes, bytearray)) else \
        (obj.encode() if isinstance(obj, str) else cbytes(obj))
    return hashlib.sha256(data).hexdigest()[:n]


def zload(path):
    with open(path, "rb") as h:
        return json.loads(zstd.decompress(h.read()))


def zsave(path, obj, level=6):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = zstd.compress(cbytes(obj), level=level)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.rename(path)
    return len(data)


def save_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True))
    tmp.rename(path)


def require(paths_, target):
    missing = [p for p in paths_ if not Path(p).exists()]
    if missing:
        raise SystemExit("missing inputs " + ", ".join(rel(p) for p in missing) +
                         f"; run `{target}`")


def cpu():
    return time.process_time()


def pct(values, q):
    """Nearest-rank percentile (q in [0, 100]); None for an empty list."""
    v = sorted(values)
    if not v:
        return None
    k = max(0, min(len(v) - 1, int(-(-q * len(v) // 100)) - 1))
    return v[k]


def median(values):
    v = sorted(values)
    if not v:
        return None
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


# ------------------------------------------------------------------ client audit

class Audit:
    """Records what lock-only context establishment touches while active.

    The plan's hard gate is that a client analyses no dependency and runs no
    build script or dependency tooling. Context establishment here is pure
    parsing of the client's own lockfile/manifests plus lookups in published
    tables; this audit makes that observable. While active, every `open`
    outside the allowed roots (the client's own files, the published tables
    and the Python installation) is a violation, and so is any process launch.
    """

    PROCESS_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
                      "os.spawn", "os.fork")

    def __init__(self, allowed):
        self.allowed = [os.path.realpath(a) for a in allowed]
        self.allowed += [os.path.realpath(p) for p in
                         {sys.prefix, sys.base_prefix, sys.exec_prefix, str(HERE / "rote13")}]
        self.active = False
        self.opens = 0
        self.violations = Counter()
        sys.addaudithook(self._hook)

    def _hook(self, event, args):
        if not self.active:
            return
        if event == "open":
            path = args[0]
            if isinstance(path, int):
                return
            try:
                p = os.path.realpath(os.fsdecode(path))
            except (TypeError, ValueError):
                return
            self.opens += 1
            if not any(p == a or p.startswith(a + os.sep) for a in self.allowed):
                self.violations[f"open {rel(p)}"] += 1
        elif event in self.PROCESS_EVENTS:
            self.violations[event] += 1

    def __enter__(self):
        self.active = True
        return self

    def __exit__(self, *exc):
        self.active = False
