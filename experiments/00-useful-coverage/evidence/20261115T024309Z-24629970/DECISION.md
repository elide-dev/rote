# Experiment 00 — decision for run 20261115T024309Z-24629970

**Decision: narrow/redesign.** This is a scored run against the frozen
`evaluation-v1` contract. It fails, and is not accepted as a pass of the
launch-profile hypothesis.

Run from commit `2462997` on a clean tree, as a cold run (no `RESUME`), on an
Apple M5 Max (18 CPUs) with `nightly-2026-10-09`. The full report is in
[`report.md`](report.md), raw per-run data in [`summary.json`](summary.json),
and the command output in [`run.log`](run.log).

## What the evidence supports

- **Exact-context reuse is sound on this corpus.** No equal-key fact conflicts,
  no mismatches between reused and local facts, and no answer mismatches among
  14,400 sampled queries. This is the claim the run supports.
- **It is not useful enough.** 6 of 11 checks fail:

  | Check | Value | Threshold |
  | --- | ---: | ---: |
  | unit coverage | 0.290 | ≥ 0.5 |
  | declaration query coverage | 0.150 | ≥ 0.5 |
  | prefix query coverage | 0.000 | ≥ 0.25 |
  | references query coverage | 0.013 | ≥ 0.25 |
  | avoided extraction share | 0.160 | ≥ 0.4 |
  | context establishment share | 0.512 | ≤ 0.5 |

  Latency, transfer, failed-run share and correctness pass with wide margins.
- **Context establishment is at the threshold.** It measured 0.494 to 0.512
  across this run and the unscored development runs. Build scripts and their
  build-dependencies are about half of baseline CPU before any reuse.

## Why it fails

1. **Fragmentation.** 433 dependency crate identities produced 745 exact keys.
   Most splits between keys of one package come from the target triple and from
   transitive `--extern` keys. A key changes whenever anything below it in the
   graph changes.
2. **All-or-nothing queries.** Prefix and reference queries count as covered only
   when every unit in their scope is reused. One missing direct dependency means
   a full local fallback. That is why prefix coverage is 0% while about 8% of
   each prefix scope is covered.
3. **Establishing context costs too much.** Reproducing build-script outputs, which
   are key inputs, costs about as much as the work reuse saves.

## Candidates for evaluation-v2 (not adopted)

Each needs its own semantic justification and a new frozen revision before scoring:

- partial answers: merge the reused part of a scope with local extraction of the
  rest, and score avoided work instead of all-or-nothing coverage;
- a sufficient context projection for declarations and exports, keyed on a
  dependency's public interface instead of its full extern closure. Whole fact
  sets almost never repeat across keys (745 keys, 744 fact sets), but the
  declaration part repeats across 190 redundant keys and exports across 249, so
  a projection limited to those parts may be justifiable;
- producer-published build-script outputs, which would cut context establishment
  but move trust onto the producer;
- a larger corpus, to show whether coverage grows with corpus size or levels off.

## Limitations

The same as the report: 8 CLI tools, a store simulated from the same corpus,
three failed Linux cross-compile configurations counted as failures, and an
incomplete references baseline (rustdoc link-to-definition).
