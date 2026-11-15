# Experiment 00 — decision for run 20261115T204110Z-d0981b74

**Decision: narrow/redesign, unchanged from
[20261115T024309Z-24629970](../20261115T024309Z-24629970/DECISION.md).**
This is a scored run against the frozen `evaluation-v1`, at commit `d0981b7`,
cold.

## Why it was re-run

Two harness fixes came after the first scored run:

- `2a4394a` passes Cargo an allowlisted environment instead of the caller's
  shell, so invocation records under `build/runs/` no longer hold unrelated
  credentials.
- That change made shell and OS bookkeeping variables (`SHLVL`,
  `__CF_USER_TEXT_ENCODING`) key material, so keys varied by machine user.
  Experiment 08 found this: 0 of 153 keys reproduced. Fixed in the commit
  after `2a4394a`.

## What changed in the numbers

- **Key structure is identical:** 745 exact keys, 744 distinct fact sets, 29.0%
  unit coverage, and no conflicts or mismatches in 14,400 queries.
- **Declaration query coverage 0.150 → 0.141.** Key digests changed, and the
  query sample is drawn in key order, so different declarations were sampled.
  This is sampling variance, not a coverage change.
- **Avoided extraction 0.160 → 0.172.**
- **Context establishment 0.512 → 0.481.** It now passes. Across the scored and
  unscored runs this check ranges from 0.48 to 0.51 around a 0.50 threshold, so
  its pass/fail is decided by timing noise. Five other checks still fail by wide
  margins.

The full report is in [`report.md`](report.md), with raw data in
[`summary.json`](summary.json) and output in [`run.log`](run.log).
