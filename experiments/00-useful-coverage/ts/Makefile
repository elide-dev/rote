# Experiment 00, TypeScript/JavaScript (npm) ecosystem. See README.md.
#
#   build  verify the pinned node/npm (ts/mise.toml), `npm ci` the pinned
#          compilers from tools/package-lock.json (no scripts), fetch the
#          corpus manifests at pinned commits (sha256-checked), admit every
#          selected registry tarball against its lockfile integrity, and lay
#          out each install tree; then the producer-backfill inputs: packuments
#          of every closure package, each release's producer plan
#          (publish-time-max-v1) and every tarball those plans need, admitted
#          against packument integrity. Network: nodejs.org (mise, once),
#          raw.githubusercontent.com, registry.npmjs.org.
#   check  unit tests with hand-computed expectations, and the extractor over
#          the hand-written fixture under tests/fixture (needs build; offline)
#   run    offline: cold baseline extraction of every configuration, facts,
#          producer backfill of every corpus release under every producer
#          profile, then the analysis (producer-backfill store, primary, and
#          leave-one-project-out, secondary); writes results/<run-id>/.
#          ROTE_PRODUCE_WORKERS (default 4) bounds producer parallelism.
#   clean  remove build/ and tools/node_modules
#
# Every command runs under `mise exec` from this directory so ts/mise.toml
# selects the toolchain; rote00 (one directory up) is imported read-only.
.PHONY: build check run clean
.DELETE_ON_ERROR:

MISE ?= mise exec --
PY = PYTHONPATH=.. $(MISE) uv run --locked --project . python -m rotets

build:
	$(PY) toolchain
	$(PY) tools
	$(PY) fetch
	$(PY) registry

check:
	PYTHONPATH=.. $(MISE) uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	rm -rf build/runs build/facts build/producer/out build/producer/trees
	$(PY) extract
	$(PY) facts
	$(PY) produce
	$(PY) analyze

clean:
	rm -rf build tools/node_modules
