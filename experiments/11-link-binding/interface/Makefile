# Experiment 11, risk 0 — analyzer-consumable interface proof. See README.md.
#
#   build  compile the audit shim and the ecosystem tools; producer side: generate
#          every interface artifact from experiment 00's producer inputs (JVM stub
#          jars, TS declaration bundles, Rust stub crates), with producer cost;
#          fetch + verify the TS consumers' own sources (network: codeload.github.com,
#          pinned sha256 in corpus/). Fails naming 00's make target when its
#          inputs are missing. Niced.
#   check  unit tests (hand-computed expectations), then each ecosystem's tool
#          checks against hand-written fixtures, including an audit self-test
#          (a client that reads a denied dependency file must be caught)
#   run    offline, sequential, niced: ground truth / baseline, client over
#          producer artifacts only (sandboxed + audited), comparison; writes
#          results/<utc>-<commit>/{summary.json,report.md,<eco>.json}
#   clean  remove build/ (results/ is kept)
.PHONY: build check run clean
.DELETE_ON_ERROR:

ECOSYSTEMS ?= jvm,ts,rust
PY = uv run --locked --project . python -m rote11i

build:
	nice -n 10 $(PY) build --only $(ECOSYSTEMS)

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v
	nice -n 10 $(PY) check --only $(ECOSYSTEMS)

run:
	$(PY) run --only $(ECOSYSTEMS)

clean:
	rm -rf build
