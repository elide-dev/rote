# Experiment implementations are opt-in: a numbered directory becomes runnable
# when it provides a Makefile. Briefing-only directories are reported as skipped.
.DEFAULT_GOAL := run
.PHONY: all list validate build check run clean

ONLY ?=
REQUIRE_IMPLEMENTED ?= 0
RUNNER = uv run --locked --project .. python ../tools/experiments.py
OPTIONS = $(if $(ONLY),--only $(ONLY)) $(if $(filter 1,$(REQUIRE_IMPLEMENTED)),--require-implemented)

all: run

list validate build check run clean:
	@$(RUNNER) $@ $(OPTIONS)
