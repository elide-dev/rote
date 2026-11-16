# Experiment 12 — shard layout and cold path. See README.md.
#
#   build  build the Rust engine twice (SHA-256 with ARMv8 instructions, and
#          SHA-256 in software; -j 4, niced, locked crates from the local Cargo
#          cache), reproduce 00's sampled queries and expected answers from each
#          00 harness (read-only import), then build the paged and whole-release
#          stores (dictionary training included). Fails naming the make target
#          to run when 00's inputs are missing.
#   check  unit tests against hand-computed expectations (Python and Rust), then every query of
#          every ecosystem answered by both layouts and compared with 00's
#          expected answers, tamper rejection, and a determinism rebuild
#   run    offline, single-threaded and niced: cold (no manifest / cached
#          manifest) and warm latency per ecosystem and operation for both
#          layouts and every hash backend; writes results/<utc>-<commit>/
#   clean  remove build/ (engine, workloads, stores)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice uv run --locked --project . python -m rote12
# ONLY=jvm (comma-separated) limits workload, store and check to some ecosystems.
ONLY ?=
comma := ,
ECOS = $(subst $(comma), ,$(ONLY))
CARGO = cd engine && nice cargo build --release --locked --offline -j 4

build:
	$(CARGO) --target-dir "$(CURDIR)/build/cargo-hw"
	$(CARGO) --target-dir "$(CURDIR)/build/cargo-soft" --features soft-sha
	$(PY) workload $(ECOS)
	$(PY) store $(ECOS)

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v
	cd engine && nice cargo test --release --locked --offline -j 4 --target-dir "$(CURDIR)/build/cargo-hw"
	$(PY) check $(ECOS)

run:
	$(PY) run

clean:
	rm -rf build
