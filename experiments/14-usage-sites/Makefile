# Experiment 14 — cross-library usage sites. See README.md.
#
#   build  registry side, offline: extract experiment 11's code at the pinned commit
#          (rote14/l11.py PIN) into build/l11 and re-run its producer side there
#          (shards, interface tables, client inputs, JVM pairwise tables with the
#          pinned Corretto javac, TypeScript merge tables with the pinned Node;
#          allowlisted environment; skipped when already built at the pin); then
#          outbound reference shards, filters and the optional inbound index per
#          release; then ground truth and workload from 00's local facts and 12's
#          captured queries. Fails naming the make target when inputs are missing.
#   check  unit tests against hand-computed expectations, then: the split binder
#          equals 11's binder on every reference site of every configuration;
#          every key routes to its page and passes its filters; tampered pages,
#          proofs, manifests and filters are rejected; rebuilds are byte-identical
#   run    offline, single process, niced: link state, then every query cold and
#          warm under the client audit; comparison with ground truth; writes
#          results/<utc>-<commit>/{summary.json,report.md,queries.json.zst}
#   clean  remove build/ (results/ is kept)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice -n 10 uv run --locked --project . python -B -m rote14
ONLY ?= rust,jvm,ts

build:
	$(PY) build --only $(ONLY)

check:
	uv run --locked --project . python -B -m unittest discover -s tests -t . -v
	$(PY) check --only $(ONLY)

run:
	$(PY) run --only $(ONLY)

clean:
	rm -rf build
