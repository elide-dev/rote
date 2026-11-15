# Experiment 06 — query execution: scalar, SIMD, aligned materialization. See README.md.
#
#   build  build the Rust query engine (release; Cargo resolves the locked crates
#          from crates.io or the local Cargo cache; -j 4, niced)
#   check  encoder unit tests against hand-computed bytes, then every engine
#          variant and validator kernel on fixtures (no 00 facts needed, offline)
#   run    reproduce 00's sampled queries as canonical leaves (fails if 00 has not
#          run), correctness over every query, timed cold/warm complete queries;
#          writes results/<utc>-<commit>/{summary.json,report.md,samples.json.zst}
#   clean  remove build/ (engine target, trace, fixtures)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = uv run --locked --project . python -m rote06
ENGINE = build/cargo-target/release/rote06-engine

build:
	cd engine && CARGO_TARGET_DIR="$(CURDIR)/build/cargo-target" nice cargo build --release --locked -j 4

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v
	$(PY) fixtures
	mkdir -p build/check
	$(ENGINE) check build/fixtures/fixtures.json build/check/summary.json

run:
	$(PY) run

clean:
	rm -rf build
