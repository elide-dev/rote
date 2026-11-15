# Experiment 04 — incremental invalidation. See README.md.
#
#   build  convert experiment 00's facts into workload-v1 (offline; fails if 00
#          has not been run) and write build/workload/manifest.json
#   check  convergence tests on hand-checked fixtures (no 00 facts needed)
#   run    real-workload transition sequences: every strategy against the clean
#          rebuild after every transition; writes results/<utc>-<commit>/
#   clean  remove build/ (prepared workload)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice -n 10 uv run --locked --project . python -m rote04

build:
	$(PY) workload

check:
	nice -n 10 uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	$(PY) run

clean:
	rm -rf build
