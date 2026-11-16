# 12 — Shard layout and cold path

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md) and the plan in
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md) (sections 2.1, 3 "Cold
queries", and 5).

## Question and decision

Can item-addressed, independently compressed and independently verified pages
answer dependency queries cold within the plan's latency budget, where a
whole-release object cannot? Decide whether the plan's page layout (a
per-release directory, byte-bounded leaves of at most about 64 KiB, a shared
per-ecosystem compression dictionary, and a Merkle path per page instead of a
whole-release digest) proceeds as the store layout for experiments 13–15, needs
narrowing (for example a merged prefix index), or is redesigned.

## Inputs and comparisons

- **Store contents:** experiment 00's producer-backfill stores for all three
  ecosystems (Rust, JVM, npm/TS), read-only. Experiment 11 does not exist yet,
  so 00's per-release facts stand in for 11's re-cut facts.
- **Queries:** 00's own sampled declaration, prefix and references queries,
  reproduced with each harness's code, seed and scopes. Expected answers come
  from 00's `answer()` over 00's whole-release objects, never from either
  layout here.
- **Layouts:** *paged* (manifest → directory page → leaf page, per section:
  declarations, exported-name index, references partitioned by dependency then
  target-hash prefix) with and without a trained dictionary; *whole* (one
  object per release and part, what 00 measured), over the same store and
  queries.
- **Hashes:** SHA-256 with the ARMv8 instructions, SHA-256 in software, and
  BLAKE3, for the same pages.

## Correctness and measurements

Answers of both layouts must equal 00's expected answers for every query.
Tampered pages, proofs, manifests and roots must be rejected. Building the same
input twice must give the same release roots.

Measure, per ecosystem and operation: cold latency (empty client cache; pages
read from disk, verified, decompressed) without and with a cached manifest;
warm latency; bytes, pages and round trips per query (network modeled, not
real); build cost; store size and overhead (directory, proofs, dictionary);
the hash backend's effect. Phases are timed separately inside the engine.

## Acceptance and handoff

Gates from the plan, set before the first run: cold p95 ≤ 50 ms without a
cached manifest and ≤ 20 ms with one, per ecosystem and operation; bytes per
query reported against the whole-release baseline; hardware and software
SHA-256 both reported. A layout whose answers differ from 00's in any query
fails regardless of speed. Results feed 13 (closure manifests, merged prefix
index) and 15 (headline run).

Dependencies: 00's producer-backfill stores; prior art from 02 (byte-aware
cuts), 06 (cold cost split, SHA backends), 09 (serving 00's queries).
References: plan sections 2.1, 2.3, 3, 5; DEC-2 (hash choice).
