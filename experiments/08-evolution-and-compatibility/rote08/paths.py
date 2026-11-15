"""Experiment-local paths. Nothing here writes outside this experiment directory."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"

# Isolated Cargo state and the toolchain-axis subset.
CARGO_HOME = BUILD / "cargo-home"
PROJECTS = BUILD / "projects"
EXTRACT = BUILD / "extract"

# Read-only inputs from experiment 00 (its code, corpus manifest, downloads and facts).
EXP00 = HERE.parent / "00-useful-coverage"
EXP00_FACTS = EXP00 / "build" / "facts"
EXP00_DOWNLOADS = EXP00 / "build" / "downloads"
EXP00_CORPUS = EXP00 / "corpus" / "projects-v1.toml"
EXP00_WRAPPER = EXP00 / "rote00" / "wrapper.py"
# Read-only: experiment 04's declaration URL spellings (resolver mapping).
EXP04 = HERE.parent / "04-incremental-invalidation"


def require_00(what="facts"):
    if not EXP00_FACTS.is_dir() or not any(EXP00_FACTS.glob("*/*/units.json")):
        raise SystemExit(
            f"experiment 00 {what} not found under experiments/00-useful-coverage/build.\n"
            "Experiment 08 measures compatibility on 00's real facts and does not substitute\n"
            "synthetic data for them. Run 00 first:\n"
            "  mise exec -- make -C experiments run ONLY=00-useful-coverage")
