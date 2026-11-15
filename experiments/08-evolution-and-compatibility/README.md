# 08 — Evolution and compatibility: implementation

Implements [BRIEFING.md](BRIEFING.md) for 00's launch scope: Rust/Cargo,
exact `invocation-closure-v1` contexts, and the three launch operations. It
models an explicit support matrix: schema, resolver, hash algorithm,
toolchain, client version and producer version. Then it runs every cell
against an oracle on 00's real facts, and on fixtures with hand-computed
answers. The contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml)
is a **draft**, so every report says **UNSCORED**.

```sh
mise exec -- make -C experiments run ONLY=08-evolution-and-compatibility   # build, check, run
make build    # verify both pinned toolchains; stage the subset; cargo fetch (network)
make check    # 38 tests on hand-checked fixtures (no 00 data, no network, <1 s)
make run      # offline: extract subset x 2 toolchains (~1 min), matrix on 00's facts, cost
```

Requirements: uv and Python 3.14 (stdlib only, `uv.lock` pinned). Two pinned
rustup toolchains, which `build` verifies by commit hash and never installs:

- `nightly-2026-10-09`: 00's toolchain;
- `nightly-2026-09-16`: rustc 1.100, the previous release cycle.

Install them with `rustup toolchain install <name>`. Both emit rustdoc JSON
format 61.

`build` and `run` read 00's outputs read-only: `build/facts`,
`build/downloads`, the corpus manifest and `rote00/`. They fail with
"run 00 first" if those are missing. `run` also imports 04's
`rote04.model.decl_urls` read-only.

`build` needs network access to crates.io (index and static) for the subset's
locked closures only. It stores Cargo state in `build/cargo-home`. `run` is
offline (`cargo --offline`). Cargo runs with `-j 4`, and every target runs
under `nice -n 10`. The matrix runs single-threaded.

Outputs go to `results/<utc>-<commit>/`:

- `summary.json` and `report.md`;
- `inventory.json`: the compatibility inventory for 09;
- `raw.json.zst`.

## What is compared

**Axes and versions** ([`config/support-v1.toml`](config/support-v1.toml),
[`rote08/model.py`](rote08/model.py)):

| Axis | Launch (M0) | Expansions exercised |
| --- | --- | --- |
| Declaration schema | `rust.decl@1` | E1: `rust.decl@2` replaces it. `deprecation` moves to a linked `rust.deprecation@1` annotation (MODEL-28), and a derived `summary` is added. |
| Resolver / capability | `resolve-unit-v1` (no layer) | E2: a `rust.bindings@2` layer (`resolve-decl-v2`) backfilled over historical units, plus a new `refs-to-decl` operation |
| Hash algorithm | `sha256` | E3: `blake2b-256` rehash of the same canonical bytes (EVOLVE-6) |
| Toolchain (part of the exact context) | `nightly-2026-10-09` | E4: `nightly-2026-09-16`, measured on a real subset |
| Key scheme | `invocation-closure-v1` | none on real data (fixtures only: cross-scheme keys never match) |
| Descriptor, type forms, extensions | `rote.variant@1`, rustdoc kinds at format 61 | fixtures only: `rote.variant@2`, `rust.decl@3` with a new type form, `ext.*` required extensions |
| Clients | C1 (decl@1, sha256, 3 ops) | C2 (all schemas and algorithms, prefers decl@2), C3 (dropped decl@1) |
| Producers | producer-1 (v1) | producer-2 (v2 + layers), producer-3 (rehash); mixed per package in S2 |

SpecIds are `name@major#<digest of the definition>`, pinned in the policy and
tests, so an existing identity can never gain fields.

**Variants** ([`rote08/deploy.py`](rote08/deploy.py)) are immutable root
descriptors (EVOLVE-2). Each one carries an exact context, the schema of each
facet and layer, object identities, required extensions, declared coverage,
producer and release.

The operator **inventory** enforces the policy:

- unsupported schemas, algorithms, key schemes, descriptors and toolchains are
  refused at publication;
- retirement inside a support window is refused (FRESH-2);
- a withdrawn package is never republished (late replay), and a withdrawal
  overrides compatibility retention (EVOLVE-3).

A **discovery index** is maintained incrementally and compared with a clean
rebuild after every transition, as in 04.

**Clients** ([`rote08/client.py`](rote08/client.py)) try the variants listed
for their own exact context in preference order. They record the first failing
check for each variant, in this order:

1. state (withdrawn or retired);
2. descriptor;
3. capability;
4. schema;
5. algorithm;
6. required annotation;
7. extension;
8. malformed bytes.

A unit with no usable variant is refused with that reason set, or `uncovered`
when nothing is listed for its context. One operation's failure never blocks
another (EVOLVE-1). Scope operations return the answered part as `incomplete`.
Nothing refused is ever returned as an empty complete answer (EXTEND-4).

**Oracle** ([`rote08/oracle.py`](rote08/oracle.py)): values come straight from
the producer's source facts (00's v1 facts), never from published objects. The
expected *outcome* of each (client, snapshot, unit category, operation) cell is
written by hand in [`config/matrix-v1.toml`](config/matrix-v1.toml). That table
is the compatibility matrix this experiment publishes. Each answer is
classified as one of:

- `correct` or `clean-refusal`;
- `wrong-answer`;
- `false-complete`;
- `unexpected-refusal`;
- `wrong-reason`.

**Known-unsound controls**, which must be caught:

- `naive` takes the newest variant whatever its state or schema, and reads
  missing objects or fields as empty;
- `nearby` (toolchain axis) substitutes the baseline toolchain's variant of the
  same unit.

The comparison must also catch a deliberately forgetful incremental index (a
test).

## The evolution sequence ([`rote08/scenario.py`](rote08/scenario.py))

| Snapshot | State |
| --- | --- |
| S1 launch | v1 for every unit |
| S2 mixed producers | v2 without layers for half the packages (H); annotation backfilled for half of H; v1 everywhere |
| S3 dual publication | v1 + v2 with annotation and bindings for every unit |
| S4 withdrawals | package A withdrawn (hazardous-data, all variants); B's v2 withdrawn (correctness) |
| S5 rollback | early retirement of decl@1 refused (window); every v2 withdrawn (correctness); v1 still serves |
| S6 retired | fixed v2 republished (A refused: late replay; a duplicate delivery ignored); decl@1 retired after its window |
| S7 rehashed | blake2b-256 copies of v2; sha256 variants retired |

On real data, A is the package with the most units, so withdrawing it does the
most damage to scope queries. Every snapshot asks the same seeded queries:

- declarations, a quarter of them deprecated (to exercise the moved field) and
  a tenth absent keys;
- prefix, references and refs-to-decl over 00's views.

## Toolchain axis ([`rote08/extract.py`](rote08/extract.py), [`churn.py`](rote08/churn.py), [`toolchain_axis.py`](rote08/toolchain_axis.py))

`run` extracts three of 00's host configurations under both toolchains:
`ripgrep/host`, `fd-find/host` and `du-dust/host`. Each is one cold, offline
`cargo doc` through 00's own recording wrapper, with 00's own keys and facts
code. Cargo gets the same allowlisted environment as 00. Units are paired
across toolchains by package, crate, crate types, target and cfgs. Facts are
compared twice:

- as extracted;
- modulo dependency keys. Facts name extern crates and reference targets by
  exact key, so a toolchain change renames them even when nothing else
  changes.

The baseline extraction is also checked against 00's recorded keys and facts.

## First unscored results (2026-11-15, run `20261115T202843Z`, dirty tree)

The run took 472 s wall in total on a shared, loaded machine (load 15 at the
start): about 2 minutes of extraction and 328 s of analysis. Peak RSS was
1.4 GB.

- **Correctness on real data.**
  - 800 units, 21 views, 7 snapshots × 3 clients × 232 queries, over 50
    transitions.
  - 0 wrong answers, 0 false completeness claims, 0 unexpected refusals and 0
    wrong reasons.
  - 0 differences between the incremental discovery index and a clean rebuild.
  - The policy refusals were exactly the predicted ones: early retirement and
    the late replay of the withdrawn package.
  - The naive control was caught at every snapshot (45–201 silent wrong
    answers).
- **Coverage moves with capability, explicitly.**
  - C3 (dropped decl@1) answers declarations for 0% of units at S1, 23% at S2
    (annotated units only), and 100% from S3.
  - C1 keeps prefix and references after decl@1 retires (S6, EVOLVE-1), but
    loses everything after the sha256 retirement (S7).
  - refs-to-decl is refused (`capability`) until the bindings backfill (S3),
    and again after the rollback (S5).
- **Toolchain axis** (3 host configurations, 118 paired units, both rustdoc
  JSON format 61):
  - Exact keys: 0% equal.
  - Facts as extracted: 0.8% equal. Modulo dependency keys: 39% equal.
  - Declarations modulo keys: 78% of units equal; 214 of 17,286 records differ,
    almost all in `signature` (trait impl lists, types referencing std).
  - Exports modulo keys: 100% equal.
  - References modulo keys: 42% of units equal.
  - The nearby-toolchain control gives wrong declaration answers on 21 of 300
    (7%) and wrong references on 5 of 12. Substituting another compiler's facts
    is unsound, as exact context assumes.
- **Cost** (placeholder bytes; CPU against 00's 372 s rustdoc CPU for the same
  800 units):

  | Expansion | Storage | CPU |
  | --- | --- | --- |
  | E1 dual publication | +13.9 MiB (×1.37 of 37.3 MiB launch) | 1.3 s (0.4%) |
  | E2 bindings backfill | +4.5 MiB (×1.12) | 0.6 s (0.2%) |
  | E3 rehash | ×2.15 if stored per identity, 0 if aliased | 0.8 s |
  | E4 second toolchain | +80% (content addressing dedupes only 20% of bytes) | 1.03× baseline extraction (about 1,234 s CPU extrapolated to 00's corpus) |

  With E1 and E2 together, dual publication is ×1.49.
- **Draft budgets** were all proposed before the first run, and every one
  passes. Several sit exactly at their threshold:
  - supported combinations: 4 of 4;
  - active variants per unit: 2 of 2;
  - dual-publication storage: ×1.49 against a ×1.5 limit.

  Under the draft rule, M0 is retained. E1–E3 are rejected because no
  consumer is named, though they are cheap. E4 is "accepted" only because the
  config names an *assumed* consumer. None of this is a decision.

## Findings recorded while building

1. **00's keys are not reproducible with its current environment handling.**
   This harness drives 00's own wrapper, keys and facts code with 00's
   allowlisted Cargo environment. As extracted, 0 of 153 keys match 00's
   recorded run. All 153 keys and facts match once exactly two variables are
   dropped from the recorded compiler environments:
   - `SHLVL`, injected by the `/bin/sh` shim;
   - `__CF_USER_TEXT_ENCODING`, injected by macOS. It embeds the uid.

   00's earlier full-environment run saw both in its base environment and
   treated them as ambient. Under the allowlist (commit 2a4394a) they become
   key material, so keys now vary by machine user. 00 should ignore or pass
   through both. This experiment does not edit 00.
2. **00's `build/runs/*/run.json` and invocation records from that earlier run
   hold the full shell environment.** That includes credential variables. They
   sit in ignored `build/` and are not in committed evidence (checked). They
   should still be deleted or regenerated.
3. **Facts embed their dependencies' exact keys** (extern crates in signatures,
   reference targets). Any key change upstream, such as a toolchain change,
   rewrites dependents' facts even when their content is unchanged. Equality
   across toolchains is 0.8% as extracted and 39% modulo keys. Content
   addressing therefore dedupes only 20% of a second toolchain's bytes.
4. **Moving a field to a linked annotation makes the downgrade lossy without
   the annotation.** decl@1 cannot say "unknown", so the converter refuses
   rather than writing `deprecation: null`. Rollback needs either the
   annotation or the retained v1 objects. The naive control shows the
   failure: it reads a missing field as "not deprecated" on 1/4 of sampled
   declarations.
5. **An algorithm migration leaves old-algorithm links inside linked layers.**
   After the rehash, 1,584 annotation and bindings objects still name their
   subjects by sha256 (EVOLVE-6 requires keeping the target's identity). A
   client that drops sha256 loses declarations and refs-to-decl, but not
   prefix, until those layers are reissued.
6. **Retiring one schema kills only the operations that need it.** C1 keeps
   prefix and references from the v2 variant after decl@1 retires, because
   exports@1 and refs@1 are shared (EVOLVE-1). This makes per-operation, not
   per-variant, compatibility the natural unit of the support matrix.
7. **Withdrawn variants stay listed as status records.** Refusal reason sets
   therefore keep saying `withdrawn` long after the event, for example C1's
   declarations at S6 and S7. The table must encode these sets, so each
   refusal is attributable.
8. A first toolchain-axis run published each variant under its *paired*
   context as well as its own, so clients matched across toolchains. That was
   a harness bug: variants are now published under their own exact context
   only. The cross-check caught it as wrong answers.

## Spec coverage

| Requirement | Covered by |
| --- | --- |
| EXTEND-1, MODEL-26/28 | Pinned SpecIds; strict validation (unknown kind or field is malformed); the annotation is a separate object linked by identity |
| EXTEND-2 | Bindings backfilled over historical units. `refs-to-decl` is refused (`capability`) where the layer is absent, never answered empty |
| EXTEND-3 | Enrichment as separate layers; v2 supersedes v1 variants explicitly (superseded variants are unlisted) |
| EXTEND-4 | Omitted type forms make lookups incomplete; unresolved re-exports make prefix incomplete; the naive control is caught rendering a moved field as absent |
| EXTEND-5, EXTEND-6 | Partial: the resolver mapping is a separately identified layer. No search projection or embedding generation exists (unmeasured) |
| EVOLVE-1/2/3/5/6/7 | Variant selection and refusal semantics; policy windows; preserving and lossy converters with loss reports; rehash with old-algorithm links; all five EVOLVE-7 cases in `tests/test_cases.py` |
| FRESH-2 | Declared variants, windows, and withdrawal override classes in `support-v1.toml`; early retirement refused |
| MODEL-27, SAFE-6, BOOT-7 | Opaque relay (byte identity only); unsupported vs malformed outcomes; unknown descriptor blocks only that variant |
| PROOF-7, PROOF-11 | `inventory.json` lists supported capabilities, conformance vectors (test ids), differential checks and gaps. Every schema in the policy has positive and negative vectors |
| INTEROP-1 | Capability statements for the relay, clients and converters. No native adapters (no consumer) |
| LAUNCH-1, LAUNCH-5 | Supported and unsupported combinations listed. Expansions without a named consumer are rejected by the draft rule |
| DEC-7 | Windows expressed in releases. Exact windows and the mandatory client set are left open (below) |

INTEROP-2 to INTEROP-5 need native artifacts, which have no consumer, so they
are not exercised. The current spec has no INTEROP-3 (it was renumbered).

## Unmeasured (also listed in every report)

- Embedding generations: none are enabled.
- Native IDE adapters: no consumer.
- A second key scheme on real data: none is specified.
- DEC-1 and DEC-2: placeholder encoding and hashes.
- Real package version bumps: 00 pins one lockfile per project.
- New type forms, required extensions and descriptor versions on real data:
  fixtures only.
- Machine-checked proofs: none exist.
- The toolchain axis beyond 3 configurations: full-corpus CPU is extrapolated.
- Wall-clock migration time under concurrent load.

## Open decisions for the user before freezing

1. **Consumers for E1–E3.** None is named, so the draft rule rejects them
   (LAUNCH-5), even though each costs under 0.5% of rustdoc CPU and at most
   ×1.37 storage. Name a consumer (for example, an IDE that needs `summary`, or
   refs-to-decl for go-to-definition), or keep M0 only.
2. **E4: a second toolchain.** Each supported toolchain costs about a full
   extraction, and nearby substitution is unsound (7% of declarations differ).
   Is "clients on the previous nightly" a real consumer? Or should clients be
   required to use the pinned toolchain and fall back to local extraction?
3. **Support windows and the mandatory client set (DEC-7).** The windows here
   are logical releases: decl@1 for 3 releases after decl@2, and sha256 until
   release 5. Choose real durations. Also decide whether a successor-only
   client (C3) is allowed before the predecessor window ends.
4. **Budgets.** Several pass exactly at their threshold: 4 combinations,
   2 variants per unit, and ×1.49 storage. Keep them, or tighten them to force
   a choice between E1 and E2 during one window?
5. **00 fix** for `SHLVL` and `__CF_USER_TEXT_ENCODING` (finding 1), and
   whether 00's scored evidence needs a reproducibility note.
6. **Spec ambiguities:**
   - FRESH-2's "eligible compatible variant" is per schema here; the operator
     cannot know each client's capabilities.
   - Should withdrawn status records stay listed indefinitely?
   - Must a rehash reissue linked layers with new-algorithm subject links?
     EVOLVE-6 keeps old links, which strands single-algorithm clients.
   - EXTEND-6 mixes production conformance with search projections. Only the
     former is exercised here.

## Layout

```
config/evaluation-v1.toml   draft contract: inputs, toolchains, subset, queries, candidates, budgets
config/support-v1.toml      operator support/retirement policy and pinned schema identities
config/matrix-v1.toml       clients, snapshots, hand-written expected outcome of every cell
rote08/                     harness (stdlib-only Python)
tests/                      `make check`: model, matrix (hand-computed answers), special cases
build/                      ignored: cargo-home, staged subset, extract/<toolchain>/{runs,facts,repro-facts}
results/<utc>-<commit>/     ignored: summary.json, report.md, inventory.json, raw.json.zst
```
