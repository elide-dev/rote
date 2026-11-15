# 04 — Incremental invalidation: implementation

Implements [BRIEFING.md](BRIEFING.md) for experiment 00's real Rust units. A clean
rebuild of every derived layer from the authoritative inventory is the
reference. Two incremental strategies must equal it, layer by layer, after
every transition, along with a known-unsound control that the comparison must
catch. The contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml) is
a **draft**, so every report says **UNSCORED**.

```sh
mise exec -- make -C experiments run ONLY=04-incremental-invalidation   # build, check, run
make build    # convert 00's facts into workload-v1 (offline, ~6 s)
make check    # 19 tests on hand-checked fixtures (no 00 facts needed, <1 s)
make run      # two real-workload sequences × 4 strategies × 3 repetitions (~1 min, one core)
```

Requirements: uv and Python 3.14 (stdlib only, `uv.lock` pinned). Nothing needs
network access. Every target runs under `nice -n 10` on one core. `run` peaks
at about 2.4 GB RSS, because all four strategies' state is resident at once.
`build` and `run` read `../00-useful-coverage/build/facts/` read-only. If it is
missing, they fail and say to run 00 first. They never fall back to synthetic
data. Outputs: `build/workload/` and
`results/<utc>-<commit>/{summary.json,report.md,transitions.json.zst}`. The
`.zst` file holds every transition's raw work counts, CPU samples, mismatches
and audits.

## Model

- **Units** ([`rote04/model.py`](rote04/model.py)) are 00's documented units. A
  key names immutable facts (CHANGE-2). References name their target by the
  target's exact-context key (`<rustc key>|<doc url>`), as 00 extracted them.
  [`workload.py`](rote04/workload.py) groups references by target, with a count
  and a digest of the exact coordinates.
- **The inventory** is the authoritative state. It holds admitted units, produced
  facets, withdrawals and purges, capabilities (references recipe, resolver) and
  views (requested unit closures). It changes only through change sets naming
  their exact predecessor (CHANGE-3). It re-checks withdrawal, purge, recipe and
  identity on every operation, so stale completions and late replays are
  refused (BACKFILL-10, CHANGE-7). A duplicate, gap or stale change set is
  rejected with its status.
- **Derived layers** ([`rote04/derive.py`](rote04/derive.py)), each compared to
  the oracle:
  - facts (served units);
  - **bindings**: each reference group is resolved to a declaration, a URL in a
    unit, `unresolved`, or `external`;
  - **who-references postings**;
  - the **unresolved-reference index**;
  - **exported-name prefix postings**;
  - **view records**: selection, missing units, units without references,
    recipe, resolver;
  - **cached answers**: result, `complete` flag, and the reasons it is
    incomplete.
- **Two resolvers.** `resolve-unit-v1` binds to the target unit only.
  `resolve-decl-v2` also binds to the declaration; it accepts rustdoc page-kind
  and JSON-kind URL spellings. A declaration-level query under v1 is answered
  `unsupported`, never empty-complete (EXTEND-4).

## What is compared

| Strategy | Finds dependents by | Recomputes |
| --- | --- | --- |
| `clean` (reference) | — | every layer from the inventory (CHANGE-8) |
| `unit` (conservative) | dependency inventory of *named* targets, resolved or not (CHANGE-1) | whole units' bindings and postings; every answer of every touched view |
| `selective` | same inventory | only reference groups naming a changed target; only changed postings; only answers whose recorded inputs changed. Re-checks the envelope when only coverage changed, and recomputes a view's answers outright when at least half its selection changed. |
| `old-edges` (**control, known-unsound**) | existing resolved edges only | as `selective`; it cannot see a previously unresolved reference whose target appears |

Every candidate's state must equal the oracle's after every transition. An
oracle-independent audit counts stale entries (content of unserved units) and
false completeness claims. A strategy that missed a delta (interruption)
counts as not current until it detects the revision gap and reconciles.

## Transitions

**Fixtures (`make check`, [`tests/`](tests/), expectations hand-computed from
[`rote04/fixtures.py`](rote04/fixtures.py)):**

- a late target (no old edge);
- withdrawal, then a stale completion, purge and late replay;
- version bump with replacement;
- feature change;
- a documentation-only edit, with shifted source coordinates;
- references capability backfill, including a unit whose references cannot be
  produced;
- resolver upgrade;
- protocol cases: duplicate, gap, stale and identity conflict;
- an interrupted consumer that reconciles;
- a pagination cursor rejected after withdrawal;
- shared content under two packages, where withdrawing one must not serve it
  through the other;
- 40 seeded random change sequences of 60 steps each, with an interruption.
  These must also catch the control at least once (power check). They catch it
  in 13 of 40.

**Real workload (`make run`, [`rote04/sequences.py`](rote04/sequences.py)):**
800 public units, 643,170 reference groups (2.43 M occurrences), 29 views (21
of 00's configurations plus 8 "live" project views), and 870 seeded queries
(declaration, prefix, refs-to-unit, refs-to-declaration).

- `campaign`:
  1. 8 admission batches in random order;
  2. resolver upgrade from v1 to v2;
  3. 13 dependency refreshes, stepping each live view through its project's real
     configurations (FLOW-8);
  4. 4 withdrawals: the two packages with the most cross-unit dependents, then
     two random packages;
  5. a stale completion and late admission;
  6. purge, then late replay;
  7. duplicate delivery.
- `backfill`: admit base facets, install the references recipe, then backfill
  in 4 batches. The incremental consumers miss the second batch, so the third
  must reconcile.

Real units and graphs are used throughout. Only the event order and grouping
are simulated.

## First unscored results (2026-11-15, run `20261115T190519Z`, dirty tree)

- **Correctness.**
  - `unit` and `selective`: 0 layer mismatches, 0 stale entries, 0 false
    completeness claims, across 38 transitions × 3 repetitions. Each reconciled
    once after the interruption.
  - The `old-edges` control diverged from admission batch 2 onward: 678 entries
    by batch 8, per repetition. The comparison caught it.
- **Cost against the clean rebuild.**
  - Median CPU share per transition: `unit` 0.025, `selective` 0.006. At p95,
    both are about 1.0; the tail is the resolver upgrade (full-domain), early
    admissions, and the reconciliation.
  - Answers recomputed (median share): `unit` 0.24, `selective` 0.034.
  - Withdrawing `memchr@2.8.3` (44 dependent units): `unit` 0.14 vs
    `selective` 0.04 of a clean rebuild; 510 vs 12 answers recomputed.
- **Draft budgets.** Every one is met by both candidates, so the draft rule
  says to retain `unit` (conservative). This is not a decision.
- **Scale caveat.** A clean rebuild of all derived layers costs only 0.24 s CPU
  at 800 units, so on its own it also meets the draft lag budget. By comparison,
  producing these facts took 372 s of rustdoc CPU in 00. At this store size,
  invalidation cost is not the bottleneck. The comparison will matter only at
  stores large enough that the O(store) clean rebuild misses a lag budget.

## Findings recorded while building

1. **View-membership invalidation is unsound for answers that name a subject
   outside the view.** A refs query names a target unit; whether that unit is
   served changes the answer's coverage even when the view does not request
   it. Before the fix, the random fixture sequences caught both candidates on
   this. The dependency inventory has to index answers by named subjects, not
   only by view members (CHANGE-1, FRESH-3).
2. **Late targets are common at real scale.** Admitting units in random order
   re-resolved 6,995 previously recorded reference groups whose target arrived
   later. Unresolved pairs peaked at 195. Finding dependents by old edges
   misses all of them.
3. **A full re-resolution masks stale state.** The control's divergence vanished
   at the resolver upgrade, which re-resolves everything. A test that ends with
   a full-domain change cannot detect this bug class. Convergence has to be
   compared after every transition.
4. **URL spelling.** 00's local link targets use rustdoc JSON kind names
   (`function.f.html`), while cross-crate links use page names (`fn.f.html`).
   Without normalization, about 8.4 K cross-unit occurrences stay URL-level.
   With it, 14,424 cross-unit groups bind to declarations and 34 stay
   URL-level.
5. **Real dangling references.** 40 groups name 6 rustc units that 00 compiled
   but never documented (`winnow`, `mio`, `nix`, `unicode_width` in some
   contexts). They remain `unresolved` forever. Coverage has to report them as
   unresolved, not absent.
6. **Selective needs a bound on its dependency analysis.** In the first run,
   per-answer dependency tests cost 1.97× a clean rebuild on bulk admission.
   The fallback rule (recompute a view when at least half of it changed) was
   added after that run.
7. **Resolver upgrades are inherently full-domain.** Both candidates cost
   0.75–0.87 of a clean rebuild. `selective` skips only external groups.

## Spec coverage

| Requirement | Covered by |
| --- | --- |
| CHANGE-1 | Dependency inventory: named-target index, view index, answer index |
| CHANGE-2 | Identity-conflict refusal |
| CHANGE-3 | Predecessor checks, gap/duplicate/stale handling, reconciliation, replacement removing superseded postings |
| CHANGE-4 | References that become resolved or unresolved replace their postings |
| CHANGE-6 | Convergence |
| CHANGE-7 | Withdrawal and purge; late replay refused |
| CHANGE-8 | Clean rebuild from the inventory alone |
| EXTEND-2, EXTEND-4 | Installing a recipe does not imply reanalysis; unsupported or unproduced coverage is explicit |
| FLOW-8 | Dependency refresh |
| FRESH-3 | Withdrawal invalidates dependent answers; shared content is not served through another derivation |
| SEARCH-27 (partial) | Removed membership, newly resolved and retracted references, changed source mapping, stale cursor |
| LAUNCH-3 (partial) | Resolution-capability change and withdrawal at real scale; the version update is fixtures-only |

There is no CHANGE-5, SEARCH-20, SEARCH-21 or SEARCH-26 in the current spec
(renumbered). EXTEND-6 items not covered: an added overload (Rust has none; a
feature-added declaration stands in), a newly supported type, a changed
projection or embedding profile, and concurrent foreground requests.

## Unmeasured (also listed in every report)

- **Real version bumps between consecutive releases.** 00 pins one lockfile per
  project, so these are covered by fixtures only.
- **Codec and layout bytes of derived layers.** 01 has no codec yet, and 02's
  byte-aware layout is not applied here; all costs are logical counts and CPU.
- **Foreground interference** from concurrent queries.
- **Per-strategy peak memory.**
- **Text and vector search postings and embeddings.**
- **Re-export target re-binding.**
- **Schema or references-recipe upgrades over historical artifacts.**
- **Withdrawal during in-flight pagination at real scale.**
- **Timing of small transitions.** Millisecond transitions are dominated by fixed
  overhead.

## Open decisions for the user before freezing

1. **Budget scale.** At 800 units a clean rebuild passes the lag budget by
   itself. Should budgets be set for a target store size (and the workload
   scaled), or relative to clean as now?
2. **Withdrawal semantics for dependents.** Here, a dependent unit stays served.
   Its references into the withdrawn package become `unresolved`, and views
   requesting the package report it missing. The alternative is to withdraw
   dependents too, since they were compiled against withdrawn content. FRESH-3
   does not say whether separately published dependents are "dependent results".
3. **Completeness when a view has dangling references.** Under exact keys, an
   unresolved reference can never point at the queried target, so refs answers
   stay complete. Confirm this reading.
4. **Real version-bump sequences.** Extend 00's corpus with predecessor releases
   (network in build, a few minutes of rustdoc), or accept fixtures.
5. **Whether to keep `selective`** at all, given that `unit` passes. Also
   whether the decision rule should compare against the clean rebuild's own lag.

## Layout

```
config/evaluation-v1.toml   draft contract: strategies, queries, sequences, timing, budgets
rote04/                     harness (stdlib-only Python)
tests/                      `make check` (fixtures + workload conversion)
build/                      ignored: workload-v1 units + manifest (input digests)
results/<utc>-<commit>/     ignored: summary.json, report.md, transitions.json.zst
```
