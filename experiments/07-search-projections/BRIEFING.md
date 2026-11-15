# 07 — Useful public search projections

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

Which search modalities improve useful discovery enough to justify indexing and
maintenance cost? Start with declaration-oriented lexical search and exact source
bindings. Public search hosting is optional for the initial local-query pilot.

## Inputs and comparisons

Use an exact inventory of validated trusted published artifacts, publication
membership, context/resolution coverage, and versioned projection recipes.
Use declared identifier/natural-language queries and judged relevance; use exact
expectations for source-pattern and relationship operations. Compare lexical-only
with each separately implemented modality: regex/source patterns, embeddings,
or relationship postings. No service vendor is required.

## Cases and measurements

Exercise duplicate code across versions, shared payloads with distinct membership,
missing context, unresolved targets, patterns across region/chunk boundaries,
partial readiness, failed shards, revision-bound pagination, and withdrawal.
Embedding candidates must record model/input/precision and approximation policy;
rank quality cannot conceal incorrect subject or source bindings.

Measure relevance and useful operation coverage, cold/warm/tail latency, query
fan-out, payload retrieval, indexed bytes, write amplification, backfill throughput,
embedding work if enabled, incremental lag, and suppression delay during concurrent
maintenance. Keep correctness and ranking-quality reports separate.

## Acceptance and handoff

Set corpus, judgments, quality targets, and budgets before scoring. Add a modality
only when its measured useful gain repays cost and lifecycle tests pass. Report
unimplemented modalities as unmeasured. Prefer the smaller supported set when the
additional modality has no demonstrated benefit.

Dependencies: 00 selects the corpus; 04 supplies maintenance checks. Use local
implementations by default; any external service requires explicit configuration
and authorization. References: SEARCH-1–SEARCH-27, BACKFILL-1–BACKFILL-10, DEC-11.
