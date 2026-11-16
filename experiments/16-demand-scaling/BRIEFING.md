# 16 — Demand scaling

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md). Extends sections 2 and 4 of
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md): consumer cost must not
grow with dependency size.

## Question and decision

Projects use a small fraction of a large dependency's symbols. Does a
consumer's cost (bytes fetched, CPU, peak memory, cold latency) scale with what
it uses or queries, rather than with the size of its dependencies? Today the
JVM client path (11's binder, 14's and 15's clients) fetches and parses each
release's whole intrinsic shard, and kotlinc reads whole stub jars. Decide
whether demand-addressed release objects (pages keyed by class, member name,
member key, declaration, export name, site and target) and a demand binder
proceed as the consumer layout, need narrowing, or are redesigned.

## Inputs and comparisons

- **Producer data:** experiment 11's JVM intrinsic shards, interface tables,
  client inputs and pairwise tables, produced by 11's committed code at a
  pinned commit (re-run here, as 14 does).
- **Layout:** 12's entry lists, byte-bounded cuts and Merkle proofs.
- **Whole (baseline):** the same queries answered the way 11/14/15's clients
  do: each touched release's whole shard fetched, decompressed and parsed, and
  11's tables built over the unit's closure.
- **Demand:** only the pages a lookup names, verified, through 11's own
  `bind_target` over lazy tables.
- **kotlinc:** the Kotlin consumers' own-code compilation over stub jars versus
  the same stubs as directories (which classes does kotlinc actually open?).

## Measurements

Answer equality between the two clients (must be identical) and, for the
binder, equality with 11's own whole-shard binder on sampled sites. Per
scenario, in a fresh process: cold per-query latency (p50/p95), bytes and pages
fetched, CPU, peak RSS. Scaling: against dependency size (a ladder of releases
up to kotlin-stdlib, Guava and jackson-databind) and against the fraction of a
release used (k sites bound, k = 1 ... all).

## Decision rule

Proceed when demand cost per query is flat in dependency size and grows with
k, answers are identical, and no lookup needs more than a fixed number of
pages per release. Record where cost still follows release size (manifests,
hierarchy fan-out, witnesses over changed jars) as the next design work.
