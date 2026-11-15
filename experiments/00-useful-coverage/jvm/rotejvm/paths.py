"""JVM-ecosystem paths. Nothing here writes outside experiments/00-useful-coverage/jvm."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EXPERIMENT = HERE.parent  # experiments/00-useful-coverage (rote00 is imported read-only)
BUILD = HERE / "build"
RESULTS = HERE / "results"
CONFIG = HERE / "config"
CORPUS = HERE / "corpus"
LOCKS = CORPUS / "locks"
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
