# Experiment 10 — context factoring. See README.md.
#
#   build  check that experiment 00's stored facts exist for every ecosystem
#          (Rust, JVM, TypeScript); fails naming the make target that builds them.
#          No network, no extraction.
#   check  unit tests against hand-computed expectations (no 00 inputs needed)
#   run    factor every release seen under >= 2 contexts into items and edges,
#          measure invariance, attribute causes, size witnesses and interface
#          classes, evaluate the plan gate (UNSCORED while the contract is a
#          draft); offline, niced, WORKERS processes (default from the config, 4);
#          writes results/<utc>-<commit>/{summary.json,report.md,releases.json.zst}
#   clean  remove build/ (nothing else is regenerable state; results/ is kept)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = uv run --locked --project . python -m rote10
ONLY ?= rust,jvm,ts
WORKERS ?=

build:
	$(PY) inputs --only $(ONLY)

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	nice -n 10 $(PY) run --only $(ONLY) $(if $(WORKERS),--workers $(WORKERS))

clean:
	rm -rf build
