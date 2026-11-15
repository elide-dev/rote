# 03 — Lazy selections versus materialized normalization

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

When does computing a history-independent normalized root save useful work over
queries on an exact selected view? The pilot may ship without a normalizer.

## Inputs and comparisons

Use identical admitted units/layers, contexts, policies, coverage, and queries.
Compare lazy SelectionRoot-bound execution with eager normalization plus queries,
including repeated queries and independently produced selections that converge
on equal facts. Preserve separate derivation receipts in both approaches.

## Cases and measurements

Exercise overlapping projections, duplicate facts, conflicting singleton claims,
different input orders, distinct dependency instances, cyclic groups with explicit
local references, unsupported schemas, exclusions, and partial coverage. When
normalization is implemented, compare its results and roots across permutations
and clean/incremental histories under the same profile. Both approaches must
answer supported queries equivalently; lazy views make no normalized-root claim.

Measure initial latency, bytes read and rewritten, merge/conflict work, dictionary
rebuilding, derivation storage, cache reuse, repeated-query break-even, and
withdrawal-driven recomputation. Distinguish byte equality from authority and
semantic applicability. An optional formal proof can target one finite reference
algorithm; report its exact assumptions and effort separately from performance.

## Acceptance and handoff

Predeclare the workloads expected to benefit. Recommend retaining lazy views if
normalization never pays back within those workloads. If it does, identify the
specific consumer and scope; do not require global normalization everywhere.

Dependencies: logical fixtures can start independently; cost comparisons use
00–02 inputs and profiles. References: SEL-1–SEL-11, MERKLE-9–MERKLE-13, PROOF-5.
