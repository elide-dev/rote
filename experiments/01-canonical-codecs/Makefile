# Experiment 01 — strict Bebop versus canonical Cap'n Proto. See README.md.
#
#   build  verify toolchains; export truffledata at the pinned commit; fetch pinned jars
#          (network: maven.elide.dev, repo.maven.apache.org, and github.com unless
#          TRUFFLEDATA_REPO names a local clone with the commit); generate the Cap'n Proto
#          schema; compile the truffledata codec + Java driver and the Rust driver
#          (Cargo resolves the locked crates from crates.io or the local Cargo cache)
#   check  unit tests against hand-computed expectations, then correctness of both
#          codecs against independent references (offline)
#   run    measurements on synthetic workloads and experiment-00 facts (offline);
#          writes results/<utc>-<commit>/
#   clean  remove build/
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = uv run --locked --project . python -m rote01
TD_JARS = build/jars
CP = $(shell ls $(TD_JARS)/*.jar 2>/dev/null | grep -v dsl-processor | tr '\n' ':')
DSL = $(TD_JARS)/truffle-dsl-processor-25.5.5-elide.28.jar:$(TD_JARS)/truffle-api-25.5.5-elide.28.jar

build:
	$(PY) fetch
	rm -rf build/classes && mkdir -p build/classes
	find build/truffledata/src/core/src/main/java build/truffledata/src/bebop/src/main/java -name '*.java' | sort > build/javac-sources.txt
	echo build/truffledata/src/bebop/tests/FixtureFiles.java >> build/javac-sources.txt
	find bebop-driver/src -name '*.java' | sort >> build/javac-sources.txt
	javac -nowarn -J-XX:ActiveProcessorCount=4 -proc:full -processorpath $(DSL) \
	  -cp "$(CP)" -d build/classes @build/javac-sources.txt
	cd capnp-driver && ROTE01_CAPNP_SCHEMA="$(CURDIR)/build/gen/pilot.capnp" \
	  CARGO_TARGET_DIR="$(CURDIR)/build/cargo-target" cargo build --release --locked -j 4

check:
	uv run --locked --project . python -m unittest discover -s tests -t . -v
	$(PY) check

run:
	$(PY) run

clean:
	rm -rf build
