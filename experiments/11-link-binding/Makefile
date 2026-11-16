# Experiment 11 — link binding. See README.md.
#
#   build  producer side only, from experiment 00's stored producer outputs (round 2:
#          Rust feature-delta re-extraction with 00's cached crates, ~2 CPU-hours cold,
#          round 3: Rust interface slices and pairwise tables, ~1.2 CPU-hours more,
#          resumable):
#          intrinsic shards, condition classes, interface tables and witnesses
#          (Rust, JVM, TypeScript), client configurations, JVM pairwise binding
#          tables (javac + 00's RoteIndex, pinned JDK) and TypeScript global
#          merge tables (00's pinned TypeScript, pinned Node); fails naming the
#          make target that builds missing inputs. Offline; niced.
#   check  unit tests against hand-computed expectations (no 00 inputs needed)
#   run    client side: bind every consumer configuration of 00 under the audit
#          (table lookups only), then the soundness replay against each
#          consumer's own facts; gate evaluated UNSCORED while the contract is a
#          draft; offline, niced, WORKERS processes (default from the config, 4);
#          writes results/<utc>-<commit>/{summary.json,report.md,units.json.zst}
#   clean  remove build/ (results/ and interface/ are kept)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = uv run --locked --project . python -m rote11
ONLY ?= rust,jvm,ts
WORKERS ?=

build:
	$(PY) inputs --only $(ONLY)
	nice -n 10 $(PY) build --only $(ONLY) $(if $(WORKERS),--workers $(WORKERS))

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v

run:
	nice -n 10 $(PY) run --only $(ONLY) $(if $(WORKERS),--workers $(WORKERS))

clean:
	rm -rf build
