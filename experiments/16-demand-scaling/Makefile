# Experiment 16 — demand scaling. See README.md.
#
#   build  11's JVM producer side at the pin (re-run into build/l11, as 14 does);
#          the demand store: every 11 shard re-cut into verified pages addressed
#          by class, member name, member key, simple name, declaration, export
#          name, site and target (registry side). No network.
#   check  unit tests (hand-computed), then the demand binder against 11's own
#          whole-shard binder on sampled sites of every JVM configuration, and
#          declarations by key against the shards
#   run    offline, niced: whole vs demand clients, each scenario a fresh process
#          (corpus workload, dependency size ladder, fraction used); the kotlinc
#          lazy-classpath measurement (elide kotlinc); results/<utc>-<commit>/
#   clean  remove build/ (results/ is kept)
.PHONY: build check run clean
.DELETE_ON_ERROR:

PY = nice -n 10 uv run --locked --project . python -B -m rote16

build:
	$(PY) build

check:
	uv run --locked --project . python -B -m unittest discover -s tests -t . -v
	$(PY) check

run:
	$(PY) run

clean:
	rm -rf build
