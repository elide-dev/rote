# Experiment 15 — headline run: time to ready. See README.md.
#
#   build  no client work, no timing: 14's 11 snapshot must be at its pin; 11/interface
#          is extracted at HEAD into build/l11i and its producer side re-run there
#          (network: codeload.github.com for the TS consumers' sources, pinned sha256);
#          the query set with ground truth from 00's local facts and 14's truth; link-input
#          bytes per release; client kits (fresh clones + lockfile inputs) and own-code
#          ground truth; baseline inventories, Cargo registry clones and the pinned
#          Eclipse JDT LS (network: download.eclipse.org, sha256-verified). Fails naming
#          the make target when 00, 12, 13 or 14 inputs are missing. Niced.
#   check  unit tests (hand-computed expectations), then data checks: query sets carry
#          ground truth, kits name no dependency location, the audit self-test (a
#          sandboxed client that reads a dependency file is refused and counted), pins.
#   run    offline, sequential, niced: per configuration the Rote client (sandboxed and
#          audited, tiers 1 and 3) and the baseline (cold and warm), each repeated;
#          results/<utc>-<commit>/{summary.json,report.md,environment.json,raw/}
#   clean  remove build/ (results/ is kept)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice -n 10 uv run --locked --project . python -B -u -m rote15
ONLY ?= rust,jvm,ts
CONFIGS ?=
SKIP ?=

build:
	$(PY) build --only $(ONLY)

check:
	uv run --locked --project . python -B -m unittest discover -s tests -t . -v
	$(PY) check --only $(ONLY)

run:
	$(PY) run --only $(ONLY) $(if $(CONFIGS),--configs $(CONFIGS)) $(if $(SKIP),--skip $(SKIP))

clean:
	rm -rf build
