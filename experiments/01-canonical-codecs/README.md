# 01 — Canonical codecs: implementation

Implements [BRIEFING.md](BRIEFING.md): strict Bebop as implemented by truffledata against
canonical Cap'n Proto with explicit Rote mappings, on one pilot schema subset. Everything this
experiment writes stays in this directory. The contract
[`config/evaluation-v1.toml`](config/evaluation-v1.toml) is a **draft**, so every report says
UNSCORED and no decision follows from it.

```sh
mise exec -- make -C experiments run ONLY=01-canonical-codecs   # build, check, run
make build    # toolchains, pinned truffledata export and jars, generated schema, both drivers
make check    # unit tests, then both codecs against independent references (~10 s)
make run      # workloads -> results/<utc>-<commit>/{summary.json,report.md,samples.jsonl}
python -m rote01 run --quick   # development smoke run; marked QUICK in its report
```

Requirements: the experiment-local [`mise.toml`](mise.toml) (Corretto 25.0.4, Rust 1.99.1) and
the repository's uv/Python 3.14; the Cap'n Proto compiler at exactly `Cap'n Proto version
1.4.0` on `PATH` (not available through mise; `make build` checks the version). `build` needs
network access to `maven.elide.dev` and `repo.maven.apache.org` for the pinned jars (digests in
[`corpus/upstreams-v1.toml`](corpus/upstreams-v1.toml)), to crates.io unless the Cargo cache
already holds the locked crates, and to GitHub for truffledata unless `TRUFFLEDATA_REPO` names a
local clone that contains the pinned commit. truffledata is only read (`git archive` of four
paths at the pinned commit into `build/truffledata/src`). `check` and `run` are offline.

## What is compared

| | Strict Bebop | Canonical Cap'n Proto |
| --- | --- | --- |
| Implementation | truffledata `//core` + `//bebop` at `1f3845bd` (main, 0.13.1), compiled with plain `javac` and the pinned Truffle DSL processor; JVM | capnp-rust 0.27.3 (`canonicalize`, `is_canonical`), capnpc 0.27.0; native |
| Profile | `BebopProfile.rules011("rote-bebop-rules-0.11")`, wire `2026.0.0-alpha.6@f73e40a1` | the mapping below, applied by reflection with field handles resolved once |
| Encode | `encode(host)` | host normalization, arena build, `canonicalize()` |
| Validate | `validate(bytes)` (single pass; `check` holds it equal to `decodeReference`) | ENC-13 literally: canonical check + semantic walk + re-encode + byte compare |
| Decode | `decode(bytes)` | canonical check + semantic walk to host values (also reported as the single-pass lower bound) |
| Direct access | `adopt` + `BebopSpan` columns / `BebopRow` fields | generated typed readers |
| Driver | [`bebop-driver/`](bebop-driver/src/dev/elide/truffledata/bebop/Rote01Driver.java) | [`capnp-driver/`](capnp-driver/src/) |

Both drivers read the same typed JSON values (the `bebop-fixtures/1` value syntax). The Bebop
driver maps them to host values with truffledata's own fixture loader (`FixtureFiles.host`).
Neither driver reimplements the other's codec.

The pilot schema [`schema/pilot-v1.json`](schema/pilot-v1.json) is defined once: `Header`
(UUID, UTC instant, timestamp with offset, duration, bytes, a set), `Declaration` (enum,
optional strings, a sequence, a map, a struct), `RefLeaf` (a leaf-local dictionary set and five
row-aligned `uint32` columns, ENC-11/ENC-18), `Unit` (all of these plus an export map and a
set), and `Probe` (every admitted primitive, nested sets, a union, structs holding timestamps
followed by fields, zero-width elements, 128-bit integers). The Cap'n Proto schema is generated
from it at build time ([`rote01/capnp_gen.py`](rote01/capnp_gen.py)).

## Mapping (Rote abstract values to canonical Cap'n Proto)

| Rote | Cap'n Proto | Rule |
| --- | --- | --- |
| message presence | null pointer for pointer types; otherwise a group `union { absent :Void; value :T }` | absent is discriminant 0, so the all-zero struct is the all-absent message; present zero keeps its discriminant (ENC-4) |
| struct fields, union branch values, map keys/values | the same, but required | a null pointer is rejected |
| set | `List(T)`, strictly ascending in the mapping's logical order | integers numerically, strings by UTF-8 bytes, UUIDs by bytes, floats by canonical bits; host duplicates removed |
| map | `List(Entry{key, value})`, keys strictly ascending | distinct host keys that collapse are refused |
| float32/64 | `Float32/64` | the TYPE-3 NaN only; every other NaN rejected; signed zeros and subnormals kept |
| float16, bfloat16 | `UInt16` bits | same NaN rule |
| int128, uint128 | struct `{lo :UInt64, hi :Int64/UInt64}` | |
| uuid | struct `{hi, lo :UInt64}`, big-endian halves | (hi, lo) order is byte order |
| timestamp, utc-instant | struct `{seconds :Int64, nanos :Int32, offsetMs :Int32}` | TYPE-4 ranges; UTC instant requires offset 0; never repaired |
| duration | struct `{seconds :Int64, nanos :Int32}` | TYPE-6 canonical pairs only |
| enum | enum, ordinal = declaration order | ordinals past the last member rejected |
| union | struct with an unnamed union | discriminant past the last branch rejected |
| string | `Text` | UTF-8 checked on read; embedded NULs kept (readers use the list length) |
| leaf dictionary | `List(Text)` set + index columns | indexes point into the set **in that codec's canonical order** |
| unsupported | `bits32` host form for 16-bit floats in the Rust driver; `@flags` enums; descriptor loading | refused, not approximated |

Validation of a Cap'n Proto object is: whole words, `is_canonical()`, then the schema walk
(UTF-8, required pointers, ordinals, NaNs, temporal ranges, set and map order, counts ≤ 2^20,
traversal ≤ 2^24 words, 64 MiB), then re-encode and compare. Limits mirror
`BebopLimits.DEFAULT` and report `limit`, never `malformed`.

## Correctness (`make check`)

Expected results never come from the code under test:

- **truffledata fixtures**: all 185 cases of the pinned `general.json`, `strict.json`,
  `host.json` run through the pinned codec; decoded values are judged by this experiment's
  schema-aware reference ([`rote01/reference.py`](rote01/reference.py), TYPE-8), which must
  also agree with every host-normalization and host-refusal case. `gen.py` reproduces the three
  files byte for byte.
- **Pilot vectors** ([`vectors/pilot-v1.json`](vectors/pilot-v1.json)): 32 accepted values
  (hand-derived bytes for five), 14 host refusals, 38 wire rejections (hand-edited canonical
  bytes or a forging encoder that skips normalization).
- **Independent encoders**: every accepted pilot value's Bebop bytes equal an encoder assembled
  from truffledata's `gen.py` wire primitives ([`rote01/bebop_ref.py`](rote01/bebop_ref.py));
  every Cap'n Proto encoding equals the C++ reference canonicalizer's output (`capnp convert
  text:canonical`) for a text literal written by [`rote01/capnp_text.py`](rote01/capnp_text.py).
- **Differential**: 200 seeded random values (40 per root): both codecs round-trip to the
  input's abstract value and to each other's.
- **Mutations**: ~8,000 byte mutations of those encodings. Bebop's `decode`, `validate` and
  `decodeReference` must agree; Cap'n Proto's ENC-13 validator is the acceptance oracle and
  every accepted mutant must decode inside the abstract domain.
- **16-bit floats**: all 65,536 patterns of float16 and bfloat16 through both strict decoders
  (TYPE-9): exactly the non-NaN patterns and the canonical NaN are accepted, each re-encoding to
  itself.
- **Facts**: three experiment-00 units round-trip in both codecs and match both independent
  encoders (skipped with a notice when experiment 00 has not run).

Current state: every section passes. Output: `build/check/summary.json`.

## Findings recorded while building

These are results, not harness bugs:

- **Canonical Cap'n Proto is not a unique encoding of the abstract value.** Its
  canonicalization is schema-less: `is_canonical()` accepts nonzero bits in struct padding and
  in the storage of inactive union members (for example the four padding bytes after
  `RoteDuration.nanos`). In the mutation corpus 70 of ~4,000 mutants passed canonical form plus
  the semantic walk and were rejected only by re-encoding. A Rote-grade Cap'n Proto validator
  therefore needs schema-aware work that canonical form does not provide; until one is written
  and shown equal on this corpus, Cap'n Proto validation is timed as decode + re-encode.
- **Leaf-local dictionaries (ENC-11) are invisible to both codecs.** A dictionary is a set, and
  index columns name positions in the set's canonical order, which differs by codec (Bebop sorts
  by encoded bytes, length prefix first). A generic encoder that sorts the set silently corrupts
  the indexes; producers must emit dictionaries already in canonical order. Neither codec checks
  unused entries or out-of-range indexes: 87 Bebop and 63 Cap'n Proto mutants were accepted
  canonical encodings that break ENC-11. A leaf-level validator is needed above either codec.
- **Map and set order differ by format.** Bebop orders `int32` keys by little-endian bytes
  (256, 1, −1); the Cap'n Proto mapping can choose logical order, which also serves ASSURE-5
  prefix queries. Abstract values agree either way.
- **Presence costs Cap'n Proto bytes.** A present `bool` in `Probe` (tag 13) encodes in 7
  bytes in Bebop and 80 in Cap'n Proto, because the presence discriminant sits in a data word
  late in the struct. Pointer fields get presence for free (null).
- **Unbounded decode was possible until limits were set.** With no traversal limit, one mutated
  list count made the Rust driver allocate until the OS killed it. Cap'n Proto's own traversal
  limit plus a per-collection count now report `limit`.
- **truffledata's fixture loader collapses repeated typed map keys** (`FixtureFiles.host` builds
  a `LinkedHashMap`, keeping the last entry). The codec never sees the collision. The driver
  refuses repeated keys before host mapping, as ASSURE-1 requires.
- **`capnp convert` text input** is split by bracket matching that ignores string literals; a
  `)` inside a string fails the conversion. Brackets in strings are written as escapes. Its
  text parser also rejects an empty hex literal `0x""`.
- **The Bebop profile identity** at this commit ends its admitted-type list with a stray comma:
  `admit=…,duration,string,;`. Harmless while experimental; worth fixing before identities are
  frozen.
- The truffledata codec builds with plain `javac` plus the pinned Truffle DSL processor; Bazel
  is not needed for JVM use.

## First numbers (UNSCORED)

One development run, 2026-11-15 (`results/20261115T184134Z-…`), Apple M5 Max, load average
about 4 from other work on the machine; 30 warm-up + 30 timed repetitions per case (5 + 10 for
cases over 1 MiB of JSON). Sums of per-case medians, Bebop on the JVM vs Cap'n Proto native:

| Workload | Raw size B/C | zstd-3 B/C | Encode ms B / C | Validate ms B / C (C single-pass) | Validate + access ms B / C |
| --- | --- | --- | --- | --- | --- |
| 200 experiment-00 facts units (65 MB Bebop) | 0.944 | 0.877 | 77.5 / 127 | 13.9 / 192 (63.6) | 15.5 / 192 |
| 2 reference leaves (1k, 100k rows) | 0.987 | 0.988 | 2.13 / 6.97 | 0.99 / 11.2 (4.1) | 1.04 / 11.2 |
| 100k-element float64 column | 1.000 | 1.000 | 0.44 / 1.10 | 0.19 / 2.01 (0.87) | 0.24 / 2.03 |
| 20 tiny headers | 0.774 | 0.831 | 0.057 / 0.025 | 0.021 / 0.043 (0.018) | 0.022 / 0.043 |

Correctness held in every group: no round-trip failures, no cross-codec disagreements, no
query-answer mismatches. Strict Bebop was smaller everywhere (most on small and sparse
objects). Its validator was faster than even Cap'n Proto's single-pass lower bound except on
tiny objects, where JVM call overhead dominates. Direct access after validation favoured Cap'n
Proto's generated readers: the declaration lookup through `BebopRow` took 1.48 ms against 0.33
ms. Cap'n Proto encode and decode go through reflection, as Bebop's do through its node
interpreter; generated typed builders might be faster. The runtime confound (JVM vs native)
applies to every time ratio. Raw samples are in `samples.jsonl`.

## Gaps and unmeasured comparisons

- **SVM / Native Image**: unmeasured. truffledata's native-image targets need its Bazel and
  `rules_graalvm` setup; this experiment measures the JVM only. JVM correctness is covered.
- **Same-runtime comparison**: Bebop runs on the JVM and Cap'n Proto natively. The truffledata
  Rust validator (`//bebop/native`) is not built here, and no Java canonical Cap'n Proto
  implementation is used, so the timing ratios mix codec and runtime.
- **Cap'n Proto single-pass strict validator**: not written (see the first finding).
- **Peak memory per operation**: only allocated bytes per operation and per-process max RSS.
- **Complete query cost** covers two direct-access queries (a column sum over a reference leaf,
  a declaration lookup by path) and a float-column sum; no search projections or batch kernels.
- **Upstream C runtime** cross-checks are truffledata's, not repeated here.
- **Implementation effort**: not measured (see open decisions).

## Open decisions for the contract (before freezing `evaluation-v1`)

1. Comparator runtime: accept JVM Bebop vs native Cap'n Proto as the scored pair, or require a
   same-runtime pair (truffledata's native validator, SVM, or a Java canonical Cap'n Proto)?
2. Cap'n Proto validator: score ENC-13 re-encoding, or fund a schema-aware single-pass validator
   first (the first finding says canonical form alone is insufficient)?
3. Thresholds in `[budgets]`: the proposed ratios (size ≤ 1.00 raw / 1.10 zstd-3, time ≤ 2.0)
   and absolute pilot budgets are placeholders chosen before measurement.
4. Whether ENC-11 dictionary validation belongs to the codec comparison or to a separate leaf
   validator measured elsewhere.
5. How to record implementation and maintenance effort (lines, review findings, proof effort).

## Layout

```
config/evaluation-v1.toml   versioned contract (draft => UNSCORED reports)
corpus/upstreams-v1.toml    pinned truffledata commit, jars + SHA-256, capnp version, facts sample
schema/pilot-v1.json        the pilot schema subset, defined once
vectors/pilot-v1.json       hand-written positive and negative vectors
rote01/                     harness, abstract reference, independent encoders (stdlib Python)
bebop-driver/               Java driver over the truffledata codec
capnp-driver/               Rust driver: canonical Cap'n Proto + the Rote mapping (Cargo.lock)
tests/                      unit tests against hand-computed expectations
build/                      ignored: truffledata export, jars, classes, cargo target, cases
results/<utc>-<commit>/     ignored: summary.json, report.md, samples.jsonl per run
```
