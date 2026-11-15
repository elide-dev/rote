# Experiment 02 — storage layout and edit amplification. See README.md.
#
#   build  prepare the workload from experiment 00's facts (offline; fails if
#          00 has not been run) and write build/workload/manifest.json
#   check  unit tests on small hand-checked fixtures (no 00 facts needed)
#   run    encode every unit under every candidate layout, verify lookups
#          against the oracle, measure size/lookup/edit cost; writes
#          results/<utc>-<commit>/{summary.json,report.md}
#   clean  remove build/ (prepared workload)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = uv run --locked --project . python -m rote02

build:
	$(PY) workload

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	$(PY) run

clean:
	rm -rf build
