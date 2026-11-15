# 05 — Trust acceptance and freshness: implementation

Implements [BRIEFING.md](BRIEFING.md). It builds the complete public acceptance
path locally (anchor, witnessed log checkpoint, logged discovery with embedded
signed status, authenticated root bundle and binding records, persisted
rollback state, renewal, withdrawal, purge, key rotation and compromise). An
independent oracle checks it on hand fixtures. The path then runs under
simulated time, network and faults on experiment 00's real catalog. The contract
[`config/evaluation-v1.toml`](config/evaluation-v1.toml) is a **draft**, so
every report says **UNSCORED**. Runs become scored only after the user freezes it.

```sh
mise exec -- make -C experiments run ONLY=05-trust-and-freshness  # build, check, run
make build    # uv sync (locked), derive the workload from 00, generate test keys (~2 s)
make check    # 24 unit tests incl. 30 hand fixtures, mutations, sim invariants (~3 s)
make run      # fixtures, split-view trials, purge scope, 5 candidate simulations (~9 min, one core)
```

Requirements: uv and Python 3.14. The only dependency is `cryptography` (Ed25519
via OpenSSL), pinned in `uv.lock`. `make build` runs `uv sync --locked`, which
needs PyPI access only if the package is not already in the uv cache. `check` and
`run` are offline (`uv run --offline`). `build` and `run` read
`../00-useful-coverage/build/facts/*/*/units.json` read-only. If those files are
missing, both stop and say to run 00 first. Nothing falls back to synthetic data.
`check` needs neither 00 nor `build/`. Test keys are random Ed25519 keys under
`build/keys/` (ignored). Fixtures use seeded keys. Nothing here touches a real
signing service, Sigstore/Rekor, a public log, a witness, or a CA.

Outputs: `build/{workload.json,keys/}` and
`results/<utc>-<commit>/{summary.json,report.md}`. `summary.json` holds every
fixture step, all simulation distributions, refusal counts and invariant checks.

## What is built

| Piece | File | Spec |
| --- | --- | --- |
| DSSE envelope over in-toto v1 statements, bounded pre-auth parse, BindingRecordId = SHA-256 of statement bytes | [`envelope.py`](rote05/envelope.py) | TRUST-13, BOOT-1–3, DEC-1 (placeholder) |
| Strict schemas: anchor, admission, result, discovery, status; checkpoint, cosignature, root bundle | [`records.py`](rote05/records.py) | Record-kind table, LIFE-1/2, BOOT-7 |
| RFC 9162 tree, inclusion and consistency proofs | [`merkle.py`](rote05/merkle.py) | LIFE-15–17, FRESH-5 |
| Operator: anchor-update keys (2-of-3) separate from publication keys; log; witnesses that apply FRESH-5 before cosigning | [`authority.py`](rote05/authority.py), [`world.py`](rote05/world.py) | TRUST-5, AUTH-2–5, LIFE-15/16, DEC-4/5 |
| Consumer acceptance path and `use()` decision | [`client.py`](rote05/client.py) | TRUST-2/7/30, AUTH-1–5, BOOT-3–5, LIFE-3–12/17, FRESH-3/5/6 |
| Purge over a deduplicating store | [`purge.py`](rote05/purge.py) | LIFE-7, FRESH-3 |
| Independent oracle over abstract facts | [`oracle.py`](rote05/oracle.py) | same |
| Hand fixtures | [`fixtures.py`](rote05/fixtures.py) | — |
| Discrete-event simulation with ledger invariants | [`sim.py`](rote05/sim.py) | FRESH-7, DEC-5/6 |

**Client gates.** The client follows TRUST-30's order and stops the dependent
branch at the first failure:

1. Time within the clock-uncertainty bound.
2. Unexpired final anchor.
3. Bounded envelope parse.
4. Inclusion under the accepted, current checkpoint.
5. Signer listed in the anchor for that kind, not compromised, retired only with
   log-order proof, and logged after the anchor that granted it.
6. Signature, then schema.
7. Discovery expiry and sequence.
8. Embedded statuses, one per root (LIFE-3).
9. Bundle length, cap, digest, schema, then binding records (Admission ← Result
   per root).
10. Per-root status rules.

Acceptance is per subject: a withdrawn or superseded variant is excluded and its
siblings are accepted. An expired, rolled-back or equivocating status refuses
the whole record set. Rollback state is persisted through a store before any
transition is used. It holds the anchor version and id, the highest sequence
and record id per (authority, kind, subject), the checkpoint, adverse
transitions, and the retired and compromised keys with their log cutoffs.

**`use(root)`** returns:

- `refused`: known withdrawal or purge, compromised signer (also of the bundle's
  bindings), state lost, no time, or past the stale deadline;
- `fresh`: every required evidence (status, discovery, checkpoint, anchor) is
  unexpired at the conservative upper time;
- `stale@cutoff`: before the earliest expiry plus grace.

`superseded` is a label. Replaying old evidence does not move expiries, so it
cannot restart grace (LIFE-8). Verified withdrawals are honored even if
unlogged or expired. Their expiry never reinstates the root (LIFE-11).

**Placeholders, recorded in every report:**

- envelope: DSSE with placeholder predicate URIs;
- predicate encoding: `placeholder-json-v0`;
- record hash: SHA-256;
- signatures: Ed25519;
- tree: `rfc9162-sha256`.

None is a DEC-1, DEC-2, DEC-4 or DEC-5 decision. Byte figures are placeholder
bytes.

## Correctness

**Hand fixtures** ([`fixtures.py`](rote05/fixtures.py)): 30 scenarios and 245
steps. Each step feeds real signed bytes to the client. The
[oracle](rote05/oracle.py) gets only the declared abstract facts (signer,
signature validity, sequence, expiry, log index, valid cosigners) and restates
the rules; it shares no code with the client. A literal expected outcome is
written by hand. `check` requires all three to agree. The fixtures cover:

- cold and cached acceptance, the stale window, and checkpoint renewal;
- clock uncertainty and grace zero;
- replay that must not restart grace, and that grace never covers first
  acceptance;
- bit-flipped signature, wrong key, a key listed for the wrong kind, unknown
  control schema, oversized envelope and bundle cap;
- bundle length, digest and binding faults;
- expired discovery or embedded status, an unlogged record, and a record logged
  after the client's checkpoint;
- witness threshold, a duplicated witness, an unlisted witness, checkpoint
  rollback, same-size fork, larger fork with a bad consistency proof,
  future-issued and over-age checkpoints;
- newer withdrawal against an older still-signed positive record, older
  discovery replay, withdrawal expiry, withdrawal during grace, reinstatement
  naming the withdrawal, no reinstatement after a purge-class withdrawal,
  equivocation, superseded (retained and marked, never newly selected), and a
  withdrawn variant excluded at first acceptance;
- restart with persisted state, and lost rollback state (shown as a GAP, below);
- rotation and retirement, a retired key's historical records (embedded status,
  logged after retirement, bundle bindings with and without log-order proof),
  missed rotations and skip, anchor threshold (one key, publication keys), and
  compromise (including bindings signed by the compromised key);
- authority ordering (a record by a new key logged before its grant).

**Mutation tests** weaken one rule each:

- ignore withdrawals;
- skip inclusion verification;
- witness threshold 1;
- unbounded grace;
- make purge-class reasons reinstatable;
- downgrade compromise to retirement.

Each mutation makes fixtures disagree.

**Proof and signature vectors:** RFC 9162 roots and proofs are checked against a
brute-force MTH for every size up to 41, plus a hand-computed 3-leaf vector. The
DSSE PAE spec example and RFC 8032 Ed25519 test vector 1 are reproduced.

**Simulation invariants** ([`sim.py`](rote05/sim.py)): the simulator keeps its
own ledger of the evidence each client successfully received. On every sampled
`use()` it checks:

- no use after a delivered withdrawal;
- no use without delivered evidence;
- no `fresh` past the ledger's earliest expiry;
- no `stale` past expiry plus grace;
- no use of evidence signed by a key the client knows is compromised.

Tests show the checks catch a client that ignores withdrawals and one that
always says `fresh`.

## Spec ambiguities and findings while building

These changed the harness or are measured, not hidden.

1. **Discovery embeds one status but lists many roots.** The record-kind table
   lists "roots per context variant", "status record" (singular) and one root
   bundle. In 00's catalog, 434 purls carry 800 roots (up to 8). Implemented: one
   embedded status per root and one bundle per purl. Acceptance per subject
   (TRUST-30) then needs a rule for a discovery with one withdrawn or superseded
   variant. Implemented: exclude that variant, accept its siblings.
2. **Status renewal forces discovery re-issue.** LIFE-3 embeds the current status
   in discovery, and LIFE-8 requires current discovery evidence for continued
   use. Every status renewal therefore re-signs and re-logs one discovery per
   purl as well: renewal signatures and log leaves = roots + purls per round.
3. **Checkpoint validity sets the offline window.** LIFE-8 counts the checkpoint
   among the evidence a retained view requires. A client offline longer than the
   checkpoint validity goes stale even while its status is valid for a day. The
   first run, with client polling tied to status validity, was 45% stale for
   this reason. Clients now poll checkpoints at the checkpoint cadence.
4. **Retired keys strand records that have no log position.** LIFE-12 accepts a
   retired identity's record only with log-order proof. LIFE-17 requires
   inclusion proofs only for discovery. As a result:
   - Embedded statuses, and permanent Admission/Result records inside bundles,
     carry no position.
   - After retirement, every new client refuses every bundle signed by the old
     key. The simulation found this; it was not designed in.
   - Implemented: bundles may come with inclusion proofs for their bindings
     (`binding_incls`). Withdrawals (never renewed) are re-signed once at
     rotation.
   - The spec does not say whether either is required.
5. **Newly granted authority after rotation.** LIFE-15 asks clients relying on
   newly granted authority to verify log order. Renewals carry no inclusion
   proof, so order is enforced only where a proof exists (first acceptance,
   anchors, bindings). Renewals by a newly granted key are accepted once the
   anchor is.
6. **Compromise of a binding signer.** LIFE-12 requires reissued claims. A
   retained view whose Admission/Result was signed by a compromised key is
   refused until it is re-accepted with re-issued bindings. A status renewal
   alone does not cure it.
7. **Lost rollback state is a rollback window (GAP).** After state loss, a
   reinstalled client accepts a pre-withdrawal discovery that is still valid and
   logged, and the withdrawn root is `fresh` again. TRUST-7 and LIFE-8 only
   forbid claiming protection or using stale views. The exposure equals a
   brand-new client's: up to one discovery/status validity. It is bounded only
   by short validity or an always-current withdrawal list.
8. **Adverse records.** Implemented fail-safe: a verified withdrawal is honored
   even if expired or unlogged. The spec says a "known" withdrawal overrides,
   but not whether an expired or unlogged one is known.
9. **Checkpoint renewal at an older issuance.** The comparison table accepts the
   same size and root as a renewal. It does not say what to do when the offered
   one was issued before the retained one. Implemented: refuse, so validity
   cannot be rolled back.
10. **Purge scope.** LIFE-7's "within that scope" can mean the affected
    publication or the issuer's namespace. Under the namespace reading, a purge
    also strips byte-identical content from other publications in the same
    namespace, and FRESH-3 forbids reuse by hash match. Both readings are
    implemented and measured on 00's shared digests.
11. **Witness cosignature delivery** (existing issue): cosignatures are served
    with the checkpoint here.
12. **Split view needs retained state or honest overlap.** A client with a
    retained honest checkpoint always refuses a fork (consistency). A new or
    state-lost client accepts a fork whenever `threshold` witnesses collude. This
    is the FRESH-6 assumption, made concrete in the split-view table.

## First unscored results (2026-11-15)

These figures are from run `20261115T194831Z` (dirty tree), which took about 9
minutes on one core with nice. The test bed was 800 roots, 434 purls and 21
consumers over 4 simulated days. Faults during the run:

- a key rotation, with retirement 30 h later;
- a 4 h operator outage and a 3 h log outage;
- 8 h and 4 h outages of two of the three witnesses, overlapping;
- a 10 h partition of 25% of clients;
- a restart of half the clients;
- one lost state;
- a compromise of the active key;
- 24 withdrawals.

Clients are assigned round-robin to three connectivity profiles: `connected`,
`nightly-offline` (22:00–06:00), and `travel` (one 36 h offline stretch).

**Correctness.**

- Fixtures: 0 mismatches.
- Simulation invariants: 0 violations in every candidate.
- Split view: a client that retained an honest checkpoint refused every fork. A
  new client accepted a fork only when at least `threshold` witnesses colluded,
  i.e. when the declared assumption failed.

| Candidate (status validity / grace, checkpoint valid) | Fresh: connected / nightly / travel | Fresh+stale, all | Withdrawal observed p95, connected | Stop-use max, any client | Operator sig/day | Client MiB/day, req/day |
| --- | --- | --- | --- | --- | --- | --- |
| `v24h` (24 h / 24 h, 4 h) | 0.960 / 0.747 / 0.633 | 0.967 | 5.8 h | 23.3 h | 3,723 | 1.4, 259 |
| `v6h` (6 h / 6 h, 2 h) | 0.903 / 0.657 / 0.594 | 0.878 | 4.4 h | 8.1 h | 11,133 | 4.6, 850 |
| `v1h` (1 h / 1 h, 0.5 h) | 0.847 / 0.577 / 0.566 | 0.714 | 1.7 h | 1.7 h | 60,245 | 25.7, 4,746 |
| `v6h-3of3` | 0.862 / 0.641 / 0.552 | 0.872 | 4.4 h | 8.1 h | 11,133 | 4.6, 850 |
| `v6h-incl-batched` | 0.894 / 0.657 / 0.594 | 0.878 | 4.4 h | 8.1 h | 11,133 | 4.9, 84 |

- **No candidate meets every draft budget.** The draft recommendation is
  **narrow or redesign**. Every candidate passes the latency, withdrawal,
  compromise, traffic and cost budgets. All of them fail the 0.99 fresh-share
  budget for connected clients. Every candidate except `v24h` also fails the
  0.95 fresh-or-stale budget across all profiles. The cause is the checkpoint:
  witness and log outages longer than checkpoint validity plus grace turn into
  refusals, even for connected clients.
- **About 1,400 samples per candidate** are `refused:not-accepted`. These come
  from the first 15-minute sample, before clients finish bootstrapping. They are
  included in the denominator.
- **Latency is not a constraint.**
  - Cold acceptance of a whole closure takes 0.9 s p50 and 1.4 s p95 (simulated
    network plus measured CPU). Of that, 137 ms p95 is measured verification CPU,
    for about 860 KiB.
  - A cached `use()` takes 1.2–1.5 µs p95.
  - A full closure refresh costs about 108 ms CPU p95.
  - Re-bootstrap after state loss takes about 1 s.
  - Compromise recovery takes 0.25 h for every client.
- **Operator signing is not a constraint.** Measured cost is about 84 µs per
  renewed record. Even `v1h` at an assumed 150 k-purl catalog needs about
  0.5 core-hours/day.
- **Log growth and client traffic scale with validity.** Renewal adds
  roots + purls log leaves per round. At the illustrative 150 k-purl catalog that
  is about 1.1 M leaves/day for `v24h`, 3.6 M for `v6h` and 20 M for `v1h`.
- **Witness threshold costs availability.** 3-of-3 loses about 4 points of
  connected fresh share against 2-of-3 under the same witness outages.
- **Batching cuts requests, not availability.** Batched retrieval cuts client
  requests about 10× (84 against 850 per day).
- **Inclusion on renewal delays renewals.** It refuses 3,396 renewals as
  `not-logged` while the client's checkpoint cannot advance. That costs about
  1 point of connected fresh share.
- **Purge scope makes no difference on this catalog.** 00's 4 shared fact
  digests are all shared between variants of the same purl. Both scope readings
  therefore give 0 collateral publications on real data. The difference shows up
  only in the hand fixture.

## Open decisions for the user before freezing

1. **Availability budgets.** Should offline profiles count, and what fresh share
   is required while the log or witnesses are down? Or is labeled-stale
   acceptable up to the withdrawal window?
2. **Checkpoint as required evidence.** As implemented, retained views need a
   current checkpoint (LIFE-8). Options are longer checkpoint validity, or a
   spec change so that only first acceptance needs a current checkpoint. The
   second weakens split-view detection for long-lived clients.
3. **The withdrawal window (DEC-6).** `v24h` meets ≤ 24 h stop-use with the
   least cost; `v6h` gives about 8 h.
4. **Witness policy (DEC-5).** 2-of-3 or 3-of-3, and whether a new client or one
   that lost state should require extra evidence before first acceptance.
5. **Spec text for findings 1, 4, 6, 7 and 10.**

## Unmeasured (also listed in every report)

- **Real network.** Latency, transfer, outages, connectivity and the clock are
  simulated. Only CPU time of signing and verification is measured on this host.
- **Production signing (DEC-4).** HSM/KMS, Sigstore or short-lived certificates
  are not modeled.
- **An existing log or witness implementation (DEC-5).** tlog-tiles, signed
  notes and witness networks were not used.
- **Static tile serving and storage.** Only leaf counts and hash bytes are
  measured.
- **Bootstrap HTTP rules (BOOT-2).**
- **Delivery directories and object fetches (BOOT-6, SAFE-1).**
- **Publisher-tier admission (TRUST-24/25, PUBLISHER-1).**
- **Realms.**
- **Mirrors (LIFE-9).**
- **Schema upgrades and FRESH-2 support windows.** Only "unknown schema is
  refused" is tested.
- **Push delivery of withdrawals.** Withdrawals arrive at the next refresh.
- **Per-operation memory.**

## Layout

```
config/evaluation-v1.toml   draft contract: candidates, fault scenario, budgets
rote05/                     harness (Python 3.14 + pinned cryptography)
tests/                      `make check`
build/                      ignored: workload.json (from 00), keys/ (test keys)
results/<utc>-<commit>/     ignored: summary.json, report.md
```
