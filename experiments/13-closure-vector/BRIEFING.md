# 13 — Closure vector

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md). Defined by section 3 and
section 5 (item 13) of [PLAN-consumer-impact.md](../PLAN-consumer-impact.md).

## Question and decision

Can a consumer that indexes only its own code reach its whole dependency
closure through a mostly pre-assembled "vector": a closure manifest computed
from its lockfile and public producer outputs alone? Decide whether lock-only
context establishment, subtree-keyed closure manifests with three assembly
tiers, and the one-round-trip cold path proceed as the client composition
model for experiment 15, need narrowing (per-profile latency gates, prefetch,
more published producer tables), or are redesigned.

## Inputs and comparisons

- **Consumers:** experiment 00's configurations (Rust, JVM, TypeScript), with
  only what a client holds: its own lockfile and manifests (Cargo.lock and
  Cargo.toml; a resolved Maven lock or an Elide lock; package-lock.json and
  compiler options). Gradle was removed from the experiments by decision
  (2026-11-16).
- **Published tables** (registry side, derived from 00's registry metadata and
  producer backfill): release rows, build-script outputs, dependency modules,
  multi-release versions, entry resolution, import labels, globals, compiler
  lib tables. Shards: 12's paged store (release roots as signed-root stand-ins)
  and 11's shards (referenced by digest).
- **Ground truth:** 00's planner output per configuration (Cargo's unit graph,
  Maven/Elide resolution, the TypeScript planner) and 00's baseline and
  context-establishment CPU; 00's sampled queries and expected answers as
  captured by 12; 11's TypeScript merge keys.
- **Real lockfiles:** a pinned sample of public Cargo.lock (published binary
  crates), package-lock.json files beyond 00's corpus
  ([`corpus/lockfiles-v1.toml`](corpus/lockfiles-v1.toml)); network only in
  `build`.

## Measurements

Lock-only establishment CPU per configuration against 00's baseline and 00's
context establishment, its agreement with 00's planner per field, and an
audit of files opened and processes started. Closure manifest and merged name
index sizes; manifest verification and tier-3 assembly CPU. Cold query
latency (local work measured, network modeled at three profiles) at cached
manifest, tier 1 and tier 3. Subtree-node sharing and tier distribution on
the corpus and on the real sample, with store misses counted separately.

## Acceptance and handoff

Gates from the plan, set before the first run: client context establishment
≤ 0.1 of baseline CPU with a lockfile; tier-3 assembly ≤ 1 CPU-s per 500
releases; cold p95 ≤ 50 ms at tier 3 and ≤ 20 ms with a cached manifest,
including the modeled network; answers equal 00's expected answers; no
dependency file or tool touched; no tampered byte accepted. Results feed 14
(closure-wide references through manifests) and 15 (the headline run).

Dependencies: 00 (lockfiles, registry metadata, producer stores, baselines),
11 (shards, merge tables), 12 (paged store, captured queries). References:
plan sections 3, 4, 5 and 7 (risk 5, lock diversity).
