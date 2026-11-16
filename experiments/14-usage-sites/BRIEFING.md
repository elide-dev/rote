# 14 — Cross-library usage sites

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md). Defined by section 2.3 and
section 5 (item 14) of [PLAN-consumer-impact.md](../PLAN-consumer-impact.md).

## Question and decision

Can a consumer that indexes only its own code answer "where is `D::f` used
across my closure (and my own code)?" from producer data alone: per-release
outbound reference shards partitioned by target, a compact per-release filter
of target hashes in the closure manifest, and experiment 11's binder deciding
which fetched edges bind to the consumer's resolved `D`? Decide whether
outbound shards plus filters proceed as the usage-site design for experiment
15, need narrowing (per-symbol filters, ecosystem-wide inbound postings, a
different slot granularity), or are redesigned.

## Inputs and comparisons

- **Producer data:** experiment 11's intrinsic shards (symbolic edges with
  witnesses and conditions), interface tables, client inputs, JVM pairwise
  tables and TypeScript merge tables, produced by 11's committed code at a
  pinned commit (re-run here, because 11 is being extended concurrently).
- **Layout:** experiment 12's entry lists, byte-bounded cuts and Merkle
  proofs; experiment 13's closure manifests (sizes) and network model.
- **Ground truth:** experiment 00's references answer recomputed from each
  consumer configuration's local facts (00's scope rule: every dependency unit
  whose closure contains `D`, and `D` itself); consumer own code from 11's
  interface proof (JVM; Rust and TypeScript keep no per-reference own-code
  index there).
- **Workload:** 00's sampled references queries as captured by 12; targets
  of widely used releases per configuration (most dependents, plus serde /
  serde_json, Guava / Jackson / okhttp / Kotlin stdlib, `@types/node` /
  undici-types and similar when present), including the targets the JVM
  consumers' own code uses most.

## Measurements

Answer equality per query (equal, wrong, missed with 11's unbound cause);
pages fetched against the releases that actually use the target and against
the closure's candidate releases; filter sizes and false-positive rates (on
queries and on random keys; xor8 against Bloom); bytes, round trips, local
cold and warm work and modeled latency at 13's three network profiles; link
state cost and manifest additions per closure; dependency files opened by the
client; optional ecosystem-wide inbound postings (build cost, size).

## Acceptance and handoff

Gates from the plan, set before the first run: answers equal local ground
truth where edges bind (0 wrong occurrences; unbound reported by cause, never
guessed); pages fetched proportional to using releases (no page from a
release the filter excludes; at most one page per query key from a release
that holds the key or is a filter false positive); no dependency file or tool
touched by the client; no filter false negative. Results feed 15 (closure-wide
references in the headline query set).

Dependencies: 00 (local facts, unit graphs), 11 (shards, binder, interface
proof), 12 (captured queries, layout), 13 (manifests, network model).
References: plan sections 2.3, 3, 4 and 5.
