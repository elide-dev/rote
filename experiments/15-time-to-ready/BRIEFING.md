# 15 — Headline run: time to ready

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md). Defined by section 4 and
section 5 (item 15) of [PLAN-consumer-impact.md](../PLAN-consumer-impact.md);
risks 0 and 6 shape the comparison.

## Question and decision

From a fresh clone with a lockfile and empty local caches, how long until a
consumer can answer a fixed closure-wide query set (declaration and doc
lookup, exported-name prefix, closure-wide references, references from its own
code) completely and correctly, when registries publish facts per release and
the consumer **indexes only its own code**, against stock analyzers that
download and analyse the dependencies? Any dependency re-indexing on the
client fails the run. Decide whether the composed Rote client path proceeds
as the spec's evidence for consumer impact, needs narrowing (per ecosystem,
per query kind, per manifest tier), or is redesigned.

## Inputs and comparisons

- **Rote client path**, assembled from committed pieces: lock-only context
  and closure manifests (13; tier 1 exact hit and tier 3 client assembly,
  tier 2 bounded by them), the link step (11's binder as 14 split it per edge),
  own-code indexing against producer interface artifacts (11/interface: stub
  jars + javac, declaration bundles + tsc, stub crates + rust-analyzer scip),
  answers from paged shards (12, through 13's manifest) and usage shards (14).
  Run as one sandboxed, audited process per configuration.
- **Baselines** on the same machine, projects, query set and pinned
  versions: rust-analyzer (00's nightly) over LSP; Eclipse JDT LS over LSP
  (IntelliJ IDEA headless is not measured, see README); tsserver (00's
  TypeScript). 00's rustdoc full extraction and local class-file + javac
  costs are reported for reference.
- **Ground truth**: 00's consumer-local facts (declarations, exports) in 11's
  comparison form, 14's closure-wide references truth, and 11/interface's
  own-code truth over the real dependencies.
- **Workload**: one configuration per project (8 Rust, 4 Java, 8
  TypeScript), 00's sampled queries in order: 10 declaration, 5 prefix, 5
  references, plus 5 own-code reference targets.

## Measurements

Time to ready (wall), CPU and bytes, split into own-code and dependency
portions, cold (modeled downloads, two network profiles) and warm (populated
caches); answered fraction per query kind and the queries each side answers
that the other does not; dependency files opened by the client (enforced by
`sandbox-exec`, counted by 11/interface's open logger); wrong answers; cold
per-query latency per manifest tier; stage costs.

## Acceptance and handoff

Gates from the plan, set before the first run: dependency units analysed on
the client 0; wrong answers 0; declaration/prefix answered ≥ 0.99; references
bound ≥ 0.95 (Rust ≥ 0.90); dependency-portion CPU ≥ 10× lower and TTR wall
≥ 5× lower than the baseline for Rust and JVM; TypeScript ≥ 3× lower time to
the first answered dependency query and bytes below the `node_modules` type
inputs; cold p95 ≤ 50 ms at tier 3 and ≤ 20 ms with a cached manifest; bytes
≤ 25% of what the baseline downloads. The result feeds the spec's evidence
section once the contract is frozen.

Dependencies: 00 (corpora, local facts, installed dependencies), 11 and
11/interface (binder, interface artifacts), 12 (pages, workload), 13
(manifests, lock-only context), 14 (usage shards, truth). References: plan
sections 3, 4, 5 and 7.
