# Rote experiments

These experiments test the costly assumptions behind Rote 0.11. **Each
implemented experiment's README and BRIEFING status line give its state.
`00-useful-coverage` has a frozen contract and a scored result in `evidence/`.
Experiments 01–16 have draft contracts and unscored runs. No experiment has
accepted results.** Decisions and spec gaps raised so far are collected in
[OPEN-QUESTIONS.md](OPEN-QUESTIONS.md). The shared runner's own tests use
temporary fixtures.

Start with `00-useful-coverage`, build the smallest core needed for
`09-end-to-end-pilot`, and implement other comparisons when their capabilities
are in scope. Numbering is stable execution order, not a promise that all ten
must be implemented before a pilot.

## Run from the repository root

Use the repository's mise environment and pinned uv/Python tooling, plus GNU Make
(3.81 or newer). Experiment implementations may use any language. The dispatcher
uses `mise exec` inside each experiment, so root and experiment-local toolchain
configuration apply. Install and trust the intended configurations before running;
the runner does not select compiler versions for you.

```sh
mise run experiments-list       # list briefings and implementation status
mise run experiments-validate   # validate structure and test the shared runner
mise run experiments-build      # build implemented experiments
mise run experiments-check      # build, then correctness-check implementations
mise run experiments            # build, check, run each implementation in order

mise exec -- make -C experiments run ONLY=01-canonical-codecs
mise exec -- make -C experiments run ONLY="00-useful-coverage 09-end-to-end-pilot"
mise exec -- make -C experiments run REQUIRE_IMPLEMENTED=1
mise exec -- make -C experiments clean
```

`make -C experiments` also works directly when mise tools are already on PATH.
`ONLY` takes exact directory names. Unknown names and malformed directories fail.
The suite runs sequentially in numeric order and stops at the first failure;
`run` performs **build → check → run** for each implemented experiment. `check`
performs build → check. A failing build or check prevents that experiment's run
and all later experiments. Suite execution does not infer dependency graphs:
each experiment must check that its required inputs and prerequisite evidence exist.

A directory without a Makefile is reported as **SKIP: briefing only**. An entirely
unimplemented suite exits successfully for scaffolding use but explicitly states
that nothing ran; this is not evidence of conformance or performance.
`REQUIRE_IMPLEMENTED=1` rejects missing implementations in the selected set before
running any of it. CI validates briefings and tests the runner; it does not run
benchmarks or treat skipped experiments as measurements.

## Experiment index

| Directory | Question |
| --- | --- |
| [00-useful-coverage](00-useful-coverage/BRIEFING.md) | Does exact-context reuse avoid enough real work? |
| [01-canonical-codecs](01-canonical-codecs/BRIEFING.md) | Does strict Bebop earn its custom implementation cost against canonical Cap'n Proto? |
| [02-storage-layout](02-storage-layout/BRIEFING.md) | Which deterministic layout meets lookup and update budgets with the least machinery? |
| [03-selection-and-normalization](03-selection-and-normalization/BRIEFING.md) | When does materializing a normalized root repay its cost? |
| [04-incremental-invalidation](04-incremental-invalidation/BRIEFING.md) | Can updates and withdrawals converge with a clean rebuild? |
| [05-trust-and-freshness](05-trust-and-freshness/BRIEFING.md) | Can the acceptance and refresh control plane meet operational budgets? |
| [06-query-execution](06-query-execution/BRIEFING.md) | When do SIMD or aligned buffers improve complete queries? |
| [07-search-projections](07-search-projections/BRIEFING.md) | Which search modalities deliver useful results at acceptable maintenance cost? |
| [08-evolution-and-compatibility](08-evolution-and-compatibility/BRIEFING.md) | How small can the supported version/context/capability matrix remain? |
| [09-end-to-end-pilot](09-end-to-end-pilot/BRIEFING.md) | Does the complete bounded product earn a proceed decision? |
| [10-context-factoring](10-context-factoring/BRIEFING.md) | How much of each release's facts is invariant across contexts, and why does the rest vary? |
| [11-link-binding](11-link-binding/BRIEFING.md) | Can producer facts bind soundly to any consumer resolution, and can consumers index only their own code? |
| [12-shard-layout](12-shard-layout/BRIEFING.md) | Do item-addressed, independently verified pages fix the cold query path? |
| [13-closure-vector](13-closure-vector/BRIEFING.md) | Can a lockfile map to a mostly pre-assembled closure manifest with near-zero client setup? |
| [14-usage-sites](14-usage-sites/BRIEFING.md) | Can closure-wide usage sites be answered from producer shards alone? |
| [15-time-to-ready](15-time-to-ready/BRIEFING.md) | How much faster is a consumer ready than with rust-analyzer, JDT LS or tsserver? |
| [16-demand-scaling](16-demand-scaling/BRIEFING.md) | Does consumer cost scale with what it uses, not with dependency size? |

Experiments 10–15 implement [PLAN-consumer-impact.md](PLAN-consumer-impact.md):
consumers index only their own code, and every dependency fact comes from
producer metadata.

## Contract for a future implementation

Keep the briefing and add a `Makefile` with these phony targets:

| Target | Contract |
| --- | --- |
| `build` | Reproducibly build the implementation and necessary local fixtures; fail on missing dependencies. |
| `check` | Run correctness checks against independent expected results or references; nonzero on disagreement. |
| `run` | Execute the explicitly configured workload and write raw results plus a report; fail on execution or integrity errors. |
| `clean` | Remove only regenerable outputs owned by this experiment. |

Invoke the language's normal build system from those targets. Pin additional
toolchains in root mise config when shared, or a local `mise.toml` and lockfile
when experiment-specific. Keep compiler/library versions and input manifests
reproducible. Do not add a stub Makefile that claims success without performing
the work. Implementation files without a Makefile fail scaffold validation.

Put generated files under the experiment's ignored `build/` and raw captures under
its ignored `results/`. Commit selected, reviewed evidence separately (for example
`evidence/<run-id>/`) when a decision is ready; never overwrite earlier evidence.
`clean` must preserve briefings, source, input manifests, and committed evidence.
No external publication, cloud writes, corpus upload, or live trust-infrastructure
mutation is implied by running the suite. Default fixtures and services should
be local; document any required network access and preexisting corpus downloads.

## Evidence shared by every experiment

Before a scored run, record the hypothesis, exact comparison, workload, budgets,
acceptance thresholds, and interpretation of a negative result. Use a versioned
configuration; revise it explicitly rather than changing criteria after results.
Each run must record:

- Source commit, toolchain and library versions, OS/hardware/runtime, enabled CPU
  features, profile/schema/recipe identities, input digests, seed, and commands.
- Exact operation semantics and coverage, workload sizes, repetitions, cache
  conditions, limits, timing boundaries, and concurrent/background work.
- Correctness verdicts and reference outputs independently of performance.
- Raw samples, distributions and tails, allocation/peak memory, storage and
  transfer bytes, initialization/conversion/validation costs, and failures where
  relevant. Report unimplemented comparisons as unmeasured.
- A concise decision: **proceed, retain baseline, narrow, redesign, or stop**, with
  limitations and the supported claim. No numerical result is implied today.

A valid measurement can reject a hypothesis; record that negative result without
calling it a broken benchmark. A scored pilot that misses its predeclared launch
criteria must not be labeled accepted. Synthetic fixtures exercise correctness
and extremes; useful ecosystem coverage requires real projects and actual build
contexts. Performance comparisons must preserve requested semantics and account
for missing coverage and fallback work.

## Specification

Read the [launch profile](https://elide-dev.github.io/rote/#bounded-launch-profile),
[experiment program](https://elide-dev.github.io/rote/#experiment-program), and
[local specification source](../spec/index.bs). The spec is normative; briefings
explain how to gather evidence and can propose changes without silently adopting
them. Existing public admission, authorization, and lifecycle rules still apply.
