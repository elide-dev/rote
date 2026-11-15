"""Experiment-local paths. Nothing here writes outside this experiment directory."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"
SOURCES = BUILD / "sources"

# Read-only inputs.
EXP00 = HERE.parent / "00-useful-coverage"
EXP00_FACTS = EXP00 / "build" / "facts"   # canonical facts written by 00's `make run`
EXP02 = HERE.parent / "02-storage-layout"  # cut rules and placeholder encoding (imported)
