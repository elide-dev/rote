# Experiment 00, JVM ecosystem (Java and Kotlin). See README.md.
#
#   build  verify the pinned JDK/Gradle/Maven (jvm/mise.toml), compile the
#          extraction tools (their two libraries come from repo1.maven.org,
#          sha256-pinned), and resolve every configuration against the
#          committed locks (network: repo.maven.apache.org / repo1.maven.org)
#   check  unit tests with hand-computed expectations, plus the tools run over
#          a Java fixture and kotlin-stdlib (needs build; no network)
#   run    offline: measured re-resolution, cold baseline extraction of every
#          dependency unit, facts, leave-one-project-out analysis;
#          writes results/<run-id>/
#   clean  remove build/ (Gradle/Maven caches, tools, runs, facts)
#   lock   maintainer only, network: re-resolve and rewrite corpus/locks/
#
# Every command runs under `mise exec` from this directory so jvm/mise.toml
# selects the toolchain; rote00 (one directory up) is imported read-only.
.PHONY: build check run clean lock
.DELETE_ON_ERROR:

MISE ?= mise exec --
PY = PYTHONPATH=.. $(MISE) uv run --locked --project . python -m rotejvm

build:
	$(PY) toolchain
	$(PY) tools
	$(PY) fetch

check:
	PYTHONPATH=.. $(MISE) uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	rm -rf build/runs build/facts
	$(PY) extract
	$(PY) facts
	$(PY) analyze

clean:
	rm -rf build

lock:
	$(PY) toolchain
	$(PY) lock
