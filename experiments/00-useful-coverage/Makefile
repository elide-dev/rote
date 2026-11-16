# Experiment 00 — useful coverage. See README.md.
#
#   build  verify the pinned Rust toolchain, fetch and verify the corpus (network:
#          crates.io only), prefetch every locked dependency closure, and plan
#          the producer backfill: sparse-index files of the closure crates, one
#          publish-time lockfile per release and feature mode, and their crates
#   check  unit tests against hand-computed expectations (no network, no builds)
#   run    cold baseline extraction for every configuration, fact derivation,
#          cold producer backfill of every planned release under every producer
#          profile (ROTE_PRODUCE_WORKERS, default 6, cargo -j ROTE_PRODUCE_JOBS,
#          default 3), then the v1, v2 and producer-backfill analyses; writes
#          results/<run-id>/
#   clean  remove build/ (downloads, Cargo state, extracted runs, facts)
#
# Each target then runs the same target in jvm/ (Java/Kotlin) and ts/
# (TypeScript/JavaScript); see their READMEs and ECOSYSTEMS below.
#
# RESUME=1 keeps configurations already extracted in build/ instead of
# re-running them cold. Use it only for development, not for reported runs.
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = uv run --locked --project . python -m rote00
RESUME ?= 0
# Additional ecosystems, each a self-contained harness with its own Makefile and
# mise.toml (run `mise trust && mise install` in each once). Set ECOSYSTEMS= to
# run the Rust harness alone.
ECOSYSTEMS ?= jvm ts

build:
	$(PY) toolchain
	$(PY) fetch
	$(PY) producer-plan
	$(foreach e,$(ECOSYSTEMS),$(MAKE) -C $(e) build &&) true

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v
	$(foreach e,$(ECOSYSTEMS),$(MAKE) -C $(e) check &&) true

run:
ifneq ($(RESUME),1)
	rm -rf build/runs build/facts build/producer/runs build/producer/facts
endif
	$(PY) extract
	$(PY) facts
	ROTE_RESUME=$(RESUME) $(PY) produce
	$(PY) analyze
	$(foreach e,$(ECOSYSTEMS),$(MAKE) -C $(e) run &&) true

clean:
	rm -rf build
	$(foreach e,$(ECOSYSTEMS),$(MAKE) -C $(e) clean &&) true
