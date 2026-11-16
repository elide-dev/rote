# 12 — Shard layout and cold path: implementation

Implements [BRIEFING.md](BRIEFING.md), experiment 12 of
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md). It re-cuts experiment
00's producer-backfill stores (Rust, JVM, npm/TS) into item-addressed,
independently compressed and independently verified pages, and answers 00's
own sampled queries cold and warm over that layout and over 00's whole-release
objects. The contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml)
is a **draft**, so every report says **UNSCORED**.

```sh
mise exec -- make -C experiments run ONLY=12-shard-layout   # build, check, run
make build   # Rust engine (two SHA-256 builds), 00 query capture, stores (~8 min)
make check   # unit tests + every query over both layouts vs 00, tampering, determinism (~2 min)
make run     # timed cold/warm runs, all ecosystems and hash backends (see Results)
```

Requirements: Rust 1.99.1 (pinned in [`mise.toml`](mise.toml), the same pin as
06; crates locked in `engine/Cargo.lock`, which is 06's lock plus `blake3`
1.8.7), a C compiler for `zstd-sys`/`sha2-asm`/`blake3`, uv and Python 3.14
(stdlib only). `build` compiles `--offline` from the local Cargo cache. Nothing
here uses the network. Inputs are read-only:

- `../00-useful-coverage/build/` (Rust, including `build/producer/`),
  `../00-useful-coverage/jvm/build/` and `../00-useful-coverage/ts/build/`,
  and the three harnesses `rote00`, `rotejvm`, `rotets`. If any is missing,
  `build` fails and names the `make` command to run in 00.
- Python imports of 00 run with bytecode writing disabled, so nothing is
  written into 00.

Outputs: `build/` (engine, workloads, stores, check results) and
`results/<utc>-<commit>/{summary.json,report.md,samples.jsonl.zst}`. The
samples file holds every timed sample.

## Store contents and queries

**Store.** Every object of 00's producer-backfill stores, deduplicated by
content: Rust `*.release.json.zst` per release × profile (1,595 objects, 759
distinct), JVM `*.iface.json.zst` and `*.refs.json.zst` per variant (719,
212 distinct), TS per release × profile (1,556, 509 distinct). These are the
facts a registry-side job produced without seeing any consumer. Experiment 11
does not exist yet, so its re-cut facts are not available; 00's per-release
facts stand in.

**Queries** ([`rote12/capture.py`](rote12/capture.py)). Each harness's own
producer-backfill analysis runs unchanged until it measures latency. That
function is replaced by one that captures its inputs (queries, scopes,
applicability, bindings) and stops. The queries are therefore exactly 00's:
seed 20261113, 400 declaration, 200 prefix and 200 references per
configuration, 00's scopes (declaration: one unit; prefix: the direct
dependencies; references: every dependency whose closure contains the
defining unit).

Each scope unit is bound to one store object:

- `applicable`: 00's applicability rule served the unit from producer facts.
  The binding is 00's.
- `release-bound`: 00 refused the unit and answered it from local facts. Here
  it is bound to its own release's producer facts. Rust: the profile with the
  consumer's target, default features first. TS: the consumer's chosen
  profile. JVM: the variant at the consumer's release, else the first one with
  that part. The answer may then differ from the consumer's local truth. That
  is applicability (11's problem), not layout.

A query is `applicable` when every scope unit is. Queries with a unit that has
no producer facts at all are excluded and counted (Rust: 1,000 prefix, 24
declaration, 51 references; 30 references queries had an empty scope).

**Expected answers** are computed at capture time by 00's `answer()` over 00's
whole objects with these bindings. For JVM they go through 00's own `Served`
loader, which translates producer `rel:<sha256>` targets to consumer keys. The
layouts get the query in the store's identity space (`qi`; Rust
`projection.rewrite`, TS `HEX` → identity, JVM consumer key → `rel:` when
00's translation is one-to-one) and never see an expected answer.

## Layout `rote12-paged-v1` ([`rote12/layout.py`](rote12/layout.py))

One *shard* is one store object. Its facts become four sections of sorted
entries:

| Section | Key | Value | Serves |
| --- | --- | --- | --- |
| `decl` | declaration key `path\|kind` | canonical JSON fact | declaration lookup |
| `name` | last path segment NUL path NUL kind | empty | exported-name prefix |
| `ref` | target head (dependency) NUL sha256(target)[:8] target | JSON `[[file,line,col,len],…]` | references by target |
| `misc` | `unresolved_exports` | canonical JSON | (stored, not queried) |

References are thus postings partitioned by dependency, then by a hash prefix
of the symbolic target (plan 2.3). A references query routes to the one leaf
whose key range holds its target.

- **Pages.** Each page is a length-prefixed entry list, cut greedily to at most
  64 KiB encoded. An entry larger than that gets its own page and is counted.
  A directory page lists (first key of a leaf, leaf id) and is cut the same
  way. The manifest is one more entry list: `meta` (format, `has_refs`, page
  count, Merkle root, counts) and `s:<section>NUL<first key>` → directory page.
- **Lookups.** A declaration lookup reads manifest → one directory page → one
  leaf. A prefix lookup reads the leaves whose key range can hold the prefix
  (usually one). A references lookup reads one leaf per scope unit that has
  that dependency's postings.
- **Compression.** Every page and the manifest are compressed on their own:
  zstd 19, the level 00 used for whole objects. The `plain` variant has no
  dictionary. The `dict` variant uses a 64 KiB per-ecosystem dictionary
  trained on the raw pages of a held-out set of packages: all versions of a
  package whose `sha256("<eco>:<package>")[0] % 8 == 0`, subsampled to 8 MiB
  in digest order. The dictionary's identity (sha256) is recorded, and the
  report compares held-out and training packages separately.
- **Verification.** The Merkle tree is over the compressed pages in id order:
  leaf `H(0x00‖page)`, inner node `H(0x01‖left‖right)`, and an odd last node is
  promoted. The manifest's `meta` holds the tree root, and the release root is
  `H(compressed manifest)`. A client that trusts the release root verifies the
  manifest with one hash and each page with its own hash plus ⌈log₂ n⌉ sibling
  hashes. The server builds proofs from the page hashes. The client counts
  them as transferred bytes.

**Baseline `whole`**: 00's compressed objects, byte for byte, in one file. A
query reads every scope object, checks its SHA-256, decompresses it, parses
the JSON and answers. This is 00's cold path (JVM: only the part file the
operation needs, which favors the baseline).

## Engine and timing boundaries ([`engine/`](engine/))

The timed path is Rust, built twice: SHA-256 with the ARMv8 instructions
(`sha2` `asm`, as 06 found necessary) and SHA-256 in software (`sha2`
`force-soft`). BLAKE3 (`blake3` 1.8.7) is a runtime backend of the first
build. Single-threaded, niced.

Inside the timing boundary, per query, starting once the client knows the
query, its scope's object ids and the trusted release roots:

| Phase | Includes |
| --- | --- |
| `read` | `pread` of each needed manifest/page/object from the store file, opened with `F_NOCACHE` |
| `hash` | page hash plus Merkle path (paged), or the whole-object hash |
| `decompress` | zstd (with the prepared dictionary for `dict`) |
| `parse` | whole layout only: the JSON parse of each object |
| `lookup` | entry decoding (bounds and order checked), binary search, answer assembly and sort |

Outside it: server-side tree building and proofs, the one-off dictionary
preparation (reported), and the manifests in `cold-manifest` mode.

Modes:
- `cold`: empty client cache.
- `cold-manifest`: the scope's manifests are already verified and decoded.
  This is the plan's "cached manifest".
- `warm`: every needed page is decoded in the client cache. 1 warm-up, then 5
  timed repetitions.

The whole layout has `cold` and `warm` only. Per ecosystem, the first 25
queries per operation per configuration are timed (06 timed 25, 00 timed 50).
Layout order rotates per query.

**Network is modeled, not measured.** Per query the engine counts bytes
(compressed pages + proofs + manifests) and round trips: scope units are
fetched in parallel per level, so a lookup costs manifest (1) + directory (1)
+ leaf (1), and the whole layout costs 1. The report adds `RTT × round trips +
bytes / bandwidth` for two profiles: LAN 1 ms / 1 Gbit/s and broadband
20 ms / 100 Mbit/s.

## Correctness (`make check`)

- **Unit tests** with hand-computed expectations, in Python
  ([`tests/test_layout.py`](tests/test_layout.py)) and Rust (`cargo test`):
  - entry bytes, cuts and oversize entries;
  - the reference key, against the FIPS 180-2 `abc` vector;
  - section encoding;
  - a 3-page Merkle tree: root, proofs, wrong position, dropped or extra
    sibling;
  - manifest and page ids of a tiny shard;
  - directory routing for point and prefix keys;
  - entry-list rejection.

  The Python test caught a verifier that raised instead of rejecting a short
  proof. It was fixed.
- **Every captured query** (Rust 13,295; JVM 19,200; TS 24,000) is answered
  over `paged-plain`, `paged-dict` and `whole`. Each answer must equal 00's
  expected answer. Every timed cold answer is checked again by digest.
- **Tampering**, over 43 sampled shards per ecosystem. Each of these must be
  rejected:
  - a page that is flipped, truncated or extended;
  - a proof sibling that is flipped, dropped or extra;
  - a valid page with its valid proof, served at the wrong position or from
    another release;
  - a flipped manifest;
  - another release's root.

  Every untampered page must verify. The Rust server-side tree must also
  reproduce the Python builder's release root for every shard it serves. This
  cross-checks two independent Merkle implementations.
- **Determinism.** Every 30th object, 25 per ecosystem, is rebuilt from
  scratch. Its roots must equal the store's, and the dictionary, retrained
  from the same sample, must have the same identity.

## First run (2026-11-16, unscored, dirty tree on `ef433bc`; results/20261116T024651Z-ef433bca)

The full `make build check run` took about 22 minutes on an 18-core M5 Max.
The host was shared, with a load average of 6–9.

**Correctness.**
- 56,495 captured queries were answered by both paged variants and by whole
  objects, with 0 answer mismatches against 00's expected answers.
- Every timed cold answer also matched.
- 1,290 of 1,290 tampering attempts were rejected, across 3 ecosystems × 43
  shards × 10 attack kinds.
- Every untampered page verified.
- Determinism: 0 differing roots, and every dictionary retrained identical.

**Gates** (paged-dict, SHA-256 hw, cold p95 ms; every one passes):

| Ecosystem | declaration: no manifest / cached manifest | prefix | references |
| --- | --- | --- | --- |
| Rust | 0.52 / 0.20 | 7.31 / 4.10 | 3.31 / 1.89 |
| JVM | 0.82 / 0.21 | 2.90 / 1.43 | 1.39 / 0.83 |
| TS | 0.45 / 0.22 | 3.24 / 1.63 | 7.08 / 4.55 |

**Whole-release baseline**, cold p95 in ms (same engine, same queries).
Declaration / prefix / references:

| Ecosystem | declaration | prefix | references |
| --- | ---: | ---: | ---: |
| Rust | 17.5 | 37.4 | 21.3 |
| JVM | 12.6 | 32.2 | 49.4 |
| TS | 15.4 | 23.7 | 50.8 |

The JSON parse is 74–88% of each figure. Paged is 5–35× faster at p95. The
whole layout has no cached-manifest mode, so it cannot approach the ≤ 20 ms
gate for prefix and references.

**Bytes per cold query** (p50, paged-dict against whole). Pages are
manifests plus pages.

| Ecosystem | Operation | Paged | Whole | Pages |
| --- | --- | ---: | ---: | --- |
| Rust | declaration | 4.8 KiB | 174 KiB | 1 + 2 |
| Rust | prefix | 25 KiB | 835 KiB | 19 manifests + 28 pages |
| Rust | references | 36 KiB | 212 KiB | |
| JVM | declaration | 5.6 KiB | 153 KiB | |
| JVM | prefix | 15 KiB | 206 KiB | |
| JVM | references | 8 KiB | 82 KiB | |
| TS | declaration | 8.8 KiB | 501 KiB | |
| TS | prefix | 14 KiB | 629 KiB | |
| TS | references | 42 KiB | 983 KiB | |

A declaration lookup always touched exactly manifest + directory + leaf (the
budget is ≤ 3).

**Where paged cold time goes.**
- Reads are 83–96%. This is `pread` with `F_NOCACHE`, about 0.1–0.15 ms per
  page, so it is effectively storage latency per page.
- Decompression is 2–13%.
- Hashing is about 1%.
- Lookup is 1–4%.

So page *count* (fan-out), not bytes, sets the cold cost. Rust prefix fans out
to 19 direct dependencies on average (up to 64 pages), and TS references to
24 scope units (up to 108 pages).

**Hash backends** (cold p95; phase share of hashing in parentheses):
- SHA-256 hw: 3.1 GiB/s; 1% of paged cold time.
- SHA-256 soft: 0.56 GiB/s, 5.6× slower; 2–6% of paged cold time. Paged p95
  rises by up to about 2× on the smallest queries (TS declaration
  0.45 → 0.87 ms) and by 5–25% elsewhere.
- BLAKE3: 2.3 GiB/s. Paged p95 was 0.30–7.0 ms. That is lower than SHA-256 hw,
  but the BLAKE3 pass ran last, with pages possibly resident: its read phase
  shrank. Do not read it as a hash win. Hashing is about 1–3% of the total
  either way.
- At page granularity, 06's "SHA-256 = 40% of cold" no longer holds. Under
  the whole layout, software SHA-256 is 4–7% of cold time.

**Overheads.**
- Store size, against 00's whole objects at the same zstd level 19, with
  directory, manifests, Merkle nodes (32 B each) and the 64 KiB dictionary:
  Rust 1.46×, JVM 1.66×, TS 1.41×. **The 1.25 budget fails.** Small
  independently compressed pages lose cross-page redundancy.
- Directory, manifests and Merkle nodes are under 1.3 MiB per ecosystem. The
  loss is in leaf compression.
- The dictionary saves only 6–7% of leaf bytes on held-out packages (9–12% on
  training packages).
- 111 / 105 / 17 entries exceed 64 KiB and sit in oversize pages.
- Build: 53–140 s wall on 4 workers, about 80–230 CPU s for both variants.
  Most of it is zstd 19.

**Network model** (not measured). On broadband (20 ms RTT, 100 Mbit/s), paged
p95 is 61–77 ms without a manifest and 41–53 ms with one, because 3 (or 2)
sequential round trips dominate. Whole p95 is 64–239 ms. On LAN (1 ms RTT,
1 Gbit/s), paged is 3.5–11 ms and whole 17–69 ms. Meeting 50 / 20 ms over a WAN
needs fewer sequential levels: the directory inlined into a cached closure
manifest (13), or prefetching.

**Reading these against 00's 376 ms.** The whole baseline here is much faster
than 00's Python cold path, for three reasons:
- It is Rust.
- It reads only the part an operation needs.
- 00's JVM loader decompressed and translated both interface and references
  objects for every query.

The largest single JVM object is about 1 MiB compressed (Guava, jackson-databind
references). 00's "6.5 MiB" was a release's objects summed over its variants.
The timed subset touches all five largest objects in each ecosystem. So most of
00's 376 ms was its Python decode path, not the whole-release layout alone. The
layout still removes 90–98% of bytes per query and the parse entirely.

**Decision proposal:** proceed with the page layout for 13–15, narrowed in two
ways:
- Merge the directory and the name index into the closure manifest, to cut
  round trips and prefix fan-out.
- Revisit page size and compression to recover store size, which fails its
  budget. Larger leaves or a better-trained dictionary are candidates.

## Findings recorded while building

- **serde_json's default nesting limit (128) rejects real rustdoc facts.**
  `typenum`'s type aliases nest deeper. With the limit, 434 whole-layout
  answers and 7 paged answers failed `check`, all in `hyperfine`'s closure.
  The engine now parses without the limit, on a thread with a 1 GiB stack. A
  client with a fixed nesting limit refuses some Rust declarations.
- **Page-sized dictionary samples are few.** At 64 KiB per sample, 8 MiB is
  only 147–381 samples. The dictionary gains 6–7% on held-out packages.
- **00's 6.5 MiB was not one object.** Guava's and jackson-databind's
  largest single objects are about 1 MiB compressed. The sum is over a
  release's variants (the iface and refs objects of each).

## Unmeasured

- Real network transfer (modeled only) and truly cold storage reads.
  `F_NOCACHE` cannot evict pages the OS already holds, so `read` is its own
  phase.
- Experiment 11's facts (symbolic edges, conditions, witnesses); 00's
  per-release facts stand in.
- The plan's merged closure prefix index (13): prefix queries fan out to one
  name index per direct dependency.
- Closure-wide reference filters and inbound postings (14).
- BLAKE3 for whole objects; x86, SVE and constrained clients.
- Signed roots and their distribution: release roots are trusted input here.
