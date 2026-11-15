# Experiment 00 — useful coverage. See README.md.
#
#   build  verify the pinned Rust toolchain, fetch and verify the corpus (network:
#          crates.io only), and prefetch every locked dependency closure
#   check  unit tests against hand-computed expectations (no network, no builds)
#   run    cold baseline extraction for every configuration, fact derivation,
#          leave-one-project-out analysis; writes results/<run-id>/
#   clean  remove build/ (downloads, Cargo state, extracted runs, facts)
#
# RESUME=1 keeps configurations already extracted in build/ instead of
# re-running them cold. Use it only for development, not for reported runs.
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = uv run --locked --project . python -m rote00
RESUME ?= 0

build:
	$(PY) toolchain
	$(PY) fetch

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
ifneq ($(RESUME),1)
	rm -rf build/runs build/facts
endif
	$(PY) extract
	$(PY) facts
	$(PY) analyze

clean:
	rm -rf build
