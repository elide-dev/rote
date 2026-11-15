# Experiment 03 — lazy selections versus materialized normalization. See README.md.
#
#   build  encode one source layer per (producer configuration, unit) from
#          experiment 00's facts (offline; fails if 00 has not been run) and
#          write build/sources/{objects.pack,objects.idx.json,manifest.json}
#   check  unit tests on hand-checked and seeded synthetic fixtures (no 00 facts)
#   run    lazy vs normalized queries, normalization cost, convergence,
#          withdrawals and history replay on every 00 configuration; writes
#          results/<utc>-<commit>/{summary.json,report.md,configs.json.zst,samples.json.zst}
#   clean  remove build/ (encoded sources)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice uv run --locked --project . python -m rote03

build:
	$(PY) workload

check:
	nice uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	$(PY) run

clean:
	rm -rf build
