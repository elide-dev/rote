"""Experiment-local paths. Nothing here writes outside this experiment directory."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config" / "evaluation-v1.toml"
SCHEMA = HERE / "schema" / "leaves-v1.json"
TRACE = BUILD / "trace"
FIXTURES = BUILD / "fixtures"
ENGINE = BUILD / "cargo-target" / "release" / "rote06-engine"
# Experiment 00 (read-only): its harness reproduces the exact sampled queries.
EXP00 = HERE.parent / "00-useful-coverage"
EXP00_FACTS = EXP00 / "build" / "facts"
EXP00_RUNS = EXP00 / "build" / "runs"
