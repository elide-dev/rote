# 06 — Direct scalar queries, SIMD, and compute buffers

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

Which complete query workloads benefit from SIMD or aligned materialization?
Keep scalar column access as the reference and an available execution path.

## Inputs and comparisons

Use the same admitted canonical leaves, selected contexts, and exact predicates.
Compare direct scalar scans, implemented SIMD scans, and optional Arrow or native
aligned buffers. Include single cold queries and repeated warm queries, tiny and
large leaves, low/high selectivity, dictionary predicates, and supported postings.
Missing kernels or compute-layout implementations remain unmeasured.

## Correctness and measurements

Check batch/accessor results against decode-then-project and scalar execution.
Cover unaligned starts, empty/single-row inputs, vector-width boundaries/tails,
truncation, unsigned high bits, offset overflow, missing versus empty fields,
admitted NaNs/signed zeros, dictionary ID collisions, row-mask mismatches, storage
lifetimes, and stale buffers. Define arithmetic and comparison semantics first.
No overread or weaker canonical validation is permitted.

Measure validation, decompression, conversion, predicates, selected-value reads,
allocation, peak memory, and total query latency. Record runtime/CPU features,
batch sizes, alignment, and materialization break-even. Include intended constrained
clients; use SVM as the performance target when evaluating truffledata and retain
JVM correctness. Numerical ranking policies belong to the search profile.

## Acceptance and handoff

Set workload-specific budgets before scoring. Keep an optimization only if exact
results agree and its total cost improves the targeted workload. Record losses
and cases with no break-even. Never alter canonical bytes or require a general
vector engine merely to expose useful batch views.

Dependencies: executable column schemas from 01–02 and query traces from 00.
References: QUERY-1–QUERY-11, PERF-5, PERF-8, ENC-18–ENC-22.
