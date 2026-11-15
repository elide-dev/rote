# Experiment 05 — trust acceptance, freshness, and operational failure. See README.md.
#
#   build  check the pinned environment (uv.lock: cryptography), derive the trust
#          workload from experiment 00's facts (offline; fails if 00 has not been
#          run) and generate local Ed25519 test keys under build/keys
#   check  unit tests: RFC 9162 proofs vs brute force, hand-checked acceptance
#          fixtures (client vs independent oracle vs literal expectations),
#          purge scope, rule mutations that must be caught (no 00 facts needed)
#   run    fixtures again, split-view trials, purge scope on 00's digests, the
#          candidate simulations; writes results/<utc>-<commit>/{summary.json,report.md}
#   clean  remove build/ (workload, test keys)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice uv run --locked --offline --project . python -m rote05

build:
	nice uv sync --locked --project .
	$(PY) build

check:
	nice uv run --locked --offline --project . python -m unittest discover -s tests -t . -v

run:
	$(PY) run

clean:
	rm -rf build
