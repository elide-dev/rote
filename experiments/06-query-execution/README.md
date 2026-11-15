# 06 — Query execution: implementation

Implements [BRIEFING.md](BRIEFING.md). It runs experiment 00's own sampled
`references` and `prefix` queries as complete queries over canonical column leaves.
Each query runs under a scalar reference path, two SIMD scans, a materialized
aligned path, and decode-then-project. The contract
[`config/evaluation-v1.toml`](config/evaluation-v1.toml) is a **draft**, so every
report says **UNSCORED**.

```sh
mise exec -- make -C experiments run ONLY=06-query-execution   # build, check, run
make build    # Rust engine, release (-j 4, niced; ~5 s warm cache)
make check    # encoder tests + every variant/kernel on fixtures (no 00 facts, ~3 s)
make run      # trace from 00, correctness on every query, timed run (~1 min)
```

Requirements: Rust 1.99.1 (pinned in [`mise.toml`](mise.toml), crates locked in
`engine/Cargo.lock`), a C compiler for `zstd-sys` and `sha2-asm`, uv and
Python 3.14 (stdlib only, `uv.lock`). `build` needs the locked crates from
crates.io or the local Cargo cache. `check` and `run` are offline. `run` reads
`../00-useful-coverage/build/facts/` and 00's harness read-only. If 00 has not run,
`run` fails and says to run 00 first. Outputs:
`results/<utc>-<commit>/{summary.json,report.md,samples.json.zst}`. The samples
file holds every raw timed sample.

## What is compared

**Leaves** ([`schema/leaves-v1.json`](schema/leaves-v1.json)) are strict Bebop
2026 bytes:

- `RefLeaf` is copied verbatim from 01's `pilot-v1`. It has a leaf-local string-set
  dictionary and five row-aligned `uint32` columns.
- `ExportLeaf` is experiment-local and uses the same conventions (dictionary plus
  `name`/`path`/`kind` index columns). It has no codec evidence from 01.

The Python encoder ([`rote06/leaf.py`](rote06/leaf.py)) writes them from the wire
rules. The Rust reader ([`engine/src/wire.rs`](engine/src/wire.rs)) shares no code
with it.

**Leafings**:

- `unit`: one leaf per unit and facet. Leaves run up to 5 MiB, with no object cap.
- `cut32k`: greedy byte-bounded leaves of at most 32 KiB. This is the upper bound
  of 02's byte-aware front-runner, but without content-defined cuts, since nothing
  here is edited.

**Variants**, all in [`engine/src/`](engine/src/):

| Variant | Predicate over | Validation index check | Conversion |
| --- | --- | --- | --- |
| `decode` | owned rows (decode-then-project, QUERY-11 reference) | scalar | every row to owned strings, per query |
| `scalar` (reference) | canonical unaligned bytes, element loop | scalar early-exit | none |
| `autovec` | canonical bytes, fixed 16-lane portable chunks (compiler may vectorize) | chunked max | none |
| `neon` | canonical bytes, NEON byte loads, 16 lanes per step + scalar tail | NEON max | none |
| `mat-neon` | 64-byte-aligned, zero-padded native `u32` blocks, NEON | NEON max | 5 ref columns copied; export names remapped to UTF-8 rank |

**Operations.** These semantics were fixed before optimizing (QUERY-7, in
[`exec.rs`](engine/src/exec.rs)):

- `references(t)` resolves `t` by value in each leaf's dictionary, by binary search
  in canonical encoded-byte order. If `t` is absent, the leaf is skipped. Otherwise
  the query does an equality scan of the `target` column and reads the selected
  file/line/col/len.
- `prefix(p)` evaluates the byte prefix once per dictionary entry (QUERY-6) and
  applies the resulting mask to the `name` column. NEON and autovec use a
  multi-equality scan when at most 4 entries match. Otherwise they fall back to the
  scalar bitmap lookup, and the fallback is counted.
- `mat-neon` prefix uses a precomputed UTF-8 rank order, so the matching entries
  form one contiguous rank range. The predicate becomes a two-instruction range
  test.
- Answers are sorted tuples, identical to 00's `answer()`.

**Timing boundaries.**

- *Cold*: the compressed object is in memory, then zstd, SHA-256 against the
  ObjectId, strict validation, any conversion, predicate, and retrieval with
  sorting. Each phase is timed separately.
- *Warm*: views were validated once and are reused under PERF-1; aligned buffers
  are cached under identity (ObjectId, `MAT_REVISION`). Warm times the predicate
  and retrieval. Decode-then-project still decodes on every query.

Per-query allocation and peak live bytes come from a counting global allocator.
The run checks correctness on every one of 00's 7,200 queries under every variant
and leafing, then times the first 25 queries per operation per 00 run:
2 cold repetitions, then 1 warm-up and 5 warm repetitions, with variant order
rotated. A synthetic single-leaf suite (16 to 262,144 rows; one row up to 100%
selected) locates the kernel break-even. Reports label it synthetic.

## Correctness (`make check`, and again in `run`)

Expected answers never come from the engine:

- **Fixtures**: 265 cases and 1,140 queries, with oracle answers computed from
  logical rows ([`rote06/fixtures.py`](rote06/fixtures.py)). They cover:
  hand-checked leaves; empty and single-row leaves; 1 to 1,000 rows across vector
  widths with all/none/first/last/every-3rd/lane-15 hits; `u32::MAX` and high-bit
  values; a 300-entry dictionary; string-order quirks (256-byte strings sort
  before 1-byte strings in encoded order); embedded NUL; non-ASCII text;
  dictionary-id collisions across leaves; and 120 seeded random leaves. Every
  variant runs at **start offsets 0..63** and against a copy that **ends at a
  PROT_NONE guard page**, so any overread would fault (QUERY-3).
- **Validators** (QUERY-10):
  - Every truncation of every fixture leaf (706 k) gets the same rejection from the
    scalar, autovec and NEON kernels.
  - So do 7,560 seeded byte mutations. For the 2,876 accepted mutants, every
    variant's answers must equal decode-then-project.
  - 29 forged leaves each break one rule and must get the expected class
    (`malformed` or `limit`). The rules cover: order, duplicates, unused entries
    (ENC-11), out-of-range and high-bit indexes, row misalignment, bad UTF-8 and
    surrogates, terminators, counts over 2^20 (`limit`, refused before
    allocation), count/length overflow, non-minimal boundaries, noncanonical
    directories, missing or unknown columns, and trailing bytes.
- **Bindings**: a selection applied to a different leaf is refused (QUERY-5).
  A materialized buffer is not reused across ObjectIds or conversion revisions. An
  over-limit leaf yields a refusal, never a complete negative (QUERY-7). Tampered
  bytes fail authentication.
- **Real traces**: 00's queries are reproduced with 00's harness and seed. Their
  expected digests come from 00's `answer()` over its JSON facts, cross-checked
  against the logical oracle. `run` fails on any mismatch, validator disagreement
  or rejected real leaf.
- **Mutation test of the harness**: an injected off-by-one in the NEON tail loop
  made `check` report 7,081 failures.

## First unscored results

Run `20261115T193151Z` (dirty tree; shared host, load average about 4; see the
report for every table). Correctness held throughout: 0 answer mismatches in
68,800 compared answers and 0 validator disagreements. Medians, single-threaded:

| | scalar | neon | mat-neon | decode |
| --- | --- | --- | --- | --- |
| references, unit, warm p50 / p95 | 2.7 / 9.7 µs | 0.79 / 2.0 µs | 0.62 / 1.8 µs | 285 / 890 µs |
| references, cut32k, warm p50 / p95 | 1.9 / 6.3 µs | +16% / +7% | +11% / +2% | ≈ 300 µs |
| prefix, unit, warm p50 / p95 | 4.9 / 44 µs | no change | 1.4 / 2.8 µs | 26 / 329 µs |
| references, unit, cold p50 / p95 | 578 µs / 1.69 ms | +5% / +4% | +2% / +1% | -19% |
| prefix, cut32k, cold p50 / p95 | 128 / 925 µs | +0% / +1% | -36% / -117% | -11% |

What this says so far:

- **Cold complete queries do not benefit from SIMD or materialization.** Zstd
  (about 45% of cold time), SHA-256 (about 40%) and strict validation (about 15%)
  dominate. The predicate is under 1%. The vectorized index-domain check shaves
  about 10% off validation, which is 2–5% of the total.
- **Warm references on large leaves benefit.** NEON over the unaligned canonical
  bytes is 3.4× scalar at p50. Aligned materialization adds only about 20% on top
  of NEON. Measured against NEON, materialization breaks even after about 94 warm
  queries (median) and never for 13% of queries.
- **With 32 KiB leaves the gain shrinks to noise.** Each leaf is small, and most
  in-scope leaves (35 of 37 on average) are skipped by the dictionary lookup before
  any scan happens.
- **Prefix: canonical-order SIMD cannot help.** The cost is the per-entry prefix
  test over the dictionary. Canonical encoded-byte order is not UTF-8 order
  (QUERY-6), so matches are not contiguous. The UTF-8 rank materialization makes
  warm prefix 3.4× faster at p50 and 16× at p95. But its conversion (a full
  dictionary sort, about 300 µs) makes cold prefix slower, and it breaks even only
  after about 20 queries per leaf set.
- **At ≥ 50% selectivity every variant ties.** Synthetic leaves show retrieval and
  sort dominating there. The kernels separate only on large leaves with few
  matches. At 262 k rows and one match: scalar 91 µs, autovec 33 µs, NEON 15 µs,
  mat-neon 11 µs (scalar measured 63 µs in an earlier run: noise).
- **Peak per-query allocation is bounded.** Direct variants peak at ≤ 2.6 MiB
  (p95, cold) and allocate about 1–6 KiB warm. Decode-then-project peaks at
  9.8 MiB and is 100× slower warm.

Draft budgets: every latency, memory and correctness budget would pass. Only one
`max_materialization_break_even_queries` case would pass: unit/references against
scalar, at a median of 6.2. The kept-optimization rule (≥ 10% at p50 and p95)
would keep `neon`, `autovec` and `mat-neon` for warm references on unit leaves,
and `mat-neon` for warm prefix. It would keep nothing for cold queries.

## Findings recorded while building

- **SHA-256 in software dominated cold queries.** `sha2` 0.10 hashes in software
  on aarch64 unless the `asm` feature is enabled. The first run measured
  authentication at 560 MiB/s, about 80% of cold reference time. Enabling the
  ARMv8 SHA2 instructions raised it to about 3 GB/s and cut cold p50 by 2.8×. The
  choice of hash backend matters more to cold queries than any scan kernel. The
  final hash is still open (DEC-2).
- **Leaf cuts do not help references without a target index.** A unit's every leaf
  must still be fetched, authenticated and validated, because nothing routes a
  target to a leaf. `cut32k` reads 1.1 MiB per query against 0.9 MiB for `unit`,
  and is about 25% slower cold. This is 02's missing out-reference facet
  (MODEL-7), seen from the query side.
- **Leaf-local dictionaries are the most effective "kernel".** One binary search
  per leaf skips 80–97% of in-scope leaves before any column is touched, because
  real targets and prefixes are rare (median 1 and 0 hits).
- **Validation cost is mostly scalar string work.** UTF-8, set order and the
  ENC-11 used-entry bitmap are shared by every variant. Only the index-domain
  check was vectorized.
- **The column offsets are effectively random.** The `target`/`name` column start
  offset mod 16 is near-uniform over all 16 values. Real canonical columns are
  unaligned, as QUERY-3 says. NEON byte loads handle that at no measured penalty
  relative to aligned loads beyond the about 20% above.
- **The fixtures were checked by the validator.** A hand-forged "valid" ExportLeaf
  with its dictionary in UTF-8 order instead of encoded-byte order was rejected.
  The fixture was wrong, not the validator.

## Unmeasured (also listed in every report)

- x86 SSE/AVX/AVX-512, SVE and WASM simd128 kernels: none implemented, and the host
  is aarch64.
- Constrained clients (browser/WASM).
- truffledata on JVM/SVM: the briefing names SVM as the performance target. There
  is no JVM path here.
- Arrow: native aligned blocks stand in.
- Declaration lookups.
- Relationship postings.
- Float/NaN/signed-zero semantics: the leaves have no float columns.
- ENC-18 offsets columns: pilot-v1 uses string sets.
- SIMD UTF-8 and order validation.
- Disk and network I/O.
- Flushed CPU caches.
- Buffer invalidation under lifecycle change (FRESH-3).
- Multi-threading.

Two more limits on the numbers:

- **Timer quantization.** The clock resolution is 41 ns, so sub-µs warm samples are
  quantized.
- **Shared host.** Another worker shares the machine, and the engine is neither
  pinned nor niced.

## Open decisions for the user before freezing

1. Whether cold totals should include zstd. Delivery compression is a
   pack/transport choice, and it is about 45% of every cold query here.
2. Which SHA-256 backend counts as the reference, and whether authentication
   belongs in the query total or in an admission-time cache (PERF-1).
3. Break-even threshold: the pre-run value of 10 warm queries fails everywhere
   except unit/references against scalar. Revise it, or record "no break-even" for
   materialization outside that case.
4. Whether `ExportLeaf` (or a UTF-8-ordered name facet) should enter the pilot
   schema. Prefix speed comes from ordering, not SIMD.
5. Whether the next revision adds a by-target references facet and a prefix
   synthetic suite. It should also decide whether `autovec` (portable, no
   intrinsics) is a sufficient SIMD story for constrained clients, since it reaches
   about half of NEON's warm gain.

## Layout

```
config/evaluation-v1.toml   versioned contract (draft ⇒ UNSCORED reports)
schema/leaves-v1.json       RefLeaf (from 01 pilot-v1) + experiment-local ExportLeaf
rote06/                     trace from 00, canonical encoder + oracle, fixtures, report
engine/                     Rust: strict reader, kernels, cold/warm pipelines, check, bench
tests/                      encoder/oracle unit tests (hand-computed bytes)
build/                      ignored: cargo target, trace (leaves + queries), fixtures, check
results/<utc>-<commit>/     ignored: summary.json, report.md, samples.json.zst
```
