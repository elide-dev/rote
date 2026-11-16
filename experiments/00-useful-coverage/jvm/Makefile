# Experiment 00, JVM ecosystem (Java and Kotlin). See README.md.
#
#   build  verify the pinned JDK/Gradle/Maven (jvm/mise.toml), compile the
#          extraction tools (their two libraries come from repo1.maven.org,
#          sha256-pinned), resolve every configuration against the committed
#          locks, resolve every producer closure against corpus/producer/, and
#          fetch maven-metadata.xml for the closure modules (network: Maven
#          Central only: repo.maven.apache.org, repo1.maven.org, search.maven.org)
#   check  unit tests with hand-computed expectations, plus the tools run over
#          a Java fixture and kotlin-stdlib (needs build; no network)
#   run    offline: measured re-resolution, cold baseline extraction of every
#          dependency unit, facts, producer backfill of every release,
#          leave-one-project-out (v1) and producer-backfill (v2) analysis;
#          writes results/<run-id>/
#   clean  remove build/ (Gradle/Maven caches, tools, runs, facts)
#   lock   maintainer only, network: re-resolve and rewrite corpus/locks/
#          and corpus/producer/
#   lock-producer  maintainer only, network: rewrite corpus/producer/ only
#
# Every command runs under `mise exec` from this directory so jvm/mise.toml
# selects the toolchain; rote00 (one directory up) is imported read-only.
.PHONY: build check run clean lock lock-producer
.DELETE_ON_ERROR:

MISE ?= mise exec --
PY = PYTHONPATH=.. $(MISE) uv run --locked --project . python -m rotejvm

build:
	$(PY) toolchain
	$(PY) tools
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
	$(PY) lock
	$(PY) producer-lock

lock-producer:
	$(PY) toolchain
	$(PY) producer-lock
