# Experiment 07 — search projections. See README.md.
#
#   build  project experiment 00's facts into lex-v1 search projections (offline;
#          fails if 00 has not been run) and write build/projections/manifest.json
#   check  index, reference and metric tests on hand-checked fixtures (no 00 facts)
#   run    real-corpus quality, exact-operation correctness, costs and maintenance
#          convergence; writes results/<utc>-<commit>/
#   clean  remove build/ (projections)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice -n 10 uv run --locked --project . python -m rote07

build:
	$(PY) project

check:
	nice -n 10 uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	$(PY) run

clean:
	rm -rf build
