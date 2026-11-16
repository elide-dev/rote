# 11 — Link binding

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md). Defined by sections 2, 5 and 7
of [PLAN-consumer-impact.md](../PLAN-consumer-impact.md).

## Question and decision

Can producer facts, stored once per release and bound to a consumer's
resolution by a link step that only looks up published tables, reproduce what
the consumer would extract itself, without analysing any dependency on the
client? Experiment 00 keyed facts on whole resolved contexts, so producer facts
were correct but rarely applicable. Experiment 10 showed that facts factor into
condition-annotated items and slot-form edges. Decide, per ecosystem and fact
part, whether symbolic edges, interface tables, witnesses and pairwise binding
tables bind enough of a consumer's closure soundly, and which causes the rest.

## Inputs and comparisons

- Producer side, from experiment 00's producer-backfill stores only: Rust
  producer profiles (facts, raw rustdoc JSON, run records, unpacked registry
  sources), JVM producer variants, TypeScript producer profiles and manifests.
  Producer-side extraction may be extended (registry work), offline from 00's
  cached artifacts.
- Client side: each 00 consumer configuration's lock-level inputs (resolved
  units and edges, features and target, multi-release selection and
  `--release`, TypeScript version, resolution and lib files). The client reads
  published shards and tables only; an audit hook records every file it opens.
- Ground truth: each consumer's own facts for every dependency unit, per part.

## Cases and measurements

Per ecosystem and part: bound-but-different facts, binder completeness claims
violated, fact-level and unit-level coverage, unbound facts by cause, binder
CPU per configuration, files opened by the client outside published tables.
Pairwise binding tables: how many the corpus needs, how many a registry would
enumerate, build CPU and size where built. JVM: the classpath-mismatched
dependency pairs where 00 rejected producer references.

## Acceptance and handoff

Gate from the plan: 0 bound-but-different; dependency units analysed on the
client 0; declaration and export coverage at least 0.99 of closure units;
bound reference edges at least 0.95 (Rust 0.90), the rest reported unbound;
JVM classpath-mismatched reference pairs (21 of 28 differing in 00) 0
differing after binding. Freeze the contract before scoring. Hand experiment 12
the shard and table layouts and experiment 13 the client inputs a lock-only
closure vector must carry. The analyzer-consumable interface proof (plan
section 7, risk 0) lives under [`interface/`](interface/).

Dependencies: experiments 00 (producer-backfill stores, consumer facts) and 10.
References: FLOW-3, FLOW-4, MODEL-8, and the plan's sections 2.1, 2.2 and 7.
