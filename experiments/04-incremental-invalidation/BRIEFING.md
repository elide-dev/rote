# 04 — Incremental convergence and derived-state invalidation

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

Can selective updates and capability backfills retain the clean rebuild's facts,
bindings, and answers? Establish conservative recomputation as the reference;
adopt finer reuse only when it preserves correctness and reduces measured cost.

## Inputs and comparisons

Use a versioned trusted-artifact inventory, controlled edit/resolver sequences,
exact dependency contexts, and derivation inventories. Compare a clean rebuild,
whole-unit/view invalidation, and any implemented selective strategy. Include
only derived representations enabled by the tested profile.

## Required adversarial cases

- A previously unresolved reference resolves after a declaration or capability
  appears: there was no old target edge to traverse during invalidation.
- Removal or replacement of a resolved target; changed dependency binding;
  documentation/source mapping changes despite reusable semantic payloads.
- Interrupted campaigns, retries, duplicate demand, stale completions, out-of-order
  jobs, and a resolver/schema/recipe upgrade over historical artifacts.
- Withdrawal or authorized purge during indexing, querying, or pagination;
  shared content with independent admitted derivations; stale cache restoration.

## Measurements and acceptance

Compare logical facts, postings, exact query results, source coordinates, and
coverage with the clean oracle after each completed transition. No stale match
or false completeness claim is acceptable. Measure invalidation fan-out,
recomputed bytes/work, update lag, foreground interference, and peak resources.
Predeclare cost budgets; a selective mismatch rejects that optimization. Keep
conservative invalidation when it meets the budget. If no strategy meets it,
narrow the workload or redesign rather than silently retaining stale results.

Dependencies: fixture-level tests can start early; real workload costs use 00 and
the chosen codec/layout. References: CHANGE-1–CHANGE-8, EXTEND-1–EXTEND-6,
FLOW-7–FLOW-8, FRESH-3–FRESH-4, SEARCH-19–SEARCH-27, LAUNCH-3–LAUNCH-4.
