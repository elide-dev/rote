# Experiment 00, JVM ecosystem (Java and Kotlin). See README.md.
#
#   build  verify the pinned JDK, Elide and Maven (jvm/mise.toml), compile the
#          extraction tools (their two libraries come from repo1.maven.org,
#          sha256-pinned), resolve every configuration against the committed
#          locks (Maven or Elide), resolve every producer closure against
#          corpus/producer/, and
#          fetch maven-metadata.xml for the closure modules (network: Maven
#          Central only: repo.maven.apache.org, repo1.maven.org, search.maven.org)
#   check  unit tests with hand-computed expectations, plus the tools run over
#          a Java fixture and kotlin-stdlib (needs build; no network)
#   run    offline: measured re-resolution, cold baseline extraction of every
#          dependency unit, facts, producer backfill of every release,
#          leave-one-project-out (v1) and producer-backfill (v2) analysis;
#          writes results/<run-id>/
#   clean  remove build/ (Maven and Elide repositories, tools, runs, facts)
#   lock   maintainer only, network: re-resolve and rewrite corpus/locks-<rev>/,
#          the linkage facts of code-free releases (corpus/producer/linkage-<rev>.json,
#          from their published POM and .module files) and corpus/producer/
#   lock-producer  maintainer only, network: rewrite corpus/producer/ only
#
# Every command runs under `mise exec` from this directory so jvm/mise.toml
# selects the toolchain; rote00 (one directory up) is imported read-only.
#
# Gradle was removed from the experiments by decision (2026-11-16); consumers
# resolve with Maven or Elide. CORPUS selects the corpus revision (v3, the only
# live one; see README). `build` records it in build/corpus-revision, and `run`,
# `check` and the downstream experiments (11-15) read that record: one build
# tree holds one revision. Switching revision needs `make clean` first.
.PHONY: build check run clean lock lock-producer
.DELETE_ON_ERROR:

MISE ?= mise exec --
CORPUS ?=
PY = $(if $(CORPUS),ROTE_JVM_CORPUS=$(CORPUS) )PYTHONPATH=.. $(MISE) uv run --locked --project . python -m rotejvm

build:
	$(PY) toolchain
	$(PY) revision
	$(PY) tools
	$(PY) linkage-fetch
	$(PY) fetch
	$(PY) producer-fetch

check:
	PYTHONPATH=.. $(MISE) uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	rm -rf build/runs build/facts build/producer/runs build/producer/facts
	$(PY) extract
	$(PY) facts
	$(PY) producer
	$(PY) analyze

clean:
	rm -rf build

lock:
	$(PY) toolchain
	$(PY) revision
	$(PY) lock
	$(PY) linkage-lock
	$(PY) fetch
	$(PY) producer-lock

lock-producer:
	$(PY) toolchain
	$(PY) revision
	$(PY) producer-lock
