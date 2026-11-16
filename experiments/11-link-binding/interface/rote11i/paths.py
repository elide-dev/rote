"""Paths. Everything this harness writes stays under interface/build and interface/results.

Experiment 00's harnesses and stores are inputs, read-only. The rest of
experiment 11 (the binder, built concurrently) is read when its outputs exist
and never required.
"""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config" / "interface-v1.toml"
CORPUS = HERE / "corpus"
EXP11 = HERE.parent
EXPERIMENTS = EXP11.parent
REPO = EXPERIMENTS.parent

# Experiment 00 (read-only inputs).
EXP00 = EXPERIMENTS / "00-useful-coverage"
EXP00_JVM = EXP00 / "jvm"
EXP00_TS = EXP00 / "ts"

# The audit shim (built by `make build`).
AUDIT_SRC = HERE / "audit" / "openlog.c"
AUDIT_LIB = BUILD / "audit" / "openlog.dylib"

# Per-ecosystem build state.
ECOSYSTEMS = ("jvm", "ts", "rust")
ECO_BUILD = {eco: BUILD / eco for eco in ECOSYSTEMS}

# What to run in 00 when an input is missing.
MAKE_00 = {
    "rust": "mise exec -- make -C experiments/00-useful-coverage build run ECOSYSTEMS=",
    "jvm": "make -C experiments/00-useful-coverage/jvm build run",
    "ts": "make -C experiments/00-useful-coverage/ts build run",
}


def rel(path):
    """A repository-relative string for reports (never an absolute home path)."""
    p = Path(path).resolve()
    try:
        return str(p.relative_to(REPO))
    except ValueError:
        return str(p)
