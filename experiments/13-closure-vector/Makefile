# Experiment 13 — closure vector. See README.md.
#
#   build  registry/cache side, offline except the sample fetch: published tables
#          (Rust release rows from 00's registry index cache and unpacked
#          manifests, build-script outputs from 00's producer runs; JVM direct
#          dependency modules and multi-release versions from 00's producer;
#          TypeScript entries, import labels, globals and reference libs from
#          00's producer, compiler lib tables), client files and ground truth
#          per 00 configuration, lock-only configurations, release manifests and
#          closure manifests over 12's paged store; then the real-lockfile
#          sample (NETWORK: static.crates.io, index.crates.io,
#          raw.githubusercontent.com; pinned files are sha256-verified).
#          Fails naming the make target when 00's or 12's inputs are missing.
#   check  unit tests against hand-computed expectations, then every manifest
#          verifies, tampering is rejected, manifests and the merged name index
#          recompute from the lock, rebuilds are deterministic and every
#          captured query answers as 00 expected
#   run    offline, single process, niced: lock-only establishment (audited),
#          manifest open and tier-3 assembly, cold queries with the network
#          model, subtree sharing on the corpus and the sample; writes
#          results/<utc>-<commit>/{summary.json,gate.json,report.md,samples.jsonl.zst}
#   clean  remove build/ (results/ is kept)
.PHONY: build check run clean
.DELETE_ON_ERROR:

# The harness is stdlib Python and launches no tools (only `git rev-parse`/`status`
# for the run record, with PATH as its whole environment).
PY = nice -n 10 uv run --locked --project . python -m rote13
ONLY ?= rust,jvm,ts

build:
	$(PY) build --only $(ONLY)
	$(PY) fetch

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v
	$(PY) check --only $(ONLY)

run:
	$(PY) run --only $(ONLY)

clean:
	rm -rf build
