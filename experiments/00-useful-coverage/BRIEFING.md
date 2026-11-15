# 00 — Useful coverage and reuse economics

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is frozen, so runs are scored. `evaluation-v2`, which tests partial answers, an
interface projection and published build-script outputs, is a draft; its
report is unscored.** No accepted results yet. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

Can exact-context public facts avoid enough local analysis to justify Rote?
Select one initial ecosystem, a bounded set of real build configurations, and
three operations. Start with declaration/documentation lookup, exported-name
prefix lookup, and exact-context references. Record an explicit profile revision
if evidence warrants narrowing or replacing an operation.

## Inputs and comparisons

- A reproducible sample of real dependency closures, exact artifact digests,
  actual build configurations, and artifact-admission evidence. Keep private
  context private; package popularity is not admission evidence.
- An identified local extraction/query baseline and independent expected answers
  for the three operations. Include multiple configurations of the same project.
- Exact-context reuse versus local recomputation. A sufficient context projection
  is a separate candidate only when its semantic justification is specified.

## Cases and measurements

Include missing signatures/matches, generated inputs, flags/features, targets,
duplicate dependency instances, unsupported facets, and newly required context
variants. Count admission, applicability, and operation coverage separately.
Keep refused artifacts, partial results, and local fallback in the denominator.
Measure context fragmentation, avoided extraction time, cold/warm query latency,
transfer/validation, corpus production, storage, and refresh costs. Package counts
and byte-level cache hits are not sufficient measures of usefulness.

## Acceptance and handoff

Record minimum useful coverage and avoided work, maximum latency and resource
budgets, corpus selection, and baseline versions before scoring. Publish the
launch-profile input manifest and expected query results for experiment 09.
If economics fail, recommend narrowing, redesign, or stopping rather than relaxing
context soundness. Synthetic datasets alone cannot pass this experiment.

Dependencies: none; this chooses the pilot's scope. References: FLOW-1–FLOW-5,
LAUNCH-1–LAUNCH-2, and the useful-coverage section of the spec.
