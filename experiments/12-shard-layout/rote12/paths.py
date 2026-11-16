"""Experiment-local paths. Nothing here writes outside this experiment directory."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config" / "evaluation-v1.toml"
WORKLOAD = BUILD / "workload"
STORE = BUILD / "store"
ENGINES = {"sha256-hw": BUILD / "cargo-hw" / "release" / "rote12-engine",
           "sha256-soft": BUILD / "cargo-soft" / "release" / "rote12-engine"}
# Experiment 00 (read-only): its three harnesses reproduce the sampled queries
# and own the producer-backfill stores.
EXP00 = HERE.parent / "00-useful-coverage"
HARNESS = {"rust": EXP00, "jvm": EXP00 / "jvm", "ts": EXP00 / "ts"}
ECOSYSTEMS = ("rust", "jvm", "ts")
# What to run in 00 when an input is missing.
MAKE_00 = {
    "rust": "mise exec -- make -C experiments/00-useful-coverage build run ECOSYSTEMS=",
    "jvm": "make -C experiments/00-useful-coverage/jvm build run",
    "ts": "make -C experiments/00-useful-coverage/ts build run",
}
