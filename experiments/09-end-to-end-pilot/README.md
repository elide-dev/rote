# 09 — End-to-end pilot: implementation

Implements the groundwork for [BRIEFING.md](BRIEFING.md): one runnable pilot that
wires the minimal chosen pieces of experiments 00–06 together on 00's real Rust
corpus, with a versioned launch profile and a draft evaluation contract. The
contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml) is a **draft**,
so every report says **UNSCORED** and no acceptance follows from it. The launch
profile is [`config/launch-profile-v1.toml`](config/launch-profile-v1.toml).

```sh
mise exec -- make -C experiments run ONLY=09-end-to-end-pilot   # build, check, run
make build    # prerequisites, locked env, test keys, inventory + store (~10 s)
make check    # 16 unit tests, then the end-to-end subset on real data (~5 s)
make run      # full pilot: maintenance, codec, both stores, lifecycle (~90 s; maintenance subprocess peaks ~1.2 GB)
```

Requirements: uv and Python 3.14 (`uv.lock` pins `cryptography` for 05's
acceptance path), the experiment-local [`mise.toml`](mise.toml) JVM (Corretto
25.0.4, the same pin as 01) for 01's truffledata driver. Everything runs offline
once `uv sync` has the locked package in its cache. All Python stages run under
`nice -n 10` on one core; the 06 engine is single-threaded.

**Prerequisites, used read-only and never rebuilt here.** `build` stops and names
the experiment to run first when one is missing:

| From | What | Why |
| --- | --- | --- |
| 00 | `build/facts/`, `build/runs/`, `evidence/` | corpus, facts, graphs, query sampling, `answer()`, baseline work accounting |
| 01 | `build/classes`, `build/jars` | truffledata strict Bebop driver (JVM) |
| 02 | `rote02/cut.py`, `rote02/objects.py` | byte-aware cut rule, placeholder encoding |
| 03 | `rote03/{tree,select,query,model}.py` | trees, `select`, `LazyView` |
| 04 | `rote04/{model,derive,harness,sequences,workload}.py` | units, campaign/backfill sequences, `unit` vs `clean` |
| 05 | `rote05/{world,client,authority,…}.py` | operator world, acceptance client, `use()` |
| 06 | `build/cargo-target/release/rote06-engine`, `rote06/leaf.py`, `schema/leaves-v1.json` | Bebop leaf writer and scalar engine |

Every result records, per sibling, the last commit touching it, whether its
tree is dirty, and the sha256 of every module file, jar, class tree and binary
used (`summary.json` → `provenance`). 07 (search) is not in the launch profile.
08 is in progress: its supported matrix is **pending**, and the pilot supports
one explicitly named combination, `rote09-c1`.

## The pipeline

| Step | Implementation | Real or placeholder |
| --- | --- | --- |
| 1. Backfill | [`inventory.py`](rote09/inventory.py): campaign `pilot-backfill-v1` resolved to an exact list of 745 unit keys (433 purls) from 00's successful runs; every reused facts file is decompressed and digest-checked against 00's `units.json`; 3 failed contexts and refused artifacts stay explicit | real (00's production is reused, not re-run) |
| 2. Encode | served leaves are strict Bebop (06 `leaves-v1`: `RefLeaf` = 01 `pilot-v1`, `ExportLeaf` 06-local) written by 06's encoder; [`codec.py`](rote09/codec.py) re-encodes **every** served leaf with 01's truffledata driver and requires byte equality, and decodes a sample with `decode`/`validate`/`decodeReference` | real codec; tree objects use the **placeholder** `placeholder-json-v0` (no Bebop schema for trees) |
| 3. Lay out | [`store.py`](rote09/store.py): decl facet trees with 03's tree code under 02's `indep-bytes-v0` byte-aware rule; Bebop leaves cut by the same 02 rule over row keys; 02's 256 KiB object cap (refusal, never truncation); 03-format layer roots bind decl roots and leaf ObjectIds | real |
| 4. Admit/accept | [`trust.py`](rote09/trust.py): 05's `World` publishes the whole inventory (admission/result bindings, root bundles, embedded statuses, logged discovery, witnessed checkpoints); one 05 `Client` per consumer accepts its closure and is asked `use(root)` at query time | real 05 code, **local simulation** (local keys/log/witnesses, simulated clock; no public-profile claim, LAUNCH-6) |
| 5. Select | [`serve.py`](rote09/serve.py): 03's `select` binds admitted layers into a `SelectionRoot` per consumer; trust refusals are layer exclusions (SEL-2); 03's `LazyView` | real (no normalizer, per 03) |
| 6. Answer | 00's sampled queries (00's seed and harness): decl through `LazyView.decl` (verified reader); prefix and references through 06's engine, `scalar` variant only, over the pilot's own leaves ([`engine.py`](rote09/engine.py)); expected answers are 00's `answer()` over the consumer's local facts | real |
| 7. Update/withdraw | [`maintain.py`](rote09/maintain.py): 04's `campaign` and `backfill` sequences over the pilot inventory, `unit` strategy vs `clean` after every transition; [`lifecycle.py`](rote09/lifecycle.py): the first withdrawn package goes through 05 and the serving path, plus replay, restart, rotation, witness outage, expiry, tampering and unsupported inputs | real |

**Two stores.** `lopo` (scored) is 00's leave-one-project-out store: a consumer may
reuse only layers produced by other projects. `diagnostic` admits every producer,
including the consumer's own project. It exists only to drive every one of 00's
queries through the serving path for correctness and latency. It is **not** a
coverage claim.

**Gating.** A query is served only when every unit in 00's scope for it has an
admitted, trusted layer and the facet it needs exists within the cap. Otherwise
it falls back to local extraction with the first reason recorded
(`missing-variant`, `trust:<reason>`, `unsupported-schema`,
`unsupported:references-not-analyzed`, …). Refusals and fallback stay in every
denominator. Stale answers are served and labelled `served-stale`.

## Correctness (`make check`)

- **Unit tests** ([`tests/test_pilot.py`](tests/test_pilot.py)): the gate rule
  (refused artifact, missing variant, trust exclusion, not-analyzed references
  answered unsupported, over-cap refusal), deterministic byte-aware leaf cuts
  with the present-empty leaf and over-cap refusal, refusals kept in coverage
  denominators, and the decision rule (correctness failure → redesign,
  usefulness failure → narrow/redesign, unmeasured cannot pass).
- **Codec**: a seeded sample of 12 units' leaves re-encoded by truffledata
  (byte-equal) and 64 decoded and validated.
- **Answers**: two consumers × 20 queries per operation in both stores. Every
  served decl row and every engine answer must equal 00's `answer()`, and in the
  diagnostic store every operation must actually be served.
- **Refusal paths** (the lifecycle scenario on `ripgrep-15.2.0/host`): a tampered
  signature is refused; a withdrawn package's roots are refused, and no served
  query has them in scope. Incremental re-selection gates every query exactly as
  a clean selection without those layers. Replayed pre-withdrawal discovery and
  status are refused (`not-logged`, `rollback`). A restarted client, and a new
  process over the same state file, still refuse it. A rotated key is accepted
  through the anchor. A witness outage refuses the checkpoint, answers turn
  stale, then recover. Past status validity answers are stale; past validity +
  grace nothing that uses a root is served. An unsupported schema and a
  not-produced references facet are refused, never answered as complete.
- **Power**: a mutant gate that ignores trust exclusions is run through the same
  scenario and must be caught. It is, by three checks, with 1,096 leaked answers.

## First unscored run (2026-11-15, `20261115T201350Z`, dirty tree)

One run on an Apple M5 Max shared with another worker (load average 19 at
start). Main process 66 s and 0.82 GiB peak RSS; the 04 maintenance subprocess
21 s and 1.16 GiB. Full tables: `results/<run>/report.md`; raw per-query rows:
`queries.json.zst`.

**Draft decision: narrow/redesign.** The serving path is correct and cheap, but
usefulness misses 00's frozen thresholds by the same margins 00 measured. The
pilot does not change 00's economics; it confirms them end to end.

| Criterion (source) | Value | Threshold | |
| --- | ---: | ---: | --- |
| unit coverage (00) | 0.290 | ≥ 0.50 | **fail** |
| decl / prefix / refs query coverage (00) | 0.150 / 0.000 / 0.013 | ≥ 0.50 / 0.25 / 0.25 | **fail** |
| avoided extraction, pilot overheads counted (00) | 0.158 (00 alone 0.160) | ≥ 0.40 | **fail** |
| context establishment (00) | 0.512 | ≤ 0.50 | **fail** |
| warm / cold p95, end to end, all ops (00) | 0.12 / 4.08 ms | ≤ 5 / 250 ms | pass |
| fetched per consumer, max (00) | 5.35 MiB | ≤ 64 MiB | pass |
| answer mismatches, both stores (00) | 0 of 14,400 decl + 7,236 engine | 0 | pass |
| truffledata byte mismatches, every served leaf (01) | 0 of 36,023 (143 MiB) | 0 | pass |
| validation, 06 strict reader (01) | 0.19 ms/MiB | ≤ 20 | pass |
| decl objects per cold lookup, p95 (02) | 3 | ≤ 6 | pass |
| maintenance mismatches / stale / false-complete (04) | 0 / 0 / 0 over 35 transitions | 0 | pass |
| update lag p95, unit strategy (04) | 0.295 s | ≤ 1 s | pass |
| withdrawn / past-deadline / unsupported served (05, pilot) | 0 / 0 / 0 | 0 | pass |
| cold acceptance CPU p95 per closure (05) | 0.135 s | ≤ 10 s | pass |
| engine warm / cold p95, peak alloc (06) | 0.045 / 3.5 ms, 6.9 MiB | ≤ 1 / 20 ms, 64 MiB | pass |
| fresh share connected; withdrawal stop time (05) | — | | UNMEASURED |

What this says:

- **Coverage is 00's, exactly.** With 00's leave-one-project-out store, the pilot
  reproduces 00's medians (0.290, 0.150, 0.000, 0.013). Every lopo fallback is
  `missing-variant` (12,624 queries); trust, selection and the codec refuse
  nothing on the happy path. The binding constraint is still exact-context
  fragmentation and all-or-nothing scopes, not any piece built since 00.
- **The assembled pieces add almost nothing.** Pilot overheads (acceptance
  84 ms p50 per closure, selection, served-query CPU) take avoided work from
  0.160 to 0.158. Cold latency is dominated by zstd (≈62%) and SHA-256 (≈23%) in
  the engine, as 06 found; validation is ≈12%.
- **The diagnostic store** serves all 14,400 queries with 0 mismatches. Avoided
  work reaches 0.476 there, but only because a consumer may reuse its own
  project's production; that is not a reuse claim.
- **Costs are small at this scale.** Publication 2,356 signatures (0.19 s);
  a v24h renewal round 1,178 signatures (0.10 s), 2 rounds/day; one closure's
  refresh 18 ms. Store: 30 MiB zstd leaves, 131 MiB placeholder tree bytes.
  Withdrawing memchr costs the unit strategy 0.055 s against a 0.29 s clean
  rebuild. Producing the facts cost 345 s of 00's rustdoc CPU, reused.

## Findings recorded while building

1. **Missing references read as empty, twice.** 00's `answer()` and 06's engine
   both treat a unit whose references were never produced as zero rows, which
   becomes a complete empty answer. The pilot refuses it as
   `unsupported:references-not-analyzed`. 00's corpus has no such unit, so the
   numbers do not move, but both siblings would be unsound on one.
2. **Empty scopes are "covered" by 00's rule.** 30 references queries have no
   dependency unit in scope; 00 counts them covered and they use no root. The
   pilot keeps 00's rule for comparability but excludes them from the
   withdrawn/stale-deadline checks (`served_without_roots`).
3. **Every served leaf is the leading codec's canonical encoding.** 06's
   independent Python writer and truffledata agree byte for byte on all 36,023
   leaves, including `ExportLeaf`, which had no 01 evidence before.
4. **Tree objects still have no codec.** Declaration trees are 131 MiB of
   placeholder JSON, almost as large as the raw Bebop leaves (143 MiB); signatures
   dominate. A Bebop schema for tree objects is the largest placeholder left.
5. **00's dependency graphs can list a unit key twice.** Unit coverage counts
   list entries (00's rule); counting distinct keys under-reports by one unit.
6. **Withdrawal is just re-selection on the serving path.** With lazy views and
   immutable layers, the serving path needs no derived index to invalidate. The
   gate after a withdrawal equals a clean selection without those layers
   (checked). 04's derived layers (bindings, postings, cached answers) are
   maintained separately and are not served.
7. **A tampered record has to be tested before rotation.** A bit-flipped
   discovery checked after a key rotation is refused as `unknown-signer`, not
   `bad-signature`, by a client still on the old anchor. The check runs it first.

## Gaps and unmeasured (also in every report)

- Network time: bytes and objects are counted, no latency is simulated on the
  serving path.
- Trust availability under outages (`min_fresh_share_connected`) and
  end-to-end withdrawal observation time: measured by 05's simulation, not
  repeated here. Both are UNMEASURED criteria, so the pilot could not be
  accepted even if usefulness passed. 05's own draft run missed the
  availability budget.
- Declaration tree objects use the placeholder encoding; truffledata runs
  offline for verification, not on the query path; SVM/native unmeasured.
- 08's supported matrix: pending. One combination, `rote09-c1`.
- Version bumps between consecutive releases (00 pins one lockfile). The
  content update is 04's dependency refresh between real configurations.
- Search (07), solver integration and PIPE-12 scheduling, concurrent
  maintenance during timed queries, Python-side per-query memory.

## Open decisions for the user

1. **Freeze or revise `evaluation-v1`.** Criteria from 00 are frozen values;
   those from 01–06 are those experiments' drafts. Two criteria are
   unmeasurable here (05 availability, withdrawal observation). Should they be
   imported from 05's evidence or dropped from the pilot contract?
2. **Narrowing to try next** (each a new `evaluation-v2` in 00 first): partial
   answers merged with local fallback, a declaration/export projection, or
   producer-published build-script outputs. The pilot can re-run any of them
   unchanged, because it takes scope and coverage from 00.
3. **Whether the diagnostic store stays.** It is useful as a correctness
   harness, but its avoided-work figure is easy to misquote.
4. **Tree codec.** Whether to define Bebop schemas for tree objects (removing
   the last placeholder) before freezing the profile.
5. **Missing-facet semantics** (finding 1): fix 00/06 or record the pilot's
   refusal as the profile rule.

## Layout

```
config/launch-profile-v1.toml  LAUNCH-1 profile: ecosystem, inventory, ops, codec/layout, trust, combination
config/evaluation-v1.toml      draft launch criteria (00 frozen + 01-06 drafts)
rote09/                        pipeline: inventory, store, codec, trust, serve, engine, maintain, lifecycle, report
tests/                         `make check` unit tests (hand fixtures)
build/                         ignored: keys/, stages/, store/, trace/, codec/, client-state/, check/
results/<utc>-<commit>/        ignored: summary.json, report.md, queries.json.zst
```
