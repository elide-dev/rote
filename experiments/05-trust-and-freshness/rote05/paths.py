"""Experiment-local paths. Nothing here writes outside this experiment directory."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"
KEYS = BUILD / "keys"
WORKLOAD = BUILD / "workload.json"

# Read-only input: experiment 00's per-configuration unit manifests.
EXP00 = HERE.parent / "00-useful-coverage"
EXP00_FACTS = EXP00 / "build" / "facts"
