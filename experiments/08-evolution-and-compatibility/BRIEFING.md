# 08 — Bounded schema, context, and capability evolution

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so every run is UNSCORED.** No accepted results. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

Can the supported schema/context/recipe/resolution/operation matrix remain small
enough to operate while clients and analyses evolve? Name supported combinations;
do not imply every combination works.

## Inputs and comparisons

Use at least two explicit schema/profile and client capability versions, a resolver
upgrade, immutable historical artifact inputs, and a versioned support/retirement
policy. Compare a minimal supported matrix with each proposed expansion. Include
producer or native adapters only when they have an identified consumer.

## Cases and measurements

Exercise unknown schema relay versus interpretation, new type forms, immutable
schema identities, linked enrichment versus replacement, mixed client versions,
retirement while older clients remain, incompatible embedding generations if
enabled, and capability backfill over historical inputs. Include rollback to a
still-supported configuration without accepting withdrawn data.

Check supported query semantics, explicit unsupported results, coverage, and
clean/incremental agreement. Measure stored variants, duplicate production,
migration/backfill time, validation/test matrix size, refresh work, and adapter
losses. A client accepting a file does not establish semantic compatibility.
When proof claims are made, ensure their coverage changes with the capability.

## Acceptance and handoff

Predeclare support windows, maximum supported combinations, and migration budgets.
Reject expansions without a consumer or whose maintenance costs exceed budget.
Publish the concrete compatibility inventory for 09; preserve exact identities
and explicit gaps instead of silently substituting a nearby variant.

Dependencies: 00's launch scope; 04's update oracle. References: EXTEND-1–EXTEND-6,
FRESH-2, PROOF-7, PROOF-11, INTEROP-1–INTEROP-5, DEC-7, LAUNCH-5.
