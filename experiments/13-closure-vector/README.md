# 13 — Closure vector: implementation

Implements [BRIEFING.md](BRIEFING.md), experiment 13 of
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md) (sections 3 and 5). The
contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml) is a
**draft**, so every report says **UNSCORED**.

```sh
mise exec -- make -C experiments run ONLY=13-closure-vector   # build, check, run
make build   # tables, clients, ground truth, closure manifests; then the lockfile sample (network)
make check   # unit tests + manifests verify, tampering, recomputation, determinism, all answers
make run     # offline: establishment, manifests, cold queries, sharing; results/<utc>-<commit>/
```

Requirements: uv and Python 3.14 (stdlib only; pinned by the repository's
mise config and `uv.lock`). No other toolchain: the harness launches no
tools except `git` for the run record. `build check run` takes about 80 s
(the sample fetch about 25 s of it). Inputs, read-only:

- `../00-useful-coverage/build/` (Rust: projects, Cargo's registry index
  cache and unpacked sources, consumer facts, producer runs and plans),
  `../00-useful-coverage/jvm/{corpus/locks,build/facts,build/producer}`,
  `../00-useful-coverage/ts/{build/inputs,build/facts,build/producer,tools}`,
  and 00's latest results (baselines). 00's pure `buildscripts` and
  `lockfile` modules are imported with bytecode writing disabled.
- `../12-shard-layout/build/{store,workload}` (paged store, captured queries)
  and 12's `layout` module.
- `../11-link-binding/build/{rust,ts,jvm}/shards`, `jvm/pairwise`, `ts/merge`,
  `ts/clients`: referenced by digest (shard references, JVM class lists,
  pairwise-table names, merge-key comparison). Another worker may rebuild 11;
  `build` reads it once.

`build` fails naming the make target when 00's or 12's inputs are missing.
Network, in `build` only (`rote13/sample.py`): `static.crates.io`,
`index.crates.io`, `raw.githubusercontent.com`; every pinned file is
sha256-verified, index files are recorded in `build/sample/index-digests.json`.

## What runs where

- **Registry / cache side (`build`).** Published tables (below), client
  files (each configuration's own lockfile and manifests), ground truth
  (00's planner output; never read by the client), the lock-only
  configuration, release manifests and closure manifests. Every artifact is a
  pure function of public data plus the lock.
- **Client side (`run`).** Lock-only establishment under an audit hook (every
  file opened outside the client's own files, the published tables and the
  Python installation is a violation, and so is any process launch); opening
  and verifying closure manifests; tier-3 assembly from per-release
  manifests; every captured query answered through the manifest.

## Lock-only context establishment

The client computes its configuration from its lockfile and own manifests
plus table lookups. No Cargo, rustc, build script, Maven, Elide, npm or
TypeScript planner runs, and no dependency file is read. (Gradle was removed
from the experiments by decision on 2026-11-16; the JVM figures below that
mention it come from 00's corpus revision 1.)

| | Client reads | Published tables | Output |
| --- | --- | --- | --- |
| Rust ([`cargo.py`](rote13/cargo.py)) | Cargo.toml, Cargo.lock, target, features | release rows (index row: deps with kind/target/optional/default-features/features/rename, features + features2; lib name, proc-macro, build script from the release's published Cargo.toml); `rustc --print cfg` per triple; build-script outputs per (release, platform, features) from 00's producer runs | units (release, platform, host/target, features), `--extern` slots, build-script outputs or a counted miss |
| JVM ([`jvm.py`](rote13/jvm.py)) | maven-lock.json, or Elide's lock as elide-lock.json; target JVM (corpus revision 1 used gradle.lockfile + verification-metadata.xml) | per release: jar/sources sha256, direct dependency modules (compile/runtime, non-optional, from the producer's Maven tree of that release), multi-release versions, and for code-free releases the producer's linkage target and its closure (00's linkage-v1) | jar units (sha256, sources, `--release`, multi-release selection), per-unit closure by a transitive walk at locked versions |
| TypeScript ([`npm.py`](rote13/npm.py)) | package.json, package-lock.json, compiler options | per release: typed, per profile entries and import labels (plus specifiers the producer's tree left open), globals/augmentations, `/// <reference lib>`; per compiler: lib reference graph and lib map | compiler, resolution and modes (option defaulting), program units (roots, automatic `@types`, label walk via Node's lookup with the `@types` fallback), entries, slots, lib files, environment, merge key |

Feature resolution is Cargo's resolver 2 (resolver 1 for edition-2018 roots:
one feature set per package, root dev-dependencies and every platform's
feature requests unified), reimplemented and checked against 00's unit
graphs. Maven has no lockfile: `maven-lock.json` is 00's single resolution,
the "resolution once, cached by build-file digest" case; its one-time cost is
reported, not charged.

## Closure manifest (`r13-closure-v1`, [`manifest.py`](rote13/manifest.py))

One per resolution:

- **Instance table:** subtree node key, instance id, release, slot label,
  condition assignment, bound store objects with their release roots.
  Conditions: Rust platform/host/features/build-output digest; JVM jar
  sha256/`--release`/multi-release; TypeScript profile/compiler.
- **Slot bindings:** per instance (slot -> instance) and for the root.
- **Binding-table references:** 11's JVM pairwise tables between closure
  jars; the TypeScript global merge table key.
- **Link tables:** JVM class -> instance (closure order; class lists from 11's
  interface tables); TypeScript merge key and environment; Rust features in
  each condition.
- **Merged exported-name prefix index:** a directory (first key, SHA-256,
  size) of closure-wide name pages (`name NUL path NUL kind NUL u16
  instance`, ≤ 64 KiB, zstd 19 with 12's dictionary), fetched on demand.
- **Embedded release manifests**, one per bound object: 12's compressed
  per-release manifest, all its directory pages with Merkle proofs, and link
  rows. This folds 12's directory level into the manifest (12's
  recommendation).

Verification: each embedded release manifest must hash to its signed release
root (12's roots; trust is 05's), and each directory page must verify by its
Merkle path. The instance table, slot bindings, merged name index and class
table are derivations: `check` recomputes them from the lock and the tables
for every manifest.

**Subtree node DAG** ([`closure.py`](rote13/closure.py)):

    key(n) = H("node", release, condition, sorted[(slot, key(child))])

Strongly connected components are condensed first (npm peer cycles), so a
member's key depends on identities only. Two locks share every node whose
release, condition and bound subtree agree. Assembly tiers:

1. exact hit on the lock key (lock digest + configuration request);
2. subtree hits plus new nodes;
3. client assembly from per-release manifests fetched in one batch: verify,
   decode, join with the lock-only graph, compute node keys. This tier has no
   merged name index, so prefix queries use each instance's own name leaves.

## Cold path and network model ([`query.py`](rote13/query.py))

The queries, scopes and expected answers are 00's, as 12 captured them
(Rust 13,295; JVM 19,200; TS 24,000). With the manifest, declaration and
references need one round trip (leaf pages in parallel, verified by Merkle
path) and prefix needs one (merged name pages, or per-instance name leaves at
tier 3). Local work is measured in Python, single-threaded, with pages read
under `F_NOCACHE`. Latency is modeled as local + round trips × RTT + bytes /
bandwidth:

- cached manifest: 1 round trip;
- tier 1: plus the manifest fetch (1 round trip, its bytes) and open time;
- tier 3: plus the batch of every instance's release manifest (1 round trip)
  and the measured assembly time;
- tier 3 lazy: only the scope's release manifests, with assembly time scaled
  per object.

Profiles: lan 1 ms / 1 Gbit/s and broadband 20 ms / 100 Mbit/s (12's), and
far 80 ms / 50 Mbit/s. The first 25 queries per operation and configuration
are timed (as in 12).

## First run (2026-11-16, UNSCORED, dirty tree on `cd0d1e1`; results/20261116T043021Z-cd0d1e1b)

The full `make clean build check run` took 81 s on an 18-core M5 Max, with
other work running.

**Correctness (`make check`).**
- All 72 manifests verify.
- 432 of 432 tampering attempts are rejected, with 0 control failures. The
  attacks: a release-manifest byte, a directory-page byte, a proof hash, a
  wrong signed root, truncation, and a merged-name-page byte.
- Instance tables, slot bindings, merged name indexes and JVM class tables
  all recompute from the lock.
- Rebuilds are byte-identical.
- 56,495 of 56,495 captured queries answer exactly as 00 expected. This
  holds through both the merged and the per-instance prefix paths.

**Gates:**

| Gate (plan) | Result |
| --- | --- |
| context establishment ≤ 0.1 of baseline CPU | **pass**: max 0.0008 (Rust), 0.00004 (JVM), 0.0043 (TS) |
| tier-3 assembly ≤ 1 CPU-s / 500 releases | **pass**: max 0.040 |
| dependency files opened / processes (0) | **pass**: 0 of 1,865 opens |
| answer mismatches (0) | **pass**: 0 |
| cold p95 ≤ 20 ms, cached manifest | **fail** at broadband (20.8–30.1 ms) and far (81–99 ms); pass on lan (≤ 3.1 ms) |
| cold p95 ≤ 50 ms, tier 3 | **fail** at broadband for Rust and JVM (52–59 ms; TS 47–55 ms) and at far (172–194 ms); pass on lan (≤ 7.7 ms) |

**Lock-only establishment against 00's planners.** The table gives CPU
median (max) per configuration, then its share of 00's context
establishment and of 00's baseline.

| | Exact configurations | CPU, median (max) | Share of 00's context establishment | Share of baseline |
| --- | ---: | ---: | ---: | ---: |
| Rust | 15 / 18 | 16 ms (20); 13 ms is loading the 1,957-row release table | 0.0013 | ≤ 0.0008 |
| JVM | 22 / 24 | 0.3 ms (0.7) | 0.00005 (00: 3–10 CPU-s of Gradle/Maven resolution) | ≤ 0.00004 |
| TS | 19 / 30 | 2.5 ms (3.4) | 0.014 | ≤ 0.0043 |

The residual differences:

- **Rust:** `tokei`'s host-side `libc` is planned by Cargo with
  `default,std`, while no edge in the published rows asks for them; the client
  computes none (1 unit in 3 configurations, cause not found). All other units,
  features and `--extern` edges match in all 18 configurations, including
  hyperfine's resolver-1 unification.
- **Rust build-script outputs:** of 267 matched units with a build script,
  - 192 come from the producer table and are equal;
  - 68 miss, because no producer run exists at the consumer's feature set
    (4 producer profiles, as in 11);
  - 7 differ only in OUT_DIR digest (`lock_api`, `libgit2-sys`, and
    `num-traits` autocfg probes: non-reproducible OUT_DIR). Their cfgs and
    rustc-env are equal.
- **JVM:** Guava 32.1.2's Gradle module metadata drops `j2objc-annotations`
  from the runtime variant, but the POM-derived table keeps it (2 Gradle
  configurations, 2 units). The jib/android Guava jar under `-jre` coordinates
  is detected by sha256 and bound to its own release.
- **TS:**
  - Node10 entry resolution is not published, so the bundler profile stands
    in: 5 configurations, 1–2 units.
  - A deprecated `@types/nock` stub is included: 3 configurations.
  - probot's duplicate installs of one `@octokit/types` release are redirected
    by the compiler: 10 slots bind to another install of the same release.
  - Lib files, resolution, modes and compiler match in 30 of 30
    configurations. The global merge key equals 11's in 30 of 30.

**Manifests.**

| | Instances, median (max) | Manifest, median (max) | Merged name pages, median | Open | Tier-3 assembly |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rust | 88 (200) | 94 KiB (158) | 99 KiB | 1.9 ms | 2.2 ms (max 4.2) |
| JVM | 8 (30) | 30 KiB (151) | 46 KiB | 0.5 ms | 0.4 ms |
| TS | 24 (85) | 33 KiB (70) | 60 KiB | 0.6 ms | 0.7 ms |

The tier-3 batch (every instance's release manifest) is a median of 77 / 20 /
28 KiB. Embedded release manifests are a median of 83% (67–86%) of a closure manifest.

**Cold latency.** The table gives p95 in ms as cached manifest / tier 1 /
tier 3 / tier 3 lazy.

| | lan | broadband | far |
| --- | --- | --- | --- |
| Rust declaration | 1.2 / 6.8 / 7.3 / 2.2 | 20.9 / 56.6 / 55.1 / 41.1 | 81.8 / 190 / 186 / 162 |
| Rust references | 3.1 / 7.2 / 7.7 / 4.5 | 30.1 / 60.1 / 59.1 / 51.3 | 99.1 / 197 / 194 / 181 |
| JVM prefix | 1.6 / 6.1 / 6.8 / 4.3 | 21.7 / 55.9 / 56.5 / 47.6 | 83.0 / 189 / 189 / 174 |
| TS declaration | 1.2 / 4.0 / 4.2 / 2.2 | 20.9 / 47.8 / 47.1 / 41.2 | 81.7 / 174 / 173 / 162 |

Local work is at most 1.4 ms at p95. Every operation is one round trip
after the manifest, against 12's 2–3. At 20 ms RTT and above, latency is round
trips: one RTT already exhausts the 20 ms cached-manifest budget, and two
exhaust most of the 50 ms tier-3 budget. The full report is in
`results/.../report.md`.

**Subtree sharing.** Node sharing is measured against locks of *other*
projects. "Node hit in arrival order" is the fraction of a lock's nodes
already cached when it arrives.

| | Locks | Nodes / lock, median | Nodes shared, median (p10–p90) | Releases shared, median | Node hit in arrival order, median | Tiers in order (2 / 3 partial / 3) | Store misses |
| --- | ---: | ---: | --- | ---: | ---: | --- | ---: |
| Rust sample | 60 | 67 | 0.49 (0.25–0.89) | 0.80 | 0.33 | 21 / 34 / 5 | 0.69 |
| npm sample | 40 | 55 | 0.51 (0.00–0.71) | 0.56 | 0.35 | 12 / 19 / 9 | 0.91 |
| Gradle sample (releases only; removed with Gradle) | 20 | 73 | 0.25 (0.08–0.63) | 0.25 | 0.12 | 2 / 17 / 1 | 0.96 |
| 00 corpus Rust / JVM / TS | 18 / 24 / 30 | 88 / 8 / 24 | 0.29 / 0.12 / 0.31 | 0.45 / 0.15 / 0.48 | 0.47 / 0.25 / 0.10 | | |

- Rust sample: lock-only resolution succeeded for 60 of 60 crates (6,896
  units). 3,019 of those units use inferred manifest facts (lib name,
  proc-macro, build script), because their crates were not downloaded.
- npm sample: 7 of 40 locks are workspaces whose root declares no
  dependencies, so 00's roots policy selects nothing.
- Gradle lockfiles record neither edges nor checksums, so a node is just a
  release. The Gradle sample was removed with Gradle (its 20 pins are in git
  history, 2593bbe); Maven projects commit no lockfile to sample.
- Store misses count releases with no facts in the store (12's store over 00's
  producer backfill). They are counted separately from sharing.

**Findings.**

1. **Lock-only establishment is cheap and almost exact.**
   - It costs 0.3–20 ms, roughly 3 orders of magnitude under the 0.1 gate. For
     comparison, 00's context establishment was 0.22 (Rust), 0.56 (JVM) and
     0.13 (TS) of baseline.
   - What it needs is producer-published metadata, not tooling: index rows,
     lib/proc-macro/build-script facts, build-script outputs, direct
     dependency modules, entries, import labels including open specifiers, and
     lib tables.
   - The cost is correctness work in the resolver. Each mismatch found while
     building became a rule:
     - resolver 1 vs 2;
     - build-dependencies count only with a build script;
     - no implicit feature through a platform-filtered optional dependency;
     - Gradle's versionless artifact names;
     - TypeScript 6.0's empty `types` default;
     - the compiler's `@types` fallback;
     - its `libEntries` aliases;
     - node builtins taken over by installed packages.
2. **Build-script outputs are the Rust weak point.**
   - 25% of build-script units miss the 4-profile producer table.
   - 7 hits disagree on OUT_DIR digest, because OUT_DIR is not reproducible.
   - This is 11's condition-class limit, seen from the client.
3. **Manifests are small, verifiable and cheap to assemble.**
   - They are 8–158 KiB, plus name pages fetched on demand.
   - Tier-3 assembly costs at most 0.04 CPU-s per 500 releases (25× under the
     gate), measured on closures of up to 200 instances.
4. **Network round trips, not bytes or CPU, decide the latency gates.**
   - With one round trip after the manifest, a cold query is about RTT +
     1–10 ms.
   - The 20 ms cached-manifest gate is unreachable at any RTT ≥ 20 ms. The
     50 ms tier-3 gate needs RTT ≤ about 20 ms with lazy scope fetches.
   - Suggested change: state latency gates as round trips (cached manifest 1,
     tier 3 2) plus a local budget, or require prefetch/push of hot leaf pages.
     This is a gate-definition question for the owner, not a tuning gap.
5. **Subtree sharing across unrelated real projects is moderate.**
   - About half of a lock's nodes recur in some other lock. Release-level
     sharing is 0.80 for Rust: features and differing subtrees cut it to 0.49.
   - In arrival order, a cache built from earlier locks serves a median of a
     third of a new lock's nodes. Most locks are tier 2 or partial tier 3, so
     tier 3 must stay cheap, and it is.
   - Store coverage, not sharing, dominates on the sample: 69–96% of locked
     releases have no facts in this store.

**Unmeasured.**
- Real network transfer and server-side behavior: the network is modeled only.
- Tier 2 latency: only hit rates are reported.
- Tier-3 assembly at sample scale: 500+ releases were not measured; it is
  linear per release here.
- Rust features beyond host/default in the sample.
- 11's bound facts through the manifest. Instances name 11's shard digests,
  but the manifest binds 12's objects, which carry 00's per-release facts with
  12's captured profile choice. 11's binder is not re-run.
- Signed-root distribution (05).
- Consumer-own build scripts: they are the consumer's code, and none are run
  here.
- Rust `env!` reads.
- Node10 entry profiles.
- npm workspaces; pnpm and yarn lockfiles.
- crates.io-wide or npm-wide sharing.

## JVM rebuild on corpus v3 (2026-11-17): not run

`make build ONLY=jvm` now removes client and truth directories from an earlier
corpus revision; stale `gradle-*` clients made establishment fail
(`KeyError: 'elide-lock.json'`). The JVM tables, clients and manifests were rebuilt
for the 35 Maven/Elide configurations. **`make check` fails:** 1,238 captured
queries reference objects missing from 13's manifests ("scope object not in
manifest"). 12's JVM workload and store (built 16:53/17:00) predate 00's Elide
closure fixes, which changed 10 configurations' closures. Rebuilding 12's workload
runs 00's v2 analysis inside 12's capture (over 10 min, 25 GiB). That rebuild was
stopped to fit the time box, so 13's JVM `run` was not executed.

## Layout

```
config/evaluation-v1.toml   draft contract: gates (plan) and budgets
corpus/lockfiles-v1.toml    pinned real-lockfile sample (60 Rust, 40 npm; the 20 Gradle pins were removed)
rote13/cargo.py             Cargo.lock/Cargo.toml parsing, cfg and semver, resolver 1/2
rote13/rust_inputs.py       Rust tables, clients, ground truth (00)
rote13/jvm.py npm.py        JVM and TypeScript lock-only establishment, tables, truth
rote13/closure.py           closure graphs, subtree node keys (SCC-condensed)
rote13/store12.py           read-only access to 12's paged store
rote13/manifest.py          release and closure manifests, verification, tier-3 assembly
rote13/query.py             cold path through a manifest, network model
rote13/build.py             registry/cache side
rote13/evaluate.py          client side measurements, sharing and tiers
rote13/sample.py            real-lockfile fetch and analysis
rote13/check.py report.py   `make check` data checks; gate and report.md
tests/                      unit tests with hand-computed expectations
build/                      ignored: tables, clients, truth, configs, manifests, sample
results/<utc>-<commit>/     ignored: summary.json, gate.json, report.md, samples.jsonl.zst
```
