"""Experiment-local paths. Nothing here writes outside the ts/ directory."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"
CORPUS = HERE / "corpus"
TOOLS = HERE / "tools"
NPMRC = HERE / "npmrc"

NPM_CACHE = BUILD / "npm-cache"       # npm's cache for tools/ only
INPUTS = BUILD / "inputs"             # verified package.json / lockfile / tsconfig
DOWNLOADS = BUILD / "downloads"       # registry tarballs, verified, by integrity
PROJECTS = BUILD / "projects"         # per-project install trees (node_modules)
RUNS = BUILD / "runs"                 # raw extractor output per configuration
FACTS = BUILD / "facts"               # canonical facts + units.json per configuration

PRODUCER = BUILD / "producer"         # producer-backfill state (rotets/registry.py, produce.py)
PACKUMENTS = PRODUCER / "packuments"  # stripped registry documents, one per package name
UNPACKED = PRODUCER / "unpacked"      # admitted tarballs unpacked once, by integrity
TREES = PRODUCER / "trees"            # transient per-worker producer install trees
PRODUCED = PRODUCER / "out"           # producer facts + manifests per release and profile
