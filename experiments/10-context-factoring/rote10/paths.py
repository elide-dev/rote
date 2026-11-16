"""Locations. Inputs are experiment 00's build outputs, read-only."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENTS = HERE.parent
REPO = EXPERIMENTS.parent
EXP00 = EXPERIMENTS / "00-useful-coverage"
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config" / "evaluation-v1.toml"


def rel(path):
    """Repository-relative path for messages and reports (no home paths)."""
    try:
        return Path(path).resolve().relative_to(REPO)
    except ValueError:
        return Path(path)
