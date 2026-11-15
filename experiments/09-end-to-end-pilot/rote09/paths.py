"""Experiment-local paths. Nothing here writes outside this experiment directory."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENTS = HERE.parent
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"
EVALUATION = CONFIG / "evaluation-v1.toml"
PROFILE = CONFIG / "launch-profile-v1.toml"

KEYS = BUILD / "keys"                 # random Ed25519 test keys (never committed)
STORE = BUILD / "store"               # decl-tree objects, Bebop leaves, layer catalog
TRACE = BUILD / "trace"               # engine traces (06 format)
STAGES = BUILD / "stages"             # intermediate stage outputs (JSON)
CLIENT_STATE = BUILD / "client-state"  # 05 FileStore rollback state for restart checks

# Read-only sibling experiments.
EXP = {
    "00": EXPERIMENTS / "00-useful-coverage",
    "01": EXPERIMENTS / "01-canonical-codecs",
    "02": EXPERIMENTS / "02-storage-layout",
    "03": EXPERIMENTS / "03-selection-and-normalization",
    "04": EXPERIMENTS / "04-incremental-invalidation",
    "05": EXPERIMENTS / "05-trust-and-freshness",
    "06": EXPERIMENTS / "06-query-execution",
    "07": EXPERIMENTS / "07-search-projections",
    "08": EXPERIMENTS / "08-evolution-and-compatibility",
}
EXP00_FACTS = EXP["00"] / "build" / "facts"
EXP00_EVIDENCE = EXP["00"] / "evidence"
EXP01_CLASSES = EXP["01"] / "build" / "classes"
EXP01_JARS = EXP["01"] / "build" / "jars"
EXP06_ENGINE = EXP["06"] / "build" / "cargo-target" / "release" / "rote06-engine"
EXP06_SCHEMA = EXP["06"] / "schema" / "leaves-v1.json"
