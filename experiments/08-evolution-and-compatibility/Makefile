# Experiment 08 — evolution and compatibility. See README.md.
#
#   build  verify both pinned Rust toolchains, stage the toolchain-axis subset
#          from experiment 00 (root crates read from 00's downloads), and fetch
#          its locked closures into build/cargo-home (network: crates.io only).
#          Fails with "run 00 first" if 00's outputs are missing.
#   check  hand-checked fixtures: upgrades, downgrades, mixed producers and
#          clients, capability additions, retirement, rollback, clean refusal
#          (no 00 data, no network, no builds)
#   run    (offline) extract the subset under both toolchains, derive facts with
#          00's code, then the compatibility matrix on 00's real facts, toolchain
#          churn, and the cost model; writes results/<utc>-<commit>/
#   clean  remove build/ (subset projects, Cargo state, extractions)
#
# RESUME=1 keeps toolchain extractions already in build/ instead of re-running
# them cold. Use it only for development, not for reported runs.
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice -n 10 uv run --locked --project . python -m rote08
RESUME ?= 0

build:
	$(PY) toolchain
	$(PY) fetch

check:
	nice -n 10 uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
ifneq ($(RESUME),1)
	rm -rf build/extract
endif
	$(PY) extract
	$(PY) run

clean:
	rm -rf build
