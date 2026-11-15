# Experiment 09 — bounded end-to-end pilot. See README.md.
#
#   build  check prerequisites (00 facts and evidence, 01 Bebop driver, 02/03/04/05
#          sources, 06 engine), sync the locked Python environment (cryptography
#          for 05's acceptance path; offline once cached), generate local Ed25519
#          test keys, and build the pilot store: inventory, decl trees, Bebop leaves
#          (offline; fails naming the experiment to run first)
#   check  unit tests on hand fixtures, then the end-to-end subset: answers equal
#          00's answer() and refusal paths (withdrawn, stale, unsupported) behave
#   run    the full pilot on 00's corpus: codec verification, trust acceptance,
#          lazy views, three operations (00's queries), scripted lifecycle,
#          maintenance sequence; writes results/<utc>-<commit>/
#   clean  remove build/ (store, keys, trace, intermediate stage outputs)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice -n 10 uv run --locked --offline --project . python -m rote09

build:
	uv sync --locked --offline --project . || uv sync --locked --project .
	$(PY) build

check:
	nice -n 10 uv run --locked --offline --project . python -m unittest discover -s tests -t . -v
	$(PY) check

run:
	$(PY) run

clean:
	rm -rf build
