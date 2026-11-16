"""JVM-ecosystem paths. Nothing here writes outside experiments/00-useful-coverage/jvm."""

import os
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENT = HERE.parent  # experiments/00-useful-coverage (rote00 is imported read-only)
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"
CORPUS = HERE / "corpus"
# Corpus revision. Only revision 3 is live: Maven and Elide resolution (projects-v3.toml, locks-v3/,
# producer/inventory-v3.json and maven-lock-v3.json). Revisions 1 and 2 resolved with Gradle and
# Maven; Gradle was removed from the experiments by decision (2026-11-16) and their files are in
# git history (2593bbe). `make build CORPUS=...` selects a revision (ROTE_JVM_CORPUS) and records
# it in build/corpus-revision; later stages and experiments 11-15 read that record.
REVISIONS = ("v3",)
DEFAULT_REVISION = "v3"
TOOL_SOURCES = HERE / "tools"

# Isolated tool state: the caller's ~/.m2, ~/.mavenrc and ~/.elide are never read.
HOME = BUILD / "home"
M2 = BUILD / "m2"                 # Maven's local repository
ELIDE_M2 = BUILD / "elide-m2"     # Elide's local repository (Maven layout)
TOOLS = BUILD / "tools"
RESOLVE = BUILD / "resolve"
RUNS = BUILD / "runs"
FACTS = BUILD / "facts"
SOURCES = BUILD / "sources"
REVISION_RECORD = BUILD / "corpus-revision"


def corpus_revision():
    """The selected corpus revision: ROTE_JVM_CORPUS, else build/corpus-revision, else v3."""
    rev = os.environ.get("ROTE_JVM_CORPUS") or \
        (REVISION_RECORD.read_text().strip() if REVISION_RECORD.is_file() else DEFAULT_REVISION)
    if rev not in REVISIONS:
        raise SystemExit(f"unknown JVM corpus revision {rev!r} (one of {', '.join(REVISIONS)})")
    return rev


def record_revision():
    BUILD.mkdir(parents=True, exist_ok=True)
    REVISION_RECORD.write_text(corpus_revision() + "\n")


def locks_dir(rev=None):
    rev = rev or corpus_revision()
    return CORPUS / f"locks-{rev}"


def producer_inventory(rev=None):
    rev = rev or corpus_revision()
    return CORPUS / "producer" / f"inventory-{rev}.json"


def producer_lock(rev=None):
    rev = rev or corpus_revision()
    return CORPUS / "producer" / f"maven-lock-{rev}.json"
