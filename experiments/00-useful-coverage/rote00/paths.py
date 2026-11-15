"""Experiment-local paths. Nothing here writes outside this experiment directory."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"
CORPUS = HERE / "corpus"

# Isolated Cargo state: registry index, downloaded crates and git checkouts.
CARGO_HOME = BUILD / "cargo-home"
DOWNLOADS = BUILD / "downloads"
PROJECTS = BUILD / "projects"
RUNS = BUILD / "runs"
