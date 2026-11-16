# 00 — Useful coverage: implementation

Implements [BRIEFING.md](BRIEFING.md) for three ecosystems. This README covers
**Rust/Cargo** on crates.io, the original one (v1 frozen and scored, v2 draft).
**Java/Kotlin** on Maven Central is in [`jvm/`](jvm/README.md), and
**TypeScript/JavaScript** on npm is in [`ts/`](ts/README.md). Both have draft
contracts that start from the Rust v1 thresholds. `make` targets here run all
three. Set `ECOSYSTEMS=` to run Rust alone. Everything this experiment reads or writes stays in this directory.
That includes Cargo's own state: `CARGO_HOME` is `build/cargo-home`.

```sh
mise exec -- make -C experiments run ONLY=00-useful-coverage   # build, check, run
make build    # verify pinned toolchain, fetch + verify corpus, prefetch closures,
              # plan the producer backfill (index files, publish-time lockfiles, crates)
make check    # unit tests against hand-computed expectations
make run      # cold extraction of every configuration, facts, producer backfill, analysis
```

Requirements: the pinned toolchain `nightly-2026-10-09` with the `rust-analyzer`
component (`rustup toolchain install nightly-2026-10-09 --component
rust-analyzer`), uv, Python 3.14. `build` needs network access to
`index.crates.io` and `static.crates.io` only. `run` is offline (`--offline`).
A full cold `run` takes about 30 minutes on an 18-core M5 Max (shared with
other work): extraction, fact derivation (projected and release-identity facts
included), the producer backfill of 1,756 release × profile builds (6 workers ×
`cargo -j 3`; `ROTE_PRODUCE_WORKERS`, `ROTE_PRODUCE_JOBS`), and the v1, v2 and
backfill analyses. `build` adds about 3 minutes of producer planning. `build/`
needs about 3.7 GB: 1.4 GB of Cargo sources (the producer's publish-time trees
pull in versions no consumer locks) and 0.7 GB of producer runs.

## Producer-backfill store (evaluation-v2, primary)

Rote's facts are produced by the distribution system (crates.io / docs.rs-style
infrastructure) or by package authors, for every published release, without
seeing any consumer. v1 and the first v2 candidates instead reused facts
between the corpus' consumers (leave-one-project-out). That measures reuse
between consumers, not the store Rote proposes, and stays in the reports only
as a secondary comparison. The **producer-backfill store** holds what a
registry-side job would have: facts for every release in the corpus closures,
extracted once per producer profile. Coverage is then decided by admission and
by whether the producer's facts apply to the consumer's context.

### Producer context (`cargo-producer-v1`)

[`rote00/producer.py`](rote00/producer.py). The inventory is every registry
package that some corpus configuration documents (doc-mode library units of
`cargo doc --unit-graph`). For each such release R (name@version):

- **Admission.** R's `.crate` must match the sparse-index `cksum`. Cargo checks
  every download against the lockfile, and the lockfile's checksums come from
  the index. This is the consumers' rule.
- **Resolution policy `publish-time-max-v1`** (`make build`, network). A
  synthetic root package has exactly one dependency, `R = "=<version>"`, with
  the profile's features. It is resolved with `cargo generate-lockfile
  --publish-time <R's pubtime>`. That is Cargo's own resolver restricted to
  versions published at or before R. The sparse index carries `pubtime` for
  every version (all 19,385 cached entries had one), so the crates.io API is
  not needed. The planned crates are then fetched.
  - Why: the tree is a pure function of R and the registry's history, so a job
    at publish time and a backfill later agree, and no consumer is involved.
  - R is a dependency of the root, not the root, so its compiler invocations
    are the ones a consumer's Cargo makes for a registry dependency (registry
    source path, capped lints). docs.rs builds R as the root. That differs only
    in key-ignored arguments and in that R's dev-dependencies join resolution.
  - Not reproducible: the index says *whether* a version is yanked, not *when*.
    Cargo never picks a yanked version afresh, so a release whose dependency
    (or itself) was yanked after publication cannot be backfilled under this
    policy. It is recorded as `failed: resolution (yanked since publish)`.
- **Profiles:** feature modes {`default`, `all`} × targets
  {`aarch64-apple-darwin`, `x86_64-unknown-linux-gnu`}. `all` lists every
  explicit feature and every optional dependency's implicit feature, like
  `--all-features`. A profile that fails to resolve or build is recorded as
  failed, never dropped.
- **Production** (`make run`, offline): a cold `cargo doc -p R --lib --no-deps
  --target <t>` of the planned root, through the consumers' wrappers, with the
  pinned toolchain. Build scripts run on the producer. Facts are derived for
  R's unit only, with every unit named by release identity
  (`release-identity-v1`: each exact key in a fact becomes the keyed unit's
  `name@version`). There is no `--cfg docsrs` and no docs.rs metadata.
- **Producer key:** the digest of the scheme, the release (name, version,
  checksum), the profile (feature mode and list, target), the policy and
  publish time, the toolchain, and the resolved lockfile's registry rows.
- **Manifest** (published next to the facts, zstd): the producer key, status,
  R's exact key (`invocation-closure-v1`), its interface-projected key
  (`interface-projection-v1`), and the facts' digest and size. Producer
  build-script runs are published under `build-script-run-v1` keys.

### Applicability (`cargo-producer-apply-v1`, [`rote00/backfill.py`](rote00/backfill.py))

A consumer unit U uses R's producer facts when U's interface-projected key
equals the key the producer published for R under some profile. The client
computes its key over its own plan: Cargo's unit graph and its build-script
outputs, which it fetches where a producer build-script run has an equal key.
No check reads U's facts. Equal projected keys mean every check below holds,
and the analysis reports which checks fail when they don't:

| Check | Rule |
| --- | --- |
| A1 identity | same name, version and checksum (registry-admitted) |
| A2 toolchain | same pinned rustc |
| A3 own inputs | crate name and types, edition, semantic flags, sources, Cargo-set environment; and the same `env!`/`option_env!` reads (e.g. `MACOSX_DEPLOYMENT_TARGET`) |
| A4 features | the same enabled features, after the consumer's feature unification |
| A5 build-script outputs | the same non-feature cfgs, `rustc-env` variables and OUT_DIR digest |
| A6 target | the same observed target cfgs (`interface-projection-v1`: target cfgs R's library sources name, plus pointer width and endianness; the full triple when OUT_DIR is non-empty) |
| A7 dependencies | every `--extern` names the same release (*versions*), and each extern satisfies A1–A7 recursively (*contexts*) |

**Soundness is measured.** Every admitted dependency unit of every
configuration is compared with R's producer facts under every profile that
produced them, per part (declarations, exports, unresolved exports,
references), with both sides named by release identity. A difference where the
rule holds is a correctness failure and counts in `required_answer_mismatches`.
So does a reused producer build-script output that differs from the
consumer's. The report also shows two other rules. Exact-key equality is the
same rule with A6 on the full triple. A `shallow` rule (A1–A6 and A7 versions,
but not A7 contexts) is shown only for its measured soundness; it is not a
candidate.

Queries are v1's draw (same seed). They are answered over release-identity facts
on both sides, and every answer is compared with the local answer.
`backfill-partial` adds partial answers, as in v2.

### Accounting

Context establishment charges:
- planning (`cargo doc --unit-graph`);
- exact and projected key computation;
- the applicability check;
- SHA-256 verification of every fetched byte;
- compiling and running every build script that has no producer run with an
  equal `build-script-run-v1` key.

Fetched bytes are the manifests of every profile of every admitted release,
plus the covered facts and any fetched OUT_DIR content. Uncovered units fall
back to v1's local cost model. Producer CPU is reported, not charged to the
client. It comes from the producer's recorded compiler invocations plus Cargo's
build-script wall time, measured per release from cold (no cache shared
between releases).

### Producer-backfill run (2026-11-16, unscored, dirty tree on `c923339`; results/20261116T013004Z-c9233390)

Cold `ECOSYSTEMS= make run`. Medians over the 18 configurations that built.

| Check (threshold) | backfill | backfill + partial | LOO exact (v1) | LOO build-scripts (v2) | LOO combined (v2) |
| --- | ---: | ---: | ---: | ---: | ---: |
| unit coverage (≥ 0.5) | 0.414 | 0.414 | 0.290 | 0.290 | 0.290 |
| declaration query coverage (≥ 0.5) | 0.194 | 0.194 | 0.136 | 0.136 | 0.136 |
| prefix query coverage (≥ 0.25) | 0.000 | 0.048 | 0.000 | 0.000 | 0.012 |
| references query coverage (≥ 0.25) | 0.040 | 0.089 | 0.013 | 0.013 | 0.033 |
| avoided extraction (≥ 0.4) | 0.395 | 0.395 | 0.157 | 0.235 | 0.228 |
| context establishment (≤ 0.5) | **0.220** | **0.220** | 0.504 | 0.372 | 0.378 |
| warm / cold p95 (≤ 5 / 250 ms) | 0.99 / 75 | same | 0.88 / 71 | 0.88 / 71 | 0.91 / 45 |
| fetched per run (≤ 64 MiB) | 0.9 MiB max | same | 1.4 | 1.4 | 2.1 |
| answer mismatches + soundness failures (0) | 1 | 1 | 0 | 1 | 1 |

LOO = leave-one-project-out (secondary). No candidate meets the coverage
thresholds. Backfill comes closest on avoided work (0.395 against 0.4) and
halves context establishment.

**Store contents.** All 439 inventory releases were planned. 431 have facts
under at least one profile; 1,595 of 1,756 release × profile runs succeeded.
The failures:
- 21 resolutions failed because a dependency, or the release itself, was
  yanked after publication. Examples: `crossbeam-channel 0.5.13` is locked by
  consumers but yanked; the `icu_*` 1.5 releases need yanked `zerovec 0.10.2–3`.
- 1 all-features resolution conflict (`indexmap 2.14.0`).
- 117 builds failed:
  - all-features enables `rustc-dep-of-std`, or the crate guards against
    `--all-features`, as `addr2line` does;
  - Linux cross builds need a C toolchain.

Only 10 consumer units (0.8%) have no producer facts at all.

**Soundness (4,873 comparisons, every unit × every producing profile):**

| Part | applicable, equal | applicable, different | inapplicable, equal | inapplicable, different |
| --- | ---: | ---: | ---: | ---: |
| declarations | 1,290 | **0** | 1,637 | 1,946 |
| exports | 1,290 | **0** | 2,434 | 1,149 |
| unresolved_exports | 1,290 | **0** | 3,543 | 40 |
| references | 1,290 | **0** | 782 | 2,801 |

The rule is sound on this corpus. Every difference is explained by a failing
check: 0 unexplained, and the check decomposition agrees with key equality in
all 4,873 comparisons. The rule is loose: 1,637 refused comparisons have equal
declarations.
- Exact-key equality admits only 751 comparisons.
- The `shallow` rule, which skips recursive dependency contexts, admits 1,454
  but is **unsound**: 10 comparisons have different declarations. A7
  *contexts* (dependency features and deeper versions) can change a crate's
  declarations, through auto-trait impls and re-exported items.

**Why producer facts differ** (2,880 comparisons differ in some part):

| Cause | involved | sole cause |
| --- | ---: | ---: |
| dependency versions (publish-time vs lock-time) | 2,416 | 659 |
| features (consumer unification vs default/all) | 1,929 | 137 |
| target (observed cfgs) | 694 | 56 |
| env reads | 146 | 0 |
| dependency features/contexts | 141 | 10 |
| build-script outputs | 131 | 0 |

Inapplicable units by first failing check:

| First failing check | Units |
| --- | ---: |
| A4 features | 334 |
| A7 versions | 302 |
| A7 contexts | 82 |
| A3 env reads | 57 |
| A5 build-script outputs | 4 |

The env reads are mostly not real environment dependence. Of the env-dep
records on consumer units, 38 are `OUT_DIR`, recorded with Cargo's per-build
hash in the path (`$TARGET/.../build/serde/<hash>/out`), so the frozen
`invocation-closure-v1` key splits on Cargo's hashing there. The remaining
reads are `CARGO_PKG_VERSION*` (5–15) and true ambient reads such as
`MACOSX_DEPLOYMENT_TARGET` and objc2's `UNSAFE_OBJC2_ALLOW_CLASS_OVERRIDE`
(3 each). Fixing the `OUT_DIR` case needs a new key revision; it is not changed
here.

**Correctness failure (build scripts).** `onig_sys 69.9.1` has one
`build-script-run-v1` key but two OUT_DIR digests across two producer runs of
`syntect 5.3.0`: its C build writes non-reproducible objects into OUT_DIR, the
same class as v2's `lock_api` finding. This is the 1 in the verdict's
correctness row. Facts and answers have 0 mismatches over 14,400 sampled
queries per candidate, including partial answers.

**Client cost.** Context establishment has a median of 12.6 CPU-s, 22% of the
baseline:
- build-script compilation 4.5 s;
- build-script runs 6.3 s (wall);
- planning 0.08 s;
- keys 0.36 s;
- applicability 0.14 s.

190 of 283 registry build-script runs have a producer run with an equal key, so
their outputs are fetched instead of built and run. That is why context
establishment falls from 0.50 to 0.22. Producer-run build scripts remove
client cost only where the client's build-dependency versions and features
match the producer's.

Fetches per configuration are 0.9 MiB at most: manifests median 105 KiB, facts
545 KiB, OUT_DIR 0.3 KiB. Avoided CPU is positive in all 18 configurations,
with a median of 22.4 s.

**Producer cost.**
- 5,681 CPU-s for 1,756 runs, from compiler invocations plus build-script wall
  (5,821 s with Cargo and wrappers).
- Per run, the median is 1.2 s, p95 11.3 s and max 124 s.
- Per release over all 4 profiles, the median is 6.7 s and the mean 12.9 s.
- The `all` profiles cost 70% of it.
- Store: 56 MiB of facts (median 12 KiB per release and profile) and 616 KiB
  of manifests.

**Ecosystem scale.**
- (a) Every published version of the 284 closure crates: 12,052 versions, about
  72 core-hours and 2.0 GiB of store. Basis: per crate, published versions
  (from the sparse-index files) × that crate's measured mean cost per release.
  The largest contributors are `git2`, `libgit2-sys`, `rust_decimal`, `clap`
  (462 versions) and `sysinfo`.
- (b) crates.io-wide: unmeasured. No allowed host lists all versions without
  the full database dump.
- At the median avoided 22.4 CPU-s, this corpus's producer CPU amortizes after
  about 254 consumer configuration runs.

**docs.rs is not this producer.** 133 of 439 releases name `docsrs` in their
sources, and 256 carry `[package.metadata.docs.rs]`. docs.rs builds with
`--cfg docsrs` and those features, so its output would not apply to a
consumer's build of them.

**Findings.**
1. **Applicability, not store contents, is the bottleneck**, as on npm. The
   producer has facts for 99% of consumer units, and 60% are still
   inapplicable.
2. **Dependency versions are the dominant axis.** Publish-time resolution
   differs from consumers' lock-time resolution in 2,416 differing
   comparisons; it is the sole cause in 659.
3. **Feature unification is the second axis.** Consumers enable feature sets
   that are neither `default` nor `all`. 324 refused comparisons have equal
   facts despite different features, so features are often irrelevant to the
   facts. A per-part rule that keys only on the features a crate's cfgs read
   could exploit that, but it is unmeasured.
4. **Recursive dependency contexts matter.** The shallow rule is unsound
   (10 declaration differences).
5. **Prefix coverage stays 0 all-or-nothing.** Partial answers raise it only
   to 4.8%, because the scope is every direct dependency.
6. **Build-script outputs published by producers** carry most of the gain in
   context establishment, but OUT_DIR reproducibility (`onig_sys`, `lock_api`)
   makes them a correctness risk.

**Unmeasured (backfill):**
- crates.io-wide cost;
- other feature profiles (e.g. docs.rs metadata features, or the per-consumer
  unified set);
- a "latest at backfill time" or lock-informed resolution policy;
- a producer that caches dependency builds;
- author-published facts;
- yank-time history (not published, so publish-time resolution cannot be
  replayed exactly);
- per-operation applicability (exports only).

## What is compared

| | Local baseline (per project configuration) | Producer backfill (primary) | Exact-context reuse (secondary) |
| --- | --- | --- | --- |
| Declaration + docs | rustdoc JSON of every dependency crate | the release's producer facts, where `cargo-producer-apply-v1` holds | facts for the same unit key, produced by another project |
| Exported-name prefix | the same rustdoc JSON, names reachable from crate roots | same | same |
| References | the same rustdoc invocation replayed with `--generate-link-to-definition` | same | same |

The secondary **store** is simulated as leave-one-project-out. A project's
queries can reuse only facts that *other* projects in the corpus produced. All
of a project's own configurations are excluded.

## Exact context (`invocation-closure-v1`)

`build` and `run` route every `rustc`/`rustdoc` call through
[`rote00/wrapper.py`](rote00/wrapper.py). The wrapper records its arguments,
environment, a path-normalized digest of generated `OUT_DIR` content, and its
resource usage. A unit's key ([`rote00/keys.py`](rote00/keys.py)) is the digest of
the following, with machine paths replaced by placeholders:

- registry package identity (name, version, `Cargo.lock` checksum);
- crate name, crate types and edition;
- target triple;
- every `--cfg`;
- semantic `-C`/`-Z` flags;
- Cargo-set environment;
- env vars the compiler recorded as read via `env!`/`option_env!` (dep-info `# env-dep:`);
- generated-code digest;
- toolchain;
- the keys of every `--extern` artifact, recursively.

Unknown arguments are kept, so they can only split contexts, never merge them.
Arguments are dropped only when they control diagnostics, output placement or
encoding (`-Z embed-metadata`), lint levels, or Cargo's own hashes.

**Admission:** a registry package whose `Cargo.lock` checksum matches the
downloaded crate (Cargo enforces this under `--locked`). Consumer crates are
private. They are never looked up and are excluded from both sides of the cost
accounting.

## Facts and correctness

[`rote00/facts.py`](rote00/facts.py) turns each unit's outputs into canonical
facts with no machine paths, rustdoc ids or Cargo hashes:
- public declarations with docs, spans, and canonical signatures;
- exported names reachable from the crate root, including re-exports and globs;
- source-link occurrences with typed targets.

The analysis checks three things:
1. **Key soundness:** every pair of units with equal keys, across all projects,
   must produce byte-identical facts.
2. **Reuse correctness:** every reused unit's facts must equal the evaluated
   project's own extraction.
3. **Answer correctness:** every sampled query that reuse answers fully must
   match the local answer.

Any mismatch fails `required_answer_mismatches`. A mismatch is reported as a
measurement result, not as a harness error.

## Accounting

CPU seconds, from per-invocation `rusage`. Build-script execution comes from
Cargo's `--timings` report, in wall seconds.

- **Baseline:** every non-private `rustc` unit, plus build-script execution,
  plus each dependency's rustdoc work (JSON for declarations and prefix,
  link-to-definition HTML for references).
- **With reuse:**
  - *Context establishment:* compiling and running every build script, plus the
    build-dependencies they need. Their outputs are key inputs, so the client
    must reproduce them.
  - *Fallback:* rustdoc for each uncovered unit, plus the `rustc` metadata
    builds in its extern closure.

## Unscored development runs

Four unscored runs on 2026-11-13, while the contract was still a draft, gave the
same coverage numbers. Correctness held: no conflicts between equal keys, no
mismatches between reused and local facts, and no answer mismatches among 14,400
sampled queries. Coverage and avoided work would have failed:

- median unit coverage 29% (threshold 50%);
- query coverage 14.5% for declarations, 0% for prefixes, 1.3% for references;
- avoided extraction 16.8% (threshold 40%).

Most splits between keys of the same package come from the target triple and
from transitive `--extern` keys. 433 crate identities produced 745 exact keys.
The 0% prefix coverage comes from how coverage is counted. A prefix query's scope
is every direct dependency, and the query counts as covered only when all of them
are reused. No run reaches that, even though on average about 8% of each scope is
covered. Exact-context reuse with no partial answers turns any missing direct
dependency into a full local fallback.

`evaluation-v1` was frozen afterwards with its thresholds unchanged. A narrowed
profile (for example host-target keys only, or partial prefix answers merged with
local fallback) belongs in a separate `evaluation-v2`.

## evaluation-v2 (draft, unscored)

[`config/evaluation-v2.toml`](config/evaluation-v2.toml) tests three narrowings
from v1's decision, separately and combined, on the same corpus, store and
queries. It copies every v1 threshold verbatim. `make run` writes the v1 scored
report as before, plus `v2-report.md` and `v2-summary.json` next to it. Each
row is a combination of three switches:

| Candidate | Partial answers | Interface projection | Published build-script outputs |
| --- | :---: | :---: | :---: |
| `exact` (v1 method, v2 accounting) | | | |
| `partial` | ✓ | | |
| `projection` | | ✓ | |
| `build-scripts` | | | ✓ |
| `combined` | ✓ | ✓ | ✓ |

- **Partial answers** ([`rote00/v2.py`](rote00/v2.py)): a query's scope is
  served from reused facts for covered units and from local extraction of the
  rest. Every sampled query's merged answer is compared with the fully local
  answer. Query coverage becomes the mean served share of each query's scope
  work (`1 - local_work_share`).
- **Interface projection** ([`rote00/projection.py`](rote00/projection.py),
  `interface-projection-v1`): declaration and export facts are keyed on the
  exact key with the target triple replaced by the target cfgs the package's
  library sources name, plus pointer width and endianness, and with each
  extern's key replaced by its projected key. The facts stage derives
  projected facts from the same rustdoc JSON, naming external items by
  projected key. References stay on exact keys. Every projected-key collision
  across the corpus must carry identical projected parts.
- **Published build-script outputs** ([`rote00/buildscripts.py`](rote00/buildscripts.py),
  `build-script-run-v1`): a build-script run is keyed by the exact key of the
  compiled script, package, platform, host, features, profile and its `links`
  runs. A covered run is fetched (its cfgs, environment and OUT_DIR content)
  instead of compiled and run. Coverage is leave-one-project-out. The client
  still plans the build, computes keys, verifies fetched OUT_DIR content, and
  runs every uncovered, private or unkeyable script.

v2 accounting adds two client charges to context establishment for every
candidate: planning (CPU of `cargo doc --unit-graph`, recorded at extraction)
and key computation (measured during analysis).

### First v2 run (2026-11-15, unscored, dirty tree on `8af56ee`)

Cold extraction. No candidate meets the v1 thresholds:

| Check (threshold) | exact | partial | projection | build-scripts | combined |
| --- | ---: | ---: | ---: | ---: | ---: |
| unit coverage (≥ 0.5) | 0.290 | 0.290 | 0.290 | 0.290 | 0.290 |
| prefix query coverage (≥ 0.25) | 0.000 | 0.011 | 0.000 | 0.000 | 0.013 |
| references query coverage (≥ 0.25) | 0.013 | 0.032 | 0.013 | 0.013 | 0.032 |
| avoided extraction (≥ 0.4) | 0.155 | 0.155 | 0.149 | 0.250 | 0.242 |
| context establishment (≤ 0.5) | 0.519 | 0.519 | 0.526 | **0.334** | **0.340** |
| answer mismatches + key conflicts (0) | 0 | 0 | 0 | 1 | 1 |

- **Partial answers** are correct (0 mismatches over every sampled query) but
  serve little: the median prefix or references query still needs 99–100% of
  its scope work locally, because the uncovered scope units share almost the
  whole rmeta closure.
- **Projection** is sound on this corpus: 745 exact keys map to 669 projected
  keys with 0 conflicts. Its gain is limited to Linux configurations reusing
  macOS facts (tokei/linux 5 → 13 covered units). Most crates name a target
  cfg somewhere, and that splits their dependents recursively. 3 units were
  refused because a projected key was ambiguous within one closure.
- **Build-script outputs** are the only candidate that moves a threshold:
  context establishment drops from 0.52 to 0.33 (94 of 283 registry
  build-script runs covered leave-one-project-out). It also records a
  correctness failure: `lock_api 0.4.12` has one build-script key but two
  OUT_DIR digests across two bat configurations. Its autocfg probes write
  compiler output into OUT_DIR, which is not reproducible.

## Completeness fix (v1 and v2)

An answer whose scope includes a unit with no facts for the operation (for
references: references never produced) is now refused as incomplete. Before,
it was answered as an empty complete answer. A refused answer never counts as
covered. On corpus-v1 every documented unit has references, so no v1 number
moves.

## Format changes (additive only)

Existing fields keep their meaning; readers of v1 formats can ignore the new
ones. The v2 analysis reports a candidate as unmeasured when its inputs are
absent (for example a facts directory without projected facts).

- Invocation records (`build/runs/*/*/invocations/*.json`): `out_dir_bytes`,
  the raw size of OUT_DIR.
- `build/runs/*/*/run.json`: `target_cfgs` (`rustc --print cfg` per triple for
  the configuration's target and the host) and `unit_graph` (timing of
  `cargo doc --unit-graph`, same fields as `rustdoc`). Cargo's stderr from that
  command now goes to `unit-graph.log` instead of being discarded.
- `build/facts/*/*/units.json`: top-level `projection_scheme`. Every unit row:
  `extern_names` (parallel to `externs`), `out_dir_bytes`, `projected_key`.
  Documented unit rows: `projected_scheme`, `projected_self_key`,
  `projected_facts`, `projected_part_digests`, `projected_zst_bytes`.
- `build/facts/*/*/<key>.iface.json.zst`: projected declaration and export
  parts.
- `results/<run>/summary.json`: per-run `refused_answers`.
- `build/facts/*/*/units.json`, documented unit rows (producer backfill):
  `release_scheme` (`release-identity-v1`), `release_identity`,
  `release_facts`, `release_digest`, `release_part_digests`,
  `release_zst_bytes`; and `build/facts/*/*/<key>.release.json.zst`, the
  same facts with every exact key replaced by the keyed unit's `name@version`.
- `build/producer/` (new): `index/` (sparse-index files), `plans/<release>/<mode>/`
  (synthetic root, publish-time `Cargo.lock`, `plan.log`), `plan.json`,
  `runs/<release>/<profile>/` (the consumers' run layout plus producer fields in
  `run.json`; rendered source pages are deleted once parsed) and
  `facts/<release>/<profile>/` (`units.json`, facts, `manifest.json.zst`).
- `results/<run>/backfill-summary.json` and `backfill-report.md` (new).
- `facts.load_run_dir`/`extract_run_dir` and `extract.run_rustdoc(src=,
  doc_args=)` generalize the existing functions; consumer behavior is unchanged.
  A unit documented without any rustc unit for itself (the producer's
  `--no-deps` release) names its local targets by its doc key, and the
  dep-info scan skips directories named `*.d` (a vendored OpenSSL build has
  one).

## Findings recorded while building the harness

These are part of the result. Each one changed the harness instead of being
hidden:

- `rust-analyzer scip` indexes workspace members only, never dependency source,
  so it cannot be a closure-wide references baseline. Compiler-resolved
  links from rustdoc replace it.
- `objc2` reads `MACOSX_DEPLOYMENT_TARGET` through `option_env!`. Ambient
  environment can change a dependency's meaning, so keys include every env read
  that the compiler records. Producers would have to publish that set for lookups.
- Rustdoc JSON spans and rendered source paths contain absolute paths, and
  generated files sit in a Cargo-hashed `OUT_DIR`. Facts are therefore normalized
  per unit (`$OUT_DIR/...`); without that, equal contexts would not share facts.
- Cross-compiling to `x86_64-unknown-linux-gnu` fails on this host for bat, eza
  and fd-find, because C build scripts need a cross C toolchain. These contexts
  are recorded as failed, not dropped.

## Layout

```
config/evaluation-v1.toml   versioned contract, frozen 2026-11-14 ⇒ scored report
config/evaluation-v2.toml   draft contract: producer backfill (primary) ⇒ backfill-report.md;
                            leave-one-project-out candidates ⇒ v2-report.md (unscored)
corpus/projects-v1.toml     8 crates.io CLI tools × configurations, pinned checksums
rote00/                     harness (stdlib-only Python)
tests/                      `make check`
build/                      ignored: cargo-home, downloads, runs, facts, producer/
results/<utc>-<commit>/     ignored: summary.json + report.md (v1), v2-summary.json +
                            v2-report.md (v2), backfill-summary.json + backfill-report.md
                            for each analysis
```

Commit reviewed evidence separately under `evidence/<run-id>/` once the
contract is frozen and a scored run is accepted for the record.
