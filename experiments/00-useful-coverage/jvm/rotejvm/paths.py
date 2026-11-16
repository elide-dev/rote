"""JVM-ecosystem paths. Nothing here writes outside experiments/00-useful-coverage/jvm."""

import os
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENT = HERE.parent  # experiments/00-useful-coverage (rote00 is imported read-only)
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"
CORPUS = HERE / "corpus"
# Corpus revision: v1 (corpus/projects-v1.toml, corpus/locks/, corpus/producer/inventory-v1.json and
# maven-lock.json) or v2 (projects-v2.toml, locks-v2/, producer/*-v2.json). `make build CORPUS=v2`
# selects it (ROTE_JVM_CORPUS) and records it in build/corpus-revision; later stages and the
# downstream experiments read that record, so one build tree holds one revision.
REVISIONS = ("v1", "v2")
TEMPLATES = HERE / "gradle"
TOOL_SOURCES = HERE / "tools"

# Isolated tool state: the caller's ~/.gradle, ~/.m2 and ~/.mavenrc are never read.
HOME = BUILD / "home"
GRADLE_HOME = BUILD / "gradle-home"
M2 = BUILD / "m2"
TOOLS = BUILD / "tools"
RESOLVE = BUILD / "resolve"
RUNS = BUILD / "runs"
FACTS = BUILD / "facts"
SOURCES = BUILD / "sources"
REVISION_RECORD = BUILD / "corpus-revision"


def corpus_revision():
    """The selected corpus revision: ROTE_JVM_CORPUS, else build/corpus-revision, else v1."""
    rev = os.environ.get("ROTE_JVM_CORPUS") or \
        (REVISION_RECORD.read_text().strip() if REVISION_RECORD.is_file() else "v1")
    if rev not in REVISIONS:
        raise SystemExit(f"unknown JVM corpus revision {rev!r} (one of {', '.join(REVISIONS)})")
    return rev


def record_revision():
    BUILD.mkdir(parents=True, exist_ok=True)
    REVISION_RECORD.write_text(corpus_revision() + "\n")


def locks_dir(rev=None):
    rev = rev or corpus_revision()
    return CORPUS / ("locks" if rev == "v1" else f"locks-{rev}")


def producer_inventory(rev=None):
    rev = rev or corpus_revision()
    return CORPUS / "producer" / f"inventory-{rev}.json"


def producer_lock(rev=None):
    rev = rev or corpus_revision()
    return CORPUS / "producer" / ("maven-lock.json" if rev == "v1" else f"maven-lock-{rev}.json")


def producer_modules_lock(rev=None):
    """Gradle module metadata of every inventory release (sha256, or null when none is published)."""
    rev = rev or corpus_revision()
    return CORPUS / "producer" / f"gradle-modules-{rev}.json"
