# 10 — Context factoring

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md). Defined by section 5 of
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md).

## Question and decision

Can a release's facts be stored once, independent of the consumer context they
were extracted under, with the context-dependent remainder expressed as
condition predicates and symbolic edges with bounded witnesses? Experiment 00
keyed every fact on a whole resolved context and stored a per-unit monolith,
so one differing transitive version discarded an entire unit. Decide whether
intrinsic per-item shards are supported by the data per ecosystem and fact
part, and whether Rust references must be narrowed (plan section 7, risk 1)
before experiment 11 builds a binder.

## Inputs and comparisons

- Experiment 00's stored facts only, no new extraction: Rust consumer
  configurations and producer-backfill profiles, JVM consumer configurations
  and producer variants, TypeScript consumer configurations and producer
  profiles. Every release seen under at least two contexts is analysed.
- The context inputs 00 already recorded: features and cfgs, target, build-script
  outputs, env reads, resolved dependency releases (Rust); JDK release,
  multi-release selection, classpath, sources jar (JVM); compiler version,
  module resolution and modes, `lib`, `@types/node` and environment packages,
  resolved dependencies, program membership (TypeScript).
- A context-free identity for items (path, kind, source span) and edges
  (source site, symbolic target), defined in the contract, compared in raw form
  and in slot form (dependency releases replaced by import slots).

## Cases and measurements

For each release and fact part: the share of identities invariant across all
its contexts (raw bytes and slot form), presence-only variation, and the cause
of every varying identity (condition, dependency version, globals/lib,
platform, augmentation, compiler version, generated code, environment,
artifact, confounded, unexplained). Extractor artifacts are fixed by a stated
normalization or set aside and counted. Witness sizing for edges whose target
varies by dependency release, separating Rust path references from
type-dependent ones as far as source text allows. Interface-class collapse per
dependency and per (release, dependency) pair. Run time and memory.

## Acceptance and handoff

Gate from the plan: at least 90% of items context-invariant and at least 95%
of the rest explained by a condition or a witness over a bounded item set,
per ecosystem and per fact part. Confounded and unexplained facts never count
as explained. Freeze the contract before scoring. Hand experiment 11 the
identity definitions, the condition vocabulary that explained the variation,
witness sizes and the number of pairwise binding classes per release.

Dependencies: experiment 00's producer-backfill runs (Rust, JVM, TypeScript).
References: FLOW-3, FLOW-4, MODEL-8, and the plan's sections 2.1 and 7.
