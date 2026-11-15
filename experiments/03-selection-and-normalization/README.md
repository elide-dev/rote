# 03 — Selection and normalization: implementation

Implements [BRIEFING.md](BRIEFING.md). It compares queries on a lazy view bound
to a `SelectionRoot` with eager normalization to a `NormalizedIndexRoot` plus
queries. The comparison runs on experiment 00's real Rust facts, with an
independent oracle and hand-checked fixtures. The contract
[`config/evaluation-v1.toml`](config/evaluation-v1.toml) is a **draft**, so every
report says **UNSCORED**. Runs become scored only after the user freezes it.

```sh
mise exec -- make -C experiments run ONLY=03-selection-and-normalization  # build, check, run
make build    # encode 00's facts as source layers (offline, ~11 s, ~470 MB in build/)
make check    # 22 unit tests on hand-checked and seeded synthetic fixtures (~3 s)
make run      # 21 consumer configurations, all comparisons (~3 min, one core, nice)
```

Requirements: uv and Python 3.14 (stdlib only, `uv.lock` pinned). Nothing needs
network access. `build` and `run` read `../00-useful-coverage/build/facts/`
read-only. If it is missing, both fail and say to run 00 first. They never fall
back to synthetic data. The cut rules and placeholder encoding are imported
read-only from `../02-storage-layout/rote02/{cut,objects}.py`, and every run
records those files' digests. Outputs: `build/sources/` and
`results/<utc>-<commit>/{summary.json,report.md,configs.json.zst,samples.json.zst}`.
The `.zst` files hold the raw per-configuration rows and per-query samples.
`check` needs neither 00 nor `build/`. Under the suite runner, `check` runs after
`build`, so the suite still needs 00 (this matches 02).

## What is compared

| | Lazy (`LazyView`) | Normalized (`Normalizer` + `NormalizedView`) |
| --- | --- | --- |
| Bound to | `SelectionRoot` (SEL-1): descriptor over base view, closure, context, profiles, policy, `TrustPolicyId`, admitted layers and source roots, exclusions with reasons | `NormalizedIndexRoot`: scope, context, projection, profiles, facet roots, coverage table. No layer ids, producers, trust policy or history (SEL-4) |
| `decl(instance, key)` | descend the instance's source layer(s) | route to the instance's region, then descend |
| `prefix(p)` over the closure | one range descent per selected source | one range descent in a merged `name` facet |
| `refs(target)` over the closure | one range descent per selected source | one range descent in a merged `ref` facet |
| Derivation record | the selection descriptor | a receipt naming the `SelectionRoot` (SEL-5) and exclusions, kept outside the normalized bytes |

The two sides use identical admitted layers, closure, policy, coverage and
queries. Sources already carry per-unit `name` (last path segment) and `ref`
(by target) indexes. Lazy execution is therefore not handicapped by a missing
index, and normalization only merges.

**Layout:** one profile for sources and normalized output: 02's `indep-bytes-v0`
leaf and routing rules (`indep-bytes-v0-03@…`). Encoding is `placeholder-json-v0`
and hash is `sha256-placeholder`, both recorded in every identity. Byte figures
are placeholder bytes.

**Normalizer** ([`rote03/normalize.py`](rote03/normalize.py)). Rules are pinned
in its identity `norm-v0@…`:
- equal facts collapse;
- conflicting singleton claims stay explicit as a `$conflict` row (SEL-9);
- coverage is the union of claims, and an instance with no admitted layer is
  `missing`;
- layer-local references are resolved to instance keys.

For nested facets (`decl`, `export`), a region is reused without decoding when it
has one source root, no local references, and the same profile (MERKLE-9). Any
other region is re-normalized, and a test checks that re-normalizing gives the
identical root. Flat facets (`name`, `ref`) are re-keyed as
`head␟instance␟rest` and merged. `update()` is incremental. Only instances whose
set of distinct source roots changed are recomputed, and flat facets are re-cut
with 02's `recut`.

**Oracle** ([`rote03/oracle.py`](rote03/oracle.py)): brute force over the raw
00-shaped facts of the admitted layers. It shares no code with trees, selection
or views, and restates the coverage, conflict and local-reference rules.

**Answers** report SEL-11's dimensions separately: presence, completeness,
`proven_empty` (empty and complete), interpretability, coverage and
authorization. An unsupported or untrusted instance yields `missing` /
uninterpretable, never an empty complete answer (MERKLE-10). Lazy answers name
the `SelectionRoot`, normalized answers the `NormalizedIndexRoot` (SEL-8,
MERKLE-12).

## Correctness (`check`, and again in `run` on real data)

The hand fixture ([`rote03/fixtures.py`](rote03/fixtures.py)) has literal
expected answers in [`tests/test_normalize.py`](tests/test_normalize.py). It
covers:
- duplicate layers with one source root, and an overlapping projection;
- a conflicting singleton claim;
- two dependency instances with equal local keys (MERKLE-8);
- a cyclic group whose local references two producers number differently;
- references not analyzed, a withdrawn layer, an unsupported schema, and an
  untrusted producer;
- an exact duplicate occurrence;
- proven-empty versus unknown answers.

The tests check that:
- every layer the normalizer or lazy queries read is admitted (SEL-2);
- the descriptor does not depend on catalog order or duplicate entries;
- renamed producers or a different trust policy give the same normalized root;
- selections of different layers carrying equal facts converge;
- 25 permuted incremental histories, with added-then-withdrawn layers, reach the
  clean root;
- withdrawing a duplicate layer re-encodes nothing;
- withdrawing a sole layer reports `missing` and equals a clean run;
- the tree's range lookups and `recut` equal brute force and clean encodes.

Seeded synthetic extremes (40 instances, >5 k reference rows, multi-level
routing, overlap and conflicts) repeat the history and three-way answer checks.
Mutating the conflict rule, or committing the `SelectionRoot` into the
normalized root, makes `check` fail.

## First unscored results (2026-11-15, 21 configurations)

The figures below are from run `20261115T185856Z` (dirty tree). The earlier run
`T185510Z` gave the same picture.

Correctness:
- There were no answer mismatches across 4,200 queries, each answered by the
  lazy view, the normalized view and the oracle.
- There were no convergence failures. The `all`, `first` and `last` selections
  had 3 distinct `SelectionRoot`s per configuration and one normalized root.
- All 77 withdrawals produced the same root incrementally and from clean.
- History replay on 4 configurations (about 140 steps each) reached the clean
  root.

| Workload | Predeclared benefit | Break-even, session CPU (median) | Cold CPU | Cold bytes |
| --- | --- | --- | --- | --- |
| `instance-decl` | no | ~190 k queries (2/21 never) | never | never |
| `closure-prefix` | yes | ~6.9 k | ~910 | ~160 |
| `closure-refs` | yes | ~2.2 k | ~300 | ~28 |

- **Normalization costs about 0.8 s** per configuration (p95 1.1 s), in Python on
  one thread. It reads 26 MiB of sources and 200 k rows at p50. Lazy closure-wide
  queries touch about 170 objects cold (0.9 ms prefix, 2.3 ms refs), against 4–5
  objects normalized (about 0.1 ms).
- **Within a session the lazy cache catches up.** With one client cache, a lazy
  prefix query costs 0.15 ms against 0.03 ms normalized. Break-even therefore
  takes thousands of queries, against the proposed 200-query session. Under that
  draft contract the result would be **retain baseline**.
- **Without a cache, normalization pays back on bytes within the session.** If
  each query is a fresh client (cold), reading the closure once pays back in
  about 28 reference queries and about 160 prefix queries. The predeclared metric
  is session CPU. Which model governs is an open decision (below).
- **Hover never benefits**, as predicted. A normalized hover needs 5 objects
  against 3 for lazy, because of the root, coverage and region levels.
- **Real data has nothing to deduplicate or resolve.** All 369 multi-producer
  instances carry byte-identical facts, so they have one source root. All 2,818
  nested regions were reused under MERKLE-9 and none was re-normalized. There
  were 0 conflicts and 0 duplicate rows. The whole normalization cost is the
  merge of the closure-wide `name` and `ref` facets.
- **Withdrawals.** Withdrawing a duplicate layer costs the normalizer nothing
  (0 leaves). The `SelectionRoot` still changes, so byte equality is kept
  separate from authority (MERKLE-13). Withdrawing a sole layer takes 0.18 s
  incremental (p95 0.31 s) against 0.77 s clean, re-encoding up to 275 leaves.
  Lazy re-selection takes 0.3 ms.
- **Storage.** New normalized bytes about equal the admitted source bytes (ratio
  1.00 at p50). That just misses the proposed `≤ 1.0` budget. The instance id
  repeated in every flat key accounts for 31% of those bytes. Only 31% of
  normalized bytes recur across configurations, against 43% of source roots,
  because normalized indexes are per-closure.
- **Derivation records.** The selection descriptor is about 59 KB per
  configuration, because it lists every layer and exclusion. The normalization
  receipt is 326 B.

## Findings recorded while building

- **The normalized root has to commit to the closure.** If it did not, a
  withdrawn instance would vanish instead of becoming `missing`. The coverage
  table therefore lists every in-scope instance, and the root commits to that
  table and to the context. Spec text (SEL-4) asks for coverage; it does not say
  that absent instances must be listed.
- **Normalized output must share the source store.** A region reused under
  MERKLE-9 is referenced, not copied. A client of the normalized root therefore
  needs the source objects too: the normalized index is not self-contained.
  "Bytes written" counts only objects new to the shared store.
- **A distinct dependency instance costs a 64-character key per flat row.**
  MERKLE-8 requires instances to stay distinct. A short per-index instance
  dictionary would cut about 31% of normalized bytes. That is unmeasured: it adds
  the dictionary-rebuild risk that 02 measured.
- **Coverage merge needs a pinned rule.** "Complete" from one producer plus
  "partial" from another is resolved here as complete (`union-max-v0`). A
  partial layer with a fact that the complete layer lacks is not detected as a
  conflict. The spec does not settle this.
- 00 keys units by exact context, so 4 distinct instances share byte-identical
  fact files. Their source roots still differ, because the layer root binds the
  instance.

## Unmeasured (also listed in every report)

- Codec bytes (01) and the final hash (DEC-2).
- Network time: object and byte counts only.
- Per-operation memory: whole-process max RSS was 2.1 GB, including the
  mmap'd pack.
- Dictionary rebuilding: the layout has none.
- Conflicts, exclusions, unsupported schemas, local references and partial
  coverage on real data: they occur only in fixtures.
- Sources under another layout profile.
- Signed binding records and foreign-root comparison (SEL-5/SEL-6).
- The optional PROOF-5 proof.
- A second language.

## Open decisions for the user before freezing

1. **Which cost model governs break-even.** The options are session CPU (as
   drafted; a warm client cache), cold bytes (a stateless or remote client), or
   producer-side normalization shared across consumers. The last one moves the
   normalization cost off the consumer, but only 31% of normalized bytes recur
   across configurations.
2. **The thresholds.** `session_queries = 200` and `max_extra_storage_ratio = 1.0`
   are both close to binding. Should storage count the instance-id overhead?
3. **Whether to add a cheaper candidate.** One option is a merged closure-wide
   *name index only* (the `narrow` outcome). Another is lazy fan-out with a
   persistent per-unit cache. Either would get its own revision.
4. **The coverage-merge rule** and the closure-listing coverage table described
   above, which may need spec text.

## Layout

```
config/evaluation-v1.toml   draft contract: workloads, session, budgets
rote03/                     harness (stdlib-only Python; imports 02's cut/objects)
tests/                      `make check`
build/sources/              ignored: objects.pack, objects.idx.json, manifest.json
results/<utc>-<commit>/     ignored: summary.json, report.md, raw rows and samples
```
