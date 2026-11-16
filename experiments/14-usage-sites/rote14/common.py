"""Shared plumbing: locations, canonical bytes, storage, the client audit.

Inputs are read-only: experiment 00's consumer facts and unit graphs (ground
truth), experiment 11's committed code at a pinned commit (re-run into
`build/l11/` to produce its shards, client inputs and binding tables), 11's
interface proof outputs (consumer own-code references), 12's captured queries
and layout primitives, and 13's closure manifests (sizes, for the network
model). Everything this experiment writes goes to its own `build/` and
`results/`.
"""

import hashlib
import json
import os
import sys
from collections import Counter
from compression import zstd
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENTS = HERE.parent
REPO = EXPERIMENTS.parent
EXP00 = EXPERIMENTS / "00-useful-coverage"
EXP11 = EXPERIMENTS / "11-link-binding"
EXP12 = EXPERIMENTS / "12-shard-layout"
EXP13 = EXPERIMENTS / "13-closure-vector"
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config" / "evaluation-v1.toml"
L11 = BUILD / "l11"                 # 11's committed code, re-run here (producer side)
L11_BUILD = L11 / "build"           # its shards, client inputs, pairwise and merge tables
STORE = BUILD / "store"             # outbound reference shards, filters (registry side)
TRUTH = BUILD / "truth"             # ground truth and workload (never read by the client)
LINK = BUILD / "link"               # per-configuration link state (client side, cached)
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


def pct(values, q):
    v = sorted(values)
    if not v:
        return None
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def median(values):
    return pct(values, 0.5)


# ------------------------------------------------------------------ client audit

class Audit:
    """Records what the client touches while active.

    The plan's hard gate: no dependency unit is parsed, compiled or extracted
    on the client. While active, every `open` outside the allowed roots (the
    published outbound store and the producer tables of 11, the client's link
    state, the Python installation and this package) is a violation, and so
    is any process launch.
    """

    PROCESS_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
                      "os.spawn", "os.fork")

    def __init__(self, allowed):
        self.allowed = [os.path.realpath(a) for a in allowed]
        self.allowed += [os.path.realpath(p) for p in
                         {sys.prefix, sys.base_prefix, sys.exec_prefix, str(HERE / "rote14"),
                          str(L11 / "rote11")}]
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
