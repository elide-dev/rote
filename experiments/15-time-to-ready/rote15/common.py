"""Shared plumbing: locations, canonical bytes, storage, statistics, environment, network model.

Inputs are read-only: experiment 00 (corpora, consumer local facts, producer
records, installed dependency trees for the baselines), experiment 11 at two
committed snapshots (the binder as experiment 14 pinned and built it, read
from 14's `build/l11`; and 11/interface, extracted at HEAD into
`build/l11i` and re-run here), 12's paged store and captured workload, 13's
published tables, client files and closure manifests, and 14's outbound store
and ground truth. Everything this experiment writes goes to its own `build/`
and `results/`.
"""

import hashlib
import json
import os
import sys
import time
import tomllib
from compression import zstd
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENTS = HERE.parent
REPO = EXPERIMENTS.parent
EXP00 = EXPERIMENTS / "00-useful-coverage"
EXP11 = EXPERIMENTS / "11-link-binding"
EXP12 = EXPERIMENTS / "12-shard-layout"
EXP13 = EXPERIMENTS / "13-closure-vector"
EXP14 = EXPERIMENTS / "14-usage-sites"
EXP16 = EXPERIMENTS / "16-demand-scaling"
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config" / "evaluation-v1.toml"
L11I = BUILD / "l11i"                 # 11/interface snapshot (code at HEAD, re-run here)
L11 = EXP14 / "build" / "l11"         # 11's binder as 14 pinned and built it (read-only)
KITS = BUILD / "kits"                 # per-configuration client kits (fresh clone + lockfile)
QUERYSETS = BUILD / "querysets"
LINKBYTES = BUILD / "linkbytes"
TOOLS = BUILD / "tools"
WORK = BUILD / "work"
ECOSYSTEMS = ("rust", "jvm", "ts")

MAKE = {
    "00rust": "mise exec -- make -C experiments/00-useful-coverage build run ECOSYSTEMS=",
    "00jvm": "make -C experiments/00-useful-coverage/jvm build run",
    "00ts": "make -C experiments/00-useful-coverage/ts build run",
    "12": "mise exec -- make -C experiments run ONLY=12-shard-layout",
    "13": "mise exec -- make -C experiments run ONLY=13-closure-vector",
    "14": "mise exec -- make -C experiments run ONLY=14-usage-sites",
    "16": "mise exec -- make -C experiments/16-demand-scaling build",
}

# Mirrors rote00/fetch.py and 11/interface: only ambient variables tools need pass through.
AMBIENT_ENV = {"PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG",
               "RUSTUP_HOME", "SDKROOT", "DEVELOPER_DIR"}
AMBIENT_PREFIXES = ("LC_",)


def tool_env(home, **extra):
    env = {k: v for k, v in os.environ.items() if k in AMBIENT_ENV or k.startswith(AMBIENT_PREFIXES)}
    Path(home).mkdir(parents=True, exist_ok=True)
    env.setdefault("RUSTUP_HOME", os.environ.get("RUSTUP_HOME") or str(Path.home() / ".rustup"))
    env["HOME"] = str(home)
    env.update({k: str(v) for k, v in extra.items()})
    return env


def rel(path):
    """Repository-relative path for messages and reports (never a home path)."""
    try:
        return str(Path(path).resolve().relative_to(REPO))
    except ValueError:
        home = str(Path.home())
        s = str(path)
        return "~" + s[len(home):] if s.startswith(home) else s


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def zload(path):
    with open(path, "rb") as h:
        return json.loads(zstd.decompress(h.read()))


def zsave(path, obj, level=6):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = zstd.compress(canonical(obj).encode(), level=level)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.rename(path)
    return len(data)


def save_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True, default=str))
    tmp.rename(path)


def load_json(path):
    return json.loads(Path(path).read_text())


def jvm_corpus_revision():
    """The JVM corpus revision 00's build tree holds (v3, Maven and Elide, is the only live one)."""
    rec = EXP00 / "jvm" / "build" / "corpus-revision"
    return rec.read_text().strip() if rec.is_file() else "v3"


def config():
    """The contract; `corpus.jvm` names configurations of 00's JVM corpus v3."""
    cfg = tomllib.loads(CONFIG.read_text())
    rev = jvm_corpus_revision()
    if rev != "v3":
        raise SystemExit(f"00's JVM build holds corpus {rev}; 15 lists corpus v3 configurations")
    cfg["corpus"]["jvm_revision"] = rev
    return cfg


def require(paths_, target):
    missing = [p for p in paths_ if not Path(p).exists()]
    if missing:
        raise SystemExit("missing inputs " + ", ".join(rel(p) for p in missing) +
                         f"; run `{target}`")


def pct(values, q):
    """Nearest-rank percentile (q in [0, 100]); None for an empty list."""
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = max(0, min(len(v) - 1, int(-(-q * len(v) // 100)) - 1))
    return v[k]


def median(values):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def du(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def import_path(p):
    """Make a sibling experiment's package importable without writing bytecode into it."""
    sys.dont_write_bytecode = True
    s = str(p)
    if s not in sys.path:
        sys.path.insert(0, s)


class Stopwatch:
    """Wall (perf_counter) and this process's CPU (process_time) over a block."""

    def __enter__(self):
        self.w0, self.c0 = time.perf_counter(), time.process_time()
        return self

    def __exit__(self, *exc):
        self.wall_s = time.perf_counter() - self.w0
        self.cpu_s = time.process_time() - self.c0
        return False


# ------------------------------------------------------------------ network model

def transfer_s(nbytes, rtts, profile):
    """Modeled network time: round trips x RTT + bytes / bandwidth (13's model)."""
    return rtts * profile["rtt_ms"] / 1000.0 + nbytes * 8 / (profile["mbit_s"] * 1e6)
