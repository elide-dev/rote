# 02 — Storage layout: implementation

Implements [BRIEFING.md](BRIEFING.md). It compares deterministic partitioning
profiles on experiment 00's real Rust facts, using a verifying client and a logical
oracle. The contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml) is a
**draft**, so every report says **UNSCORED**. Runs become scored only after the
user freezes it.

```sh
mise exec -- make -C experiments run ONLY=02-storage-layout   # build, check, run
make build    # convert 00's facts into workload-v1 (offline, ~8 s)
make check    # 29 unit tests on hand-checked fixtures (no 00 facts needed, ~3 s)
make run      # every layout × every unit, fixtures, edits (~3 min, one core)
```

Requirements: uv and Python 3.14 (stdlib only, `uv.lock` pinned). Nothing needs
network access. `build` and `run` read `../00-useful-coverage/build/facts/`
read-only. If it is missing, both fail and say to run 00 first. They never fall
back to synthetic data. Outputs:
`build/workload/`, and `results/<utc>-<commit>/{summary.json,report.md,
units.json.zst,samples.json.zst}`. The `.zst` files hold raw per-unit and
per-query samples.

## What is compared

All candidates share one encoder ([`rote02/layout.py`](rote02/layout.py)), the
same limits, and the same placeholder encoding. Each candidate changes one
dimension against `indep-hash-v0`:

| Layout | Alignment | Leaf cut | Dictionary | Outlining |
| --- | --- | --- | --- | --- |
| `fixed-count-v0` (reference) | independent | 32 records, positional | leaf-local | off |
| `indep-hash-v0` | independent | key hash, 1/32, clamps 8–128 | leaf-local | off |
| `aligned-hash-v0` | **declaration ranges** (same rule) | same, subdivided inside ranges | leaf-local | off |
| `indep-bytes-v0` | independent | **byte-aware** 4–32 KiB (STORE-4) | leaf-local | off |
| `indep-hash-shared-dict-v0` | independent | key hash | **shared bounded per facet** | off |
| `indep-hash-outline-v0` | independent | key hash | leaf-local | **> 2 KiB** |

A profile identity is `<id>@<digest of all parameters, limits, encoding and hash>`.
Every object header carries it, so changed bytes can never reuse an identity.
Routing nodes are grouped recursively under fanout, depth, and entry limits
(STORE-11). The aligned profile emits one descriptor per range per aligned facet:
explicit empty, a leaf, or a subtree (STORE-6). It also emits a partition root.
Exports keep their own key domain in every profile.

**Workload `workload-v1`** ([`rote02/workload.py`](rote02/workload.py)) has 800
distinct public units and 2.96 M records. The facets are declarations, types
(00's canonical signature), documentation (sparse), occurrences (keyed by owning
declaration), and exports.

**Encoding and hash are placeholders**: `placeholder-json-v0` and
`sha256-placeholder`. They are pluggable via `rote02/objects.py` and recorded in
every identity. Byte figures are placeholder bytes, not codec claims. Those are
01's to make. Counts of objects, requests, round trips, and rewrites are
encoding-independent.

## Correctness (checked in `check` and again in `run`)

- **Lookups**: the [client](rote02/client.py) starts from the root ObjectId alone
  and verifies every object against its parent's id and length. It checks tiling,
  counts, coverage, leaf row order, and interval bounds (MERKLE-4, ROUTE-2,
  STORE-18). Its answers must equal the oracle's, including complete-negative
  answers for absent keys and `unknown` for not-analyzed facets (STORE-19).
- **Determinism**: the same records in shuffled order must give the same root and
  object set (MERKLE-3).
- **Edits**: incremental encoding reuses unchanged groups by identity (MERKLE-5,
  [`cut.recut`](rote02/cut.py)). Its root and object set must equal a clean
  encode, for doc edit, doc add, signature edit, insert, delete, and rename.
- **Bounds**: an over-limit key or row, or an object above the cap, is refused
  with a reason (ROUTE-4, STORE-7). It is never dropped. Stored row counts must
  equal logical counts.

## First unscored results (2026-11-15, 794 units comparable)

Run `20261115T183114Z` (dirty tree) found zero answer mismatches, zero
incremental≠clean results, zero nondeterministic roots, and zero dropped rows.
Every layout needs 1 round trip after bootstrap for a hover at p95, and local
verification takes under 0.6 ms at p95.

- **Alignment does not earn its cost here.** Against `indep-hash-v0`, hover
  requests are unchanged (3.03 vs 3.03 mean) and doc-edit rewrites are unchanged.
  Total bytes are +1%, and routing nodes are 2.4× (7.8 k vs 3.3 k). Mean new
  objects are +18% for insert, +23% for delete, and +13% for rename. Occurrence
  lookups need 3 round trips at p95 instead of 2, because a dense range becomes a
  subtree below the range. Aligned empty descriptors rarely save a fetch, since
  ~32-declaration ranges almost always contain some documentation. Adversarial
  case: with no natural hash boundary, one insert at the front rewrites 177
  objects aligned vs 34 independent. The forced partition cascade reaches every
  aligned facet (STORE-4: no worst-case locality from clamps).
- **Positional cuts fail on edits**: `fixed-count-v0` rewrites 318 objects at
  p95 for a delete (11 for key-hash). It rewrites 390 for a front insert on the
  12 k-declaration fixture.
- **The shared dictionary** saves 7% bytes. But any frequency shift rebuilds the
  dictionary and rewrites the facet (delete p95 263 objects), and hovers make 5–6
  requests instead of 3.
- **Byte-aware cuts** give the fewest objects (60 k vs 81 k) and the lowest
  metadata share (3.5%). They give the best occurrence/prefix tails and are the
  only non-outlining profile that encodes every real unit.
- **Count-only cuts violate ROUTE-4 on real data.** 4–6 real units, with
  signatures up to 135 KiB, produce leaves above the 256 KiB object cap under
  count-clamped cuts. With rows up to `max_row_bytes` and up to 128 rows per
  leaf, no count clamp can guarantee the cap. Count-only profiles need outlining
  (or a row bound of cap/max-count ≈ 2 KiB). That is a spec-level finding for
  STORE-3/ROUTE-4.
- **Cross-context sharing**: leaves carry no unit identity, so the store
  deduplicates 10–16% of bytes across units. This connects to 00's observation
  that declaration parts repeat across contexts.

The draft budgets were all met by every layout in that first run. Two proposals
were therefore added afterwards and are marked as such in the config:
`max_structural_edit_new_objects_p95` and `max_refused_units`. Run
`20261115T183457Z`, with those added and the measurements otherwise unchanged,
would leave only `indep-bytes-v0` and `indep-hash-outline-v0` meeting every
proposed budget, with the simplest being `indep-bytes-v0`. It is unscored and is
not a decision.

## Findings recorded while building

- **54% of real occurrences (1.31 M of 2.43 M) have no public owning
  declaration.** They lie in private items and impl blocks, which 00 does not
  record. They are keyed under a per-file anchor (`~file:`), which sorts after
  every declaration key. Under alignment, these land in the last range and form
  its densest subtree.
- 00's occurrence positions are absolute file line/column. MODEL-6 wants spans
  relative to declaration anchors, so here an edit above a declaration would
  rekey occurrences. Edits in this experiment do not move lines.
- "Who references X" is not answerable from occurrences keyed by owner. It needs
  the MODEL-7 out-reference facet, which no candidate builds.

## Unmeasured (also listed in every report)

Codec sizes (01), network time (counts only), the delivery layer (packs,
compression, delivery directories, STORE-14..17/23/32), native memory (Python
tracemalloc encoder peak only, no client peak), the final hash (DEC-2),
references-by-target, anchor-relative spans, visibility runs, a second language,
and client use of the partition table.

## Open decisions for the user before freezing

1. Thresholds in `[budgets]`, especially the two added after the first run, and
   whether placeholder-byte budgets should wait for 01.
2. Which layouts to keep. The evidence so far points to dropping
   `fixed-count-v0` (as anything but the reference),
   `indep-hash-shared-dict-v0`, and alignment. The choice between byte-aware cuts
   and key-hash plus outlining remains, and so does the ROUTE-4 constant
   arithmetic for count-only profiles.
3. Whether the `[decision]` rule for alignment, which uses means against
   `indep-hash-v0`, is the comparison wanted.

## Layout

```
config/evaluation-v1.toml   draft contract: layouts, limits, queries, edits, budgets
rote02/                     harness (stdlib-only Python)
tests/                      `make check`
build/                      ignored: workload-v1 records + manifest (input digests)
results/<utc>-<commit>/     ignored: summary.json, report.md, raw samples
```
