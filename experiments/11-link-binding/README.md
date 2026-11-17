# 11 — Link binding: implementation

Implements [BRIEFING.md](BRIEFING.md), experiment 11 of
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md) (sections 2.1, 2.2, 5
and risk 0/1). Contract: [`config/evaluation-v1.toml`](config/evaluation-v1.toml)
(draft, so every report says UNSCORED). The analyzer-consumable interface
proof (plan risk 0) is a separate harness under [`interface/`](interface/).

```sh
mise exec -- make -C experiments run ONLY=11-link-binding   # build, check, run
make build   # producer side: shards, tables, witnesses, pairwise and merge tables
make check   # unit tests against hand-computed expectations (no 00 inputs)
make run     # client side: bind every 00 consumer configuration, then the replay
```

Requirements: uv and Python 3.14 (stdlib only). Round 2 adds a Rust
producer-side extraction to `build` that needs 00's pinned rustup toolchain
(checked by `rote00.toolchain`). It takes about 2 CPU-hours cold (round 3 adds
about 1.2 CPU-hours of slice runs and pairwise tables), is resumable
per (release, target), and `clean` discards it. `build` also runs two pinned
toolchains through mise, without a config of their own: Corretto
`25.0.4.8.1` (`javac`, as pinned by `00-useful-coverage/jvm/mise.toml`) for JVM
pairwise tables, and Node `24.22.1` with 00's npm-installed TypeScript 5.9.3
and 6.0.3 (`00-useful-coverage/ts/{mise.toml,tools}`) for TypeScript merge
tables. Inputs are read-only, from `../00-useful-coverage/{build,jvm/build,ts/build}`
(plus `jvm/corpus/producer/maven-lock.json`); `build` fails naming the 00 make
target if they are missing. No network. Every tool runs with an allowlisted
environment (`PATH`, `USER`, `LOGNAME`, `SHELL`, `TMPDIR`, `TERM`, `LANG`,
`LC_*`; `HOME` under `build/`). `build check run` takes about 3 minutes
(4 workers, niced; about 340 CPU-s, worker peak RSS about 1.5 GiB).

## What runs where

- **Producer side (`build`)** reads only 00's producer-backfill stores: Rust
  producer profiles (release facts, raw rustdoc JSON, run records, the
  registry sources the producer unpacked), JVM producer variants, TypeScript
  producer profiles and manifests. It writes shards and tables to `build/`.
  It also writes each consumer configuration's **client inputs**: what a
  client knows from its lock and its planner, with no facts. Rust: units,
  `--extern` edges, features, target, build-script outputs, env reads. JVM:
  jars by sha256, closure in classpath order, `--release`, multi-release
  selection, sources jar. TypeScript: units, import edges, entry resolution,
  TypeScript version, resolution, lib files.
- **Client side (`run`)** binds each configuration from its client inputs and
  the published shards and tables. It does lookups, string substitution and
  set comparisons only. A Python audit hook is active while binding. Every
  file opened outside `build/<ecosystem>/` and the Python installation is
  counted as a violation, and so is any process launch. The run reports
  binder CPU (`time.process_time`, including shard decompression) per
  configuration.
- **Soundness replay** (after binding, outside the timed region): every
  dependency unit with facts in every 00 consumer configuration is compared,
  per part, with the consumer's own extraction (00's local facts).
  - A bound fact that is missing locally, or has another value, is
    **bound-but-different**.
  - A local fact the binder did not bind is **unbound**, with the binder's
    cause.
  - A part the binder claimed **complete** must have no unbound local fact.
  - Coverage: per fact (bound equal / local), and per unit (every local fact
    bound equal, nothing extra).

## Definitions per ecosystem

### Rust (crates.io)

**Intrinsic shard.** One per release, the union of 00's release-identity facts
over every producer profile (`{default, all} x {aarch64-apple-darwin,
x86_64-unknown-linux-gnu}`). Each distinct value is stored once with the
profiles it occurs in.

**Slot form.** Every `name@version` becomes `name@~<compat>` (major, `0.minor`
or `0.0.patch`), so two semver-incompatible versions of one crate are two
slots. Declaration docs are kept verbatim. rustdoc's `CfgAttrTrace` hygiene
ids are normalized, as in 10. A docs.rs link is slotted to the
`html_root_url` of the release it names, from the producer's raw rustdoc
JSON. When that root is not the release's own, the link stays raw.

**Condition class.** A digest over:

- the release's features, projected onto its **vocabulary**: every `feature =
  "x"` literal in its own library sources and in the sources of every
  dependency that exports macros (`#[macro_export]` or `proc-macro`);
- the target triple;
- build-script cfgs, the OUT_DIR digest and rustc-env;
- env reads, with OUT_DIR's hashed path normalized;
- its own compiler inputs and Cargo env;
- the toolchain.

The binder picks the profile in the consumer's class whose closure differs
least.

**Sandwich mode.** Used when the consumer's projected features lie between
the `default` and `all` profiles of its target, every other class input
equals both, and the release's feature predicates are **monotone** (no
`not(feature)` and no `cfg_if!` over features, in the release and its
macro-exporting dependencies). Only facts equal under both profiles bind. By
monotonicity, a fact equal at both ends is equal in between. Completeness is
never claimed.

**Interface table.** One per (release, profile):

- `iface_items`: per declaration, the first 16 hex characters of the SHA-256
  of canonical JSON (sorted keys, compact, UTF-8) of `{kind, signature, attrs,
  deprecation}`, in slot form, with hygiene ids and attribute spans
  normalized and impl member hashes masked;
- exports in slot form;
- every local impl item from the raw rustdoc JSON, in version-free
  structural form.

`iface_digest` is the digest of the three. The table also records:

- `std_loaded`: whether std is in the crate graph;
- `impl_hash_slots`: the slots whose versions enter 00's impl member hashes.

**Witnesses**, read producer-side from the release's own source at each
reference site:

- `t`, type-dependent: method call or field access after `.`, or a
  type-relative `::` path to an associated item;
- `a`, the site text does not name the target: an alias, or a span shared by
  macro-generated items whose link rustdoc picks by crate-graph order;
- `m`, a primitive page, which moves between core and std;
- `p`, path-resolved.

The shard also records the files that invoke each slot's macros.

**Binder.** For each consumer unit, dependencies first:

1. Select the condition class.
2. Compute the changed crates: closure crates whose release or class differs
   from the producer profile's.
3. Keep as **effective** the changed crates that are not
   interface-equivalent. A crate is equivalent when its consumer-side binding
   is complete and its `iface_digest` equals the producer-side release's
   under the producer build's class. Proc macros never qualify.
4. With no effective change, every fact binds by slot substitution, except:
   - declarations with impl lists, when a slot entering impl hashes changed
     version;
   - `a` sites, when the closure differs;
   - `m` sites, when std-in-graph is not witnessed equal.
5. With an effective change:
   - declarations, exports and unresolved exports are unbound;
   - `t` references are unbound (no receiver types, impls or negative
     entries are recorded: plan risk 1);
   - references in files that invoke a changed crate's macros are unbound;
   - toolchain references are unbound if a changed crate is named like a
     toolchain crate;
   - path references into a changed crate need a **route witness**: the
     target exists in the bound release, and every export there with the
     same leaf name points to it.

### JVM (Maven Central)

**Intrinsic shard.** One per jar (sha256). Declarations, exports and
unresolved exports are stored once, with the multi-release selections they
occur under. References are kept per `--release` variant. A target
`rel:<jar>|sym|kind` becomes `self|...` for the release's own jar, and
`x|<producer coordinates>|sym|kind` otherwise. The defining jar is witness
data, not part of the fact.

**Interface table.** One per (jar, multi-release selection):

- classes, with superclass and interfaces;
- members by simple name, as `[class, key, digest]`, where the digest is the
  first 16 hex of SHA-256 of canonical `{kind, signature, attrs,
  deprecation}`.

**Binder.**

1. Conditions: the consumer's multi-release selection and `--release`, and
   the consumer's sources jar must be the release's own.
2. A **class-to-jar table** is built in classpath order: own jar, then the
   closure.
3. Type targets bind to the first jar that defines the class. Member targets
   additionally require the bound class to declare the member.
4. **Name-family witness.** Javac picks a member from the receiver's static
   type upward, and that type is not recorded. So no jar the consumer has and
   the producer's classpath lacked (by sha256) may declare a member of that
   name in the target's hierarchy (its subtypes in the closure, plus their
   supertypes). The exception is when the producer's version of the same
   artifact declared exactly the same members.
5. `unresolved|` targets bind only when the classpath is byte-identical.

**Pairwise binding tables.** Registry side, keyed (release, `--release`,
dependency jar sha256). The release's references are recomputed by javac
with 00's `RoteIndex` plugin, against the producer classpath with that one
dependency replaced. The table is stored as a delta against the shard. The
binder consults it for sites whose failure it blames on exactly that jar, and
re-checks every witness against the table's classpath.

### TypeScript (npm)

**Intrinsic shard.** One per release, over TypeScript {5.9, 6.0} x
{NodeNext, Bundler}. Condition class: TypeScript version, resolution family
and the release's entry resolution. A consumer import that the producer's
publish-time tree left unresolved (`unresolved_specs`) makes the unit
unbound.

**Targets.**

- A merged target whose non-lib declarations may be globals becomes the
  **ambient slot** `@global:<chain>|<slotted producer target>`.
- Other declarations become `name@*` slots. They bind along the producer's
  recorded edge path (`module:x`, `<env>`) through the consumer's own edges.

**Interface table.** One per (release, profile):

- `iface_items`: a digest per declaration of `{kind, signature, attrs,
  deprecation, links}` with symbolic targets;
- exports, used for the route witness;
- the manifest's entries, import labels and augmentations.

**Global merge tables.** Keyed (TypeScript version, lib files, environment
releases). The environment is every program release whose *published*
manifest declares globals or augments a module. 00's consumer-side `ambient`
field comes from scanning dependency files and is not used.

Each table is built registry side by [`rote11/ts_globals.cjs`](rote11/ts_globals.cjs).
The program holds the lib files (`noLib`, as roots) and the environment
releases only. The table records:

- every global and ambient-module symbol, with members and namespace exports
  to depth 4;
- its merged targets, in 00's `extract.cjs` naming;
- its merged kind.

A chain under which two different symbols render is recorded as ambiguous and
never bound. The release files are read from 00's install trees, which hold
the lockfile-verified tarball bytes.

**Binder.**

- An ambient slot renders the table's merge. Each non-lib declaration of the
  producer's target must be part of that merge; a module-local declaration
  of the same name is not.
- `global::X` exports take the merged kind.
- An ambient module's export of a global is unbound, because its member set
  depends on the merge.
- Dependency targets of a changed release need the route witness.
- Components of a package or module that the consumer's program augments
  differently from the producer's are unbound.

## First complete run (2026-11-16, UNSCORED, dirty tree on `2d6e4bd`; results/20261116T035102Z-2d6e4bda)

| Gate (plan §4/§5) | Rust | JVM | TypeScript |
| --- | ---: | ---: | ---: |
| bound-but-different (0) | **0** | **0** | **0** |
| completeness claims violated (0) | 0 | 0 | 0 |
| dependency units analysed on the client (0; audit violations) | **0** | **0** | **0** |
| declarations, units fully bound (≥ 0.99) | 0.452 | **0.996** | 0.427 |
| exports, units fully bound (≥ 0.99) | 0.469 | **0.996** | 0.860 |
| references bound (≥ 0.95; Rust ≥ 0.90) | 0.427 | **0.956** | 0.842 |
| declarations / exports, facts bound | 0.310 / 0.313 | 0.987 / 0.983 | 0.801 / 0.699 |
| binder CPU per configuration, median (max) | 0.62 s (1.0) | 0.10 s (2.7) | 0.43 s (0.79) |
| configurations, closure units compared | 21, 1,423 | 24, 285 | 30, 824 (+3 set aside) |

JVM passes every gate. Rust and TypeScript are sound and miss coverage. The
draft budget of 2 CPU-s per configuration is exceeded once, by JVM jib-core's
largest configuration (2.7 s). The client opened only published shards and
tables: 1,589 + 400 + 884 files, 0 violations, no processes.

**JVM: 00's classpath-mismatched pairs.**
- 27 consumer units had a producer variant at the same `--release` with
  another classpath. These are 00's 28 pairs; the 28th is the Guava android
  jar, which pairs with the `-jre` sources jar and is unbound here.
- In 00, 21 of these pairs had differing references. After binding, 0 differ,
  and 460,678 of 462,011 references (99.7%) bind.
- Unbound in those pairs: 949 references to classes the consumer's classpath
  does not have, 306 unresolved on the producer's classpath, 75 members the
  bound class does not declare, and 3 member families.

**Unbound, largest causes.**

- Rust, units: 343 of 1,423 have no condition class.
  - 112: feature predicates are non-monotone.
  - 90: features outside the `default..all` range.
  - 80: other inputs differ (OUT_DIR, env reads, build cfgs).
  - 61: no `all` profile was produced for the target.
  - 10: the release was not produced.
- Rust, references, among class-matched units:
  - type-dependent edges into a changed closure: 184k;
  - primitive-page locations: 68k;
  - macro-invoking files: 62k;
  - alias or shared-span sites: 36k;
  - path witnesses: 11k.
- Rust, declarations of class-matched units: 13.5k unbound because a
  dependency's interface changed and is not equivalent.
- Sandwich mode bound only 2 units. Monotonicity fails exactly for the crates
  that need it.
- JVM: the Gradle android Guava unit (sources jar not its own) accounts for
  164k references and 5k declarations. (Corpus revision 1. Gradle was later
  removed by decision; see "Round 4".) The other causes total 3.7k
  references.
- TypeScript:
  - 18 units whose import the producer left unresolved (peer dependencies
    missing from publish-time trees): 80k references and 52k declarations;
  - augmentations differing from the producer's program: 55k references;
  - merge-table misses (chains not reached, ambiguous chains): 12.6k;
  - dependency witnesses: 4.7k;
  - ambient-module exports of globals: 15.7k exports;
  - 7 units with another entry resolution.

**Pairwise binding tables.**

| | Needed by this corpus | Consumer-independent enumeration | Built | Consulted | Build cost | Size |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| JVM | 36 | 520 (release x `--release` x other inventory version) | 36 | 13 | 50 CPU-s (max 3.5 per table) | 73 KiB (deltas) |
| Rust | 837 (release, profile, effective changed crate) | — | 0 | — | — | — |
| TypeScript | ≤ 189 | — | 0 | — | — | — |

The JVM tables bound 13,288 of 16,321 demanded reference sites. 23 of the 36
built tables bound no additional site: those sites still fail a witness
against the table's classpath. Rust and TypeScript
tables are counted but not built. Building them needs re-running
rustdoc/cargo or the TypeScript extractor per (release, dependency class).
That is producer-side work this run did not do. Their facts stay unbound
(Rust 325k references and 14k declarations; TypeScript 6.9k facts).

**Producer side.** Build cost:

| | Shards | CPU | Other tables |
| --- | --- | ---: | --- |
| Rust | 431, 25.9 MiB | 115 CPU-s | |
| JVM | 110, 20.3 MiB | 88 CPU-s, 50 of them javac pairwise | |
| TypeScript | 389, 11.4 MiB | 43 CPU-s | 20 merge tables, 3.4 MiB, 15 CPU-s |

The 20 merge tables cover 30 configurations (plan risk 3). Producer-side
extraction this experiment added:

- javac + RoteIndex re-runs for JVM pairwise tables;
- `ts_globals.cjs` over lib files and environment releases;
- syntactic reads of the producers' own registry sources: Rust feature
  vocabulary, monotonicity, html roots and reference-site syntax.

**Findings.**

1. **Binding by witnesses is sound wherever it was applied.** 6.19M of 8.82M
   local reference occurrences and 1.26M of 1.76M declarations and exports
   were bound, in three ecosystems, with every dependency of every 00
   configuration compared. The final run has 0
   bound-but-different. Earlier development runs failed in instructive ways,
   and each failure became a rule:
   - Rust primitive-page links follow whether std is in the crate graph (a
     crate named `std` in a changed closure).
   - rustdoc links a span shared by macro-generated variants by crate-graph
     order.
   - TypeScript `global::X` export keys carry the merged kind.
   - TypeScript `declare module "http"` merges into `"node:http"`.
   - A file can hold both a module-local and a global declaration of one name.
   - Producer trees miss peer dependencies.
   - TypeScript redirects duplicate installs to empty stubs.
2. **The JVM link step is close to the plan's design.** Symbolic
   owner/name/descriptor targets, a class-to-jar table in classpath order and
   a name-family witness turn 00's rejected references (21 of 28 pairs
   differing) into 99.7% bound, with 0 different. Cheap pairwise tables
   (javac, about 1.4 CPU-s each) close most of the rest.
3. **Rust coverage is limited by conditions, not by binding.**
   - Four producer profiles do not sample consumers' unified feature sets: 24%
     of units have no class (plan risk 2).
   - Inside matched classes, type-dependent references into changed closures
     are the next limit (plan risk 1). 00's facts do not record receiver
     types, impl candidates or negative entries.
   - Whole-interface equivalence fails often (libc, syn, proc-macro2,
     unicode-ident are the most frequent effective changes). Pairwise tables
     keyed on witnessed items, 837 for this corpus, are the next step, as 10
     predicted.
4. **TypeScript globals bind through a small merge-table key space.** 20
   tables serve 30 configurations. The losses come from producer
   publish-time trees (unresolved peers) and from augmentation, not from
   globals as such.

**Unmeasured.**
- Rust pairwise tables and richer producer extraction (receiver types, impl
  candidates, negative entries; per-item cfg predicates beyond monotone
  sandwiches; more feature profiles).
- TypeScript pairwise tables; augmentation applied as link-time edges, not
  only detected.
- JDK platform API tables across `--release` values. Consumers matched a
  producer variant's release, so this was not needed here.
- Build-script outputs: Rust classes take the consumer's recorded build cfgs,
  OUT_DIR digest and rustc-env. A lock-only client would fetch them from a
  BK-keyed build-script table (00 measured its coverage).
- Glob-import ambiguity and doc(hidden) items in Rust interface equivalence.
  JVM on-demand import shadowing.
- Query-level answers, TTR and cold paths (experiments 12–15). Risk 0
  (analyzer-consumable interfaces) is under `interface/`.

## Round 2 (2026-11-16, UNSCORED; results/20261116T051508Z-7be99596)

Every change is producer-side or a published table: the client still only
loads shards and tables (audit: 0 violations, no processes).

| Gate | Rust before → after | TypeScript before → after | JVM (unchanged) |
| --- | ---: | ---: | ---: |
| bound-but-different (0) | 0 → **0** | 0 → **0** | 0 |
| declarations, units fully bound (≥ 0.99) | 0.452 → 0.537 | 0.427 → 0.427 | 0.996 |
| exports, units fully bound (≥ 0.99) | 0.469 → 0.554 | 0.860 → 0.860 | 0.996 |
| references bound (≥ 0.90 Rust, ≥ 0.95) | 0.427 → **0.622** | 0.842 → **0.893** | 0.956 |
| declarations / exports, facts bound | 0.310 / 0.313 → 0.632 / 0.664 | unchanged | |
| binder CPU per configuration, median (max) | 0.62 (1.0) → **1.61 (2.45) s** | 0.43 (0.79) → 0.45 (0.85) s | 0.10 (2.7) s |

Neither Rust nor TypeScript reaches the gates. The Rust binder now exceeds the
draft budget of 2 CPU-s per configuration in its largest configurations
(shards with ~7,600 profiles are larger to load).

### What changed

**Rust 1 — feature classes ([`rote11/rust_produce.py`](rote11/rust_produce.py)).**
- *Extraction.* For every inventory release with observable features (rust.vocabulary
  ∩ declared features) and both targets, the producer documents R again under
  `none` (no default features), `default+f` and `none+f` for each single
  feature f.
  - Inputs: 00's publish-time `all` lockfile (pruned by cargo; a kept version
    outside it fails the profile) and 00's wrappers and `extract_run_dir`,
    imported read-only, so the facts have 00's exact form.
  - `CARGO_HOME` is ours, with symlinks to 00's index, crate cache and
    unpacked sources (no crate was unpacked). The target directory is shared
    per (release, target).
  - Result: 6,012 profiles produced, 1,118 failed (838 `cargo doc` failures,
    mostly target-specific crates; 280 releases without an `all` lockfile in
    00's plan). 474 features were left out: releases with more than 40
    observable features (`objc2-foundation`, 182), or feature names that
    differ only in case.
  - Cost: **7,215 CPU-s of cargo** (2.0 CPU-hours; about 22 min wall on 5
    workers × `-j 2`). Shard build 635 CPU-s. Shards 25.9 → 35.8 MiB.
- *Binding.*
  - An exact class match now also finds `none` and single-feature profiles:
    1,068 → 1,249 units.
  - Otherwise **delta composition**: base (`default`, else `none`) plus one
    delta per extra feature. Per fact, the base value is kept unless deltas
    change it; one distinct changed value is taken; several are an
    interaction and stay unbound.
  - The producer verifies the composition per (release, target, base) by
    composing every delta and comparing every asserted fact with `all`. 38
    units were refused because that check failed, and 14 because no `all`
    profile exists.
  - 15 units bind by composition. Feature monotonicity is no longer assumed.
  - Remaining class failures: 40 units whose features are not a superset of
    either base, 57 with build-script outputs or env reads that differ
    (features change OUT_DIR contents), 10 releases not produced.
- *Not done:* storing each item once with a cfg(feature) predicate read from
  source. Composition stores each distinct value once per profile set
  instead. Feature interactions beyond what `all` exposes are not seen; the
  replay found none.

**Rust 2 — type-dependent references.** No receiver-type extraction was built
(no rustc driver, no rust-analyzer run). This is still the largest gap after
conditions. In its place, a sound narrowing:
- Each profile now publishes the slots its facts name (`mentions`,
  `mentions_iface`).
- A changed crate can only add a method or field candidate (orphan rule) if
  it is reachable from what R names, through the public interfaces of the
  crates R names, transitively.
- Unreachable effective changes no longer unbind type-dependent edges.
- Type-dependent losses: 184k → 159k references. That figure is on far more
  bound units, so the share fell further. Witness size is still unmeasured.

**Rust 3 — cheap fixes.**
- *Primitive pages: 68k → 10.7k.* `std` is witnessed in the consumer's crate
  graph from the bound dependencies' published `std_loaded` flags.
- *Shared-span sites* (a new soundness rule).
  - Delta extraction exposed rustdoc's graph-order choice between a
    macro-generated item and its nested member pages
    (`SigmaskHow/variant.SIG_UNBLOCK.html`): 14 bound-but-different in an
    intermediate run.
  - Items whose span another item shares (raw rustdoc JSON), and items seen
    with nested pages, now make their sites class `a`.
  - That moves those sites to unbound when the closure differs (110k, up from
    36k).
- *Macro-invoking files (67k):* unchanged.

**TypeScript 4 — augmentation edges at link time.**
- Each augmenting release publishes `aug_decls`: the chains it declares inside
  `declare module "m"`.
- For references only, the binder:
  - adds the consumer program's augmenting declarations to merged targets;
  - drops the producer program's augmenters that this program lacks;
  - for package specifiers, places the edge through the package's published
    entry file. A matching chain in another file, a `src:` range, and an
    `"http"`-vs-`"node:http"` cross-spelling stay unbound.
- Declarations and exports keep the old rule: augmentation changes export
  kinds and links, and binding them gave bound-but-different.
- Result: augmentation loss 55k → 4.0k references. TS references
  0.842 → 0.893.
- *Peer dependencies (80k references, 18 units):* not done. It needs 00's TS
  producer re-run with the peer installed, and 00's `rotets` producer writes
  into 00's build tree. Merge-table misses (12.6k) are unchanged.

**5 — Rust and TypeScript pairwise binding tables: not built.**
- Rust now needs 1,084 tables (release, profile, effective changed crate),
  waiting on 251k references and 38k declarations and exports.
- TypeScript needs at most 189 tables (6.9k facts).
- Both need extraction with one dependency swapped, which this round did not
  do. The JVM tables (36 built) are unchanged.

### Remaining Rust losses, largest first

- 436k references: composition not verified;
- 424k: features not a superset of a base;
- 216k: other inputs differ;
- 159k: type-dependent;
- 110k: alias or shared span;
- 67k: macro-invoking files;
- 60k: no `all` profile;
- 23k: release not produced.

## Round 3 (2026-11-16, UNSCORED; results/20261116T074325Z-b65a8604)

Producer-side work and published tables only. The client still opens only
files under `build/<ecosystem>/` and launches no process (audit: 0
violations).

| Gate | Rust round 2 → 3 | TypeScript round 2 → 3 | JVM |
| --- | ---: | ---: | ---: |
| bound-but-different (0) | 0 → **0** | 0 → **0** | 0 |
| declarations, units fully bound (≥ 0.99) | 0.537 → 0.693 | 0.427 → 0.830 | 0.996 |
| exports, units fully bound (≥ 0.99) | 0.554 → 0.715 | 0.860 → 0.933 | 0.996 |
| references bound (≥ 0.90 Rust, ≥ 0.95) | 0.622 → 0.651 | 0.893 → **0.995** | 0.956 |
| declarations / exports, facts bound | 0.632 / 0.664 → 0.669 / 0.696 | 0.801 / 0.699 → 0.995 / 0.994 | |
| binder CPU per configuration, median (max) | 1.61 (2.45) → **0.88 (1.47) s** | 0.45 (0.85) → 0.39 (0.72) s | 0.09 (2.4) s |

TypeScript passes the reference gate. Rust stays below every coverage gate:
1.1M of its 1.4M unbound references are in units whose condition class was
never produced (features outside the produced profiles, other build-script
inputs). Round 3 did not attack those (item 5 below).

Rust attribution (client-side ablations over the same published data, refs /
declaration units): round 3's shared rules alone 0.618 / 0.537; plus
interface slices 0.629 / 0.599; plus pairwise tables 0.651 / 0.693.

### Rust 1 — interface slices: reached-item witnesses ([`rote11/rust_graph.py`](rote11/rust_graph.py), [`rote11/rust_slices.py`](rote11/rust_slices.py))

The witness for type-dependent references (plan risk 1). It is cheaper than
extracting receiver types:
- **Interface graph** per (release, profile), from the release's own raw
  rustdoc JSON. It has one node per documented item, with a digest of its
  version-free content. Every nested item is expanded in place: fields,
  variants and trait items, plus **every impl of a type or trait** (inherent,
  trait, blanket and synthetic auto-trait) with its members.
  - A `macro_rules!` node digests its definition's source text, since rustdoc
    elides bodies. It also has edges to the `$crate::` paths the definition
    names.
  - A module node digests its visible names: the negative entries for glob
    imports.
  - Attribute spans are normalized.
  - Edges are the items a node's content names.
  - Published as `build/rust/graphs/<release>.json.zst`, node digests per
    profile.
- **Slice** per (R, profile). The producer documents R's whole dependency
  closure as rustdoc JSON with the profile's manifest, lockfile, features and
  target (`cargo doc` without `--no-deps`). It then closes everything R names
  over those graphs:
  - reference targets;
  - items in declarations and exports;
  - external ids and re-exports in R's raw JSON;
  - `use` paths and glob imports in R's library sources, resolved through the
    module tables (`scan_uses`);
  - `#[macro_use]` crates.

  Per dependency, the slice publishes the reached keys and a digest of their
  node digests. A crate becomes **unwitnessed**, together with its
  dependencies, when a start item or a reached edge names something its graph
  does not document: a hidden item, a `$crate::__private` path, or a crate
  without a graph.
- **Binder.** A changed dependency D stops counting as an effective change when
  either:
  - R's slice does not reach D (orphan rule); or
  - the node digests of the slice's keys in the consumer's bound D equal the
    producer's.

  Equal digests imply an equal closure, because each digest covers the node's
  outgoing edges. Method and trait candidates for a type are in the type's or
  the trait's node. Proc macros never qualify.

  With no effective change left, everything binds, type-dependent sites
  included.
- **Toolchain-crate witness** (a new rule; it was recorded after a failure).
  The first replay with slices gave **18 bound-but-different declarations**
  (csv-core): the consumer's memchr loaded `alloc`, so alloc's blanket impls
  joined csv-core's impl lists. Every dropped change now also needs the
  toolchain crates in R's graph witnessed equal. The check is the union of
  `sysroot` over the consumer's bound dependencies that R links. It walks
  `--extern` edges and does not descend into proc macros. That union must
  equal the producer's set, or match it once R's own loads are added. R's own
  loads have a lower bound: the producer's set minus what the producer-side
  dependencies load (`deps_sysroot`, from the slice run). This rule refuses
  653 drops, the largest witness outcome.
- **Measured.**
  - 921 slice runs (277 base profiles, the rest pairwise tables): 2,957 CPU-s,
    about 3.2 s each.
  - Witness size per (R, dependency): median 7 keys, p95 60, max 618. The
    published slices total 149 KiB.
  - Self-check: 1,342 dependency slices recomputed from the dependency
    release's own graph under the same class; 24 differ, which only makes the
    witness fail.
  - Outcomes in the replay: 250 not reached, 147 witnessed equal, 54 slices
    differ, 69 unwitnessed, 653 refused by the toolchain-crate check.
- **Round 2 bug fixed.** Round 2's `mentions` read each reference's witness
  class character as part of the slot (`pmemchr@~2`). `_reach` therefore
  ignored every slot R named only in references, and bound type-dependent
  edges through changed dependencies R uses directly. The replay found no
  difference. When no slice exists, `_reach` now reads the slots correctly.

### Rust 2 — pairwise binding tables ([`rote11/rust_pairwise.py`](rote11/rust_pairwise.py))

- **Building a table.**
  - R's profile is documented again with D pinned to the consumer's version
    (`cargo update --precise` on the profile's lockfile; offline).
  - Facts come from 00's wrappers and `extract_run_dir`, so they have 00's
    exact form.
  - The table is published as one more profile of R's class,
    `pw~<D>@<v>~<profile>`, with its own slice.
- **Binding.** No new rule is needed. The profile choice ranks candidates by
  the changes left after witnesses, so a table is chosen when it removes one.
  Demands are grouped by D's **witness class**: the digest over the
  producer's slice keys for D.
- **Measured.**
  - The final demand pass asks for 365 tables (365 versions: witness classes
    did not collapse versions here).
  - 810 tables are published: three development passes each built what their
    binding demanded, and every table is consumer-independent. 28 failed: 27
    with `--precise` unsatisfiable, 1 extraction error.
  - 1,242 CPU-s, about 1.5 CPU-s per table. 148 MiB of raw extraction
    outputs, but only 0.07 MiB added to the published shards: a table
    profile's values almost all join existing profile sets.
  - 290 units bind through a table.
  - Not demanded: 192 changes where the dependency is absent on one side, 83
    where the release is the same but the class differs (features; a version
    swap cannot express them), 11 proc macros.
  - 128 units still have two or more effective changes after witnesses.
    Single-swap tables cannot close those; 585 (release, profile, dependency)
    triples remain, holding 232k references and 21k declarations and exports.
- **Development failure, recorded.** The first table build gave **966
  bound-but-different references** with `unproduced:<artifact>` targets. Each
  table run had its own invocation log, so dependencies an earlier table run
  had compiled in the shared target directory were never attributed.
  - Invocation logs are now shared per (release, target), as in round 2.
  - A table whose facts contain an unattributed artifact is rejected.
  - All tables were rebuilt.

### Rust 3 — macro expansion provenance

- Each shard records, per file, the crate that **defines** every macro the
  file invokes (`macro_prov`, from R's raw JSON paths). A derive re-exported
  by a runtime crate is defined by its proc-macro crate. Each profile also
  records a digest of each proc-macro dependency's own closure
  (`proc_closures`).
- A file's sites bind unless one of these holds:
  - a defining crate is an effective change after witnesses (a `macro_rules!`
    node's slice covers its text and `$crate::` paths);
  - a proc macro's release, class or own closure differs (e.g. another `syn`
    under the same serde_derive).
- The second condition is stricter than round 2, which never looked at proc
  macros whose pages a runtime crate owns. Losses: 67k → 81k references.
- **Alias sites** (`a`) now bind like path sites. Only **shared-span** sites
  (`s`, macro-generated families) keep the closure-differs rule: 110k → 40k
  unbound.

### Rust 5 — shard size and binder CPU

Each distinct profile set is stored once (`pidsets`) and values reference it
by index (`intern_profile_sets`, `load_shard`). Compressed shards go from
35.8 to 32.6 MiB, because zstd already absorbed most of the repetition. The
gain is in parsing: decompressed shards no longer repeat profile names per
value. Binder CPU falls from 1.61 (2.45) to 0.88 (1.47) s, back under the
2 s budget. That figure is end to end and includes the witness work added.

Not done: `cfg(feature)` predicates read from source. The 1.1M references
whose condition class was never produced are unchanged.

### TypeScript round 3 (subagent; results/20261116T060007Z-b65a8604, re-run in the final run)

- **Unresolved imports were mostly not peers.** 12 of the 18 units import
  `"buffer"`, which the consumer's hoisted `buffer@6.0.3` file-resolves.
  TypeScript checks for an exact ambient module before file resolution, so a
  shard publishes `ambient_exact`. The binder binds the unit when the
  consumer's merge table also has an exact ambient module `"buffer"`.
- **Peer slots** ([`rote11/ts_produce.py`](rote11/ts_produce.py)).
  - Some imports are left unresolved by the publish-time tree, for example
    `@octokit/types` in `@octokit/auth-token`. For those, the registry runs
    00's extractor (read-only) again with each held release of that package
    installed: 6 variants, 31 CPU-s.
  - Each variant becomes a profile `<pid>+peer-<P@v>` that records P's
    interface class (entries and declaration/export digests).
  - The client binds the slot through its own edge and requires an equal
    class.
- **Declaration index** ([`rote11/ts_decls.cjs`](rote11/ts_decls.cjs), in each
  merge table).
  - Most misses had no global access path: locals of `export =` modules
    (`"events".EventEmitter`), and module-local names in files that also
    declare globals.
  - The index records TypeScript's merged symbol for every declaration in the
    table's program.
  - A target with a lib or `declare global` declaration is provably global, so
    it takes the consumer's merge. "Global chain absent" fell from about 29k
    facts to 0.
- **Ambient-module exports** bind when all of these hold:
  - the module's declarers match the producer's;
  - nothing under the module is unresolved or re-exported;
  - no walked namespace merged differently.

  Unbound: 15.7k → 504.
- **Augmentation, declarations and exports.**
  - Declarations use the reference rules.
  - Augmented declarations take the index's merge, but only from an
    augmentation of their own module. Through a re-export, TypeScript merges
    into a clone that 00's extractor sees from some sites only. That gave
    400 bound-but-different facts in an intermediate run.
  - Exports bind only when no augmentation touches the target.
- **Pairwise tables.** R is re-extracted with the dependency swapped: 63
  tables, 325 CPU-s, out of 1,409 in the consumer-independent enumeration.
  Declaration units 0.67 → 0.83.
- **Cost.** 356 CPU-s of one-time, resumable extraction (`build/ts/produce/`).
  Shards +37 KB, merge tables +29 KB.
- **Left unbound.**
  - 7 units with another entry resolution.
  - Augmentations through re-exports (about 1.1k facts).
  - Ambient-module exports with unknown declarers or namespaces merged
    differently (504).
  - `moment-timezone`'s augmentation of `moment` (about 400).
  - Units with two changed dependencies (330 facts).

### Remaining Rust losses, largest first (references)

- 436k: composition not verified;
- 424k: features not a superset of a base;
- 216k: other inputs differ;
- 104k: type-dependent, with an effective change left after witnesses and
  tables;
- 81k: macro expansion provenance;
- 60k: no `all` profile;
- 40k: shared span;
- 23k: release not produced;
- 8.6k: primitive page;
- 6.6k: path witness.

Producer cost of the Rust build: 5,257 CPU-s, 26 min wall, with round 2's
cargo work cached. Cold, it adds about 4,200 CPU-s (slices plus tables) to
round 2's 7,850.

## Kotlin round (2026-11-16, UNSCORED; results/20261116T202246Z-ac6d84a9, JVM only)

00's JVM producer now indexes Kotlin sources with kotlinc (K2) and the
`RoteKotlinIndex` plugin, so Kotlin-only dependency units carry references
(before: `references: null`). The binder changes are in
[`rote11/jvm_kotlin.py`](rote11/jvm_kotlin.py), hooked into `jvm.py` at four
points:

- **Interface tables** add Kotlin classifiers (`kotlin_class`,
  `kotlin_typealias`, with supertypes from the Kotlin signature) and the **JVM
  binary names of Kotlin classes** (00's new `jvm_names`: what javac names when
  Java code uses a Kotlin class, each mapped to the Kotlin declaration it
  implements).
- **Package-level Kotlin members** (`kotlin:<package>#f(...)`) bind to the
  first jar in classpath order that declares that exact member: a package can
  span jars, a class cannot.
- **Class literals** (`X#class`, javac's pseudo-field) bind with their class.
- **Kotlin name witness.** Kotlin resolution also sees extensions from
  imported packages, implicit receivers and Java synthetic properties, none of
  which the receiver-hierarchy family witness covers. For a site in a `.kt`
  file, no jar the consumer has and the producer lacked may declare any class
  or callable with the target's simple name (or its `get`/`set`/`is` spelling)
  unless the producer's version of that artifact declared the same ones.
- **Pairwise tables** re-run kotlinc with 00's plugin and pinned compiler for
  releases with Kotlin sources (before, javac only; Kotlin-only releases
  failed).

| Dependency language | Units | Refs fully bound (units) | Local references | Bound equal | **Bound but different** | Fact coverage | Main unbound cause |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Java | 177 | 163 / 177 | 3,658,679 | 3,494,218 | **0** | 0.955 | Guava android sources jar (164,150) |
| Kotlin | 58 | 39 / 58 | 572,965 | 570,088 | **0** | **0.995** | unresolved on producer classpath (2,059); Kotlin name witness (814) |
| mixed (kotlin-stdlib, kotlin-reflect, moshi) | 21 | 15 / 21 | 1,684,378 | 1,680,903 | **0** | 0.998 | unresolved on producer classpath (3,421) |
| Kotlin Multiplatform root jars | 11 | – | 0 (not JVM units) | – | – | – | – |

All JVM gates pass: 0 bound-but-different, 0 violated completeness claims, 0
audit violations, declarations/exports unit coverage 0.996, references 0.971
(5,745,209 of 5,916,022). Declarations of Kotlin units: 33,694 of 33,694 bound.

- **The witness was the Kotlin limit until pairwise tables.** Without Kotlin
  pairwise tables (development run `20261116T194253Z`), the name witness left
  68,044 Kotlin references unbound (0.878): Gradle consumers resolve other
  kotlin-stdlib and kotlinx versions than the producer's POM closure, and the
  witness refuses any name whose declaration set changed. With kotlinc pairwise
  tables (56 built, 48 consulted, 85,192 of 86,103 demanded sites bound) it is
  814. No pairwise table produced a different binding.
- **Cost.** 56 pairwise tables (Java and Kotlin) took 325 CPU-s on the
  producer side, about 6 CPU-s per Kotlin table (kotlinc start and analysis);
  the JVM shard build is 406 CPU-s in total. Binder CPU per configuration:
  median 0.84 s, max 3.3 s (jib-core; over the 2 CPU-s budget, as before).
- 58 consumer units had a producer variant with another classpath; none differ
  after binding (1,170,502 of 1,176,846 references bound).

## Corpus revision 3 (Maven/Elide; 2026-11-17, UNSCORED; results/20261117T005423Z-c6b646b7, JVM only)

First run on the merged code: 00's corpus revision 3 (13 projects, 35
Maven/Elide configurations, 243 producer releases), linkage-v1, Kotlin binder.

- **Merge fix.** `build_pairwise` crashed on a table blamed on
  `ktor-client-okhttp-jvm`, a consumer's own component reached through
  linkage, which has no producer facts. Such demands are now skipped (no table;
  the site stays unbound).
- **Stale inputs.** `build/` was not cleaned, so `build/jvm/clients` still held
  16 Gradle-era client files; `run` failed on them until they were removed.
  The pairwise demand of this build (191 tables) was computed with them
  present; it builds extra tables but cannot change a binding.

| Language | Local references | Bound equal | Bound but different | Fact coverage | Declarations different |
| --- | ---: | ---: | ---: | ---: | ---: |
| Java | 10,195,693 | 10,137,484 | 1,185 | 0.994 | 575 of 642,382 |
| Kotlin | 665,247 | 511,961 | 0 | 0.770 | 0 of 40,545 |
| mixed | 3,689,454 | 3,521,998 | 0 | 0.955 | 68 of 237,819 |
| all | 14,550,394 | 14,171,443 | 1,185 | 0.974 | 643 of 931,108 |

- **Java bound-but-different (1,185 references, 575 declarations)**: the report's examples are
  `jackson-datatype-jsr310` (jib-core, springdoc) and
  `springdoc-openapi-starter-common`: the local fact is `unresolved|PERIOD`
  where the producer resolved the field, and doclet declarations that differ
  with optional classpath entries (OPEN-QUESTIONS, JVM hardening item 4).
  Cause not yet isolated.
- **Kotlin references fell from 0.995 to 0.770.** 97,497 sites are unbound by
  the Kotlin name witness ("Kotlin name changed in a jar the producer did not
  have") and 53,078 by file taint. Revision 3's consumers resolve other
  kotlin-stdlib / kotlinx versions than the producers' POM closures; only 50 of
  191 demanded pairwise tables were consulted. Still 0 different.
- **Code-free KMP roots:** 24 `kotlin-metadata-root` units carry no
  references; linkage forwards them to the `-jvm` units. The effect of linkage
  on KMP consumers' coverage was not separated in this run.
- Binder CPU per configuration: median 1.28 s, max 6.0 s (springdoc); client
  file opens 1,058, audit violations 0. Producer side: 243 shards, 63.5 MiB,
  1,448 CPU-s; pairwise tables 4,718 CPU-s.

## Corpus revision 3, soundness fix (2026-11-17, UNSCORED; results/20261117T011619Z-f06551ef, JVM only)

Diagnosis of the 1,828 bound-but-different facts in 20261117T005423Z-c6b646b7,
from that run's units and the binder's own tables (no producer rerun). All of
them have one of two causes, both a difference between the producer's
classpath for a release (its POM closure) and the consumer's unit closure:

| Cause | Units (configs x release) | Declarations | References |
| --- | ---: | ---: | ---: |
| Producer jar absent on the consumer: `jackson-datatype-jsr310`'s consumer closure (jib-core, springdoc, swagger-parser) lacks `jackson-core` and `jackson-databind`, which its producer classpath had. Javadoc cannot resolve `SimpleModule` and friends, so the local declarations have no span; javac cannot attribute `JSR310Module.java`, so the local references are `unresolved|...`. The binder's family witness looked only at jars the consumer had and the producer did not. | 5 | 575 | 1,185 |
| Consumer jar absent on the producer: `springdoc-openapi-starter-common`'s producer classpath lacks `spring-web`/`spring-webmvc` (optional there); the consumer has them, so javadoc documents members naming `HandlerMethod` (and their overloads) that the producer left undocumented. | 2 | 68 | 0 |

00's analysis of the same producer store (00/jvm results/20261117T005511Z-c6b646b7)
independently finds exactly these 7 unit × configuration pairs as declaration
failures under its claimed `interface` rule (span 643, docs 97 fields);
its exact-rule references are 468/468 equal.

Fixes (commit f06551e):

- **Declarations joined with javadoc** (Java sources, condition `mr@N`) bind
  only when the classpath is byte-identical, or when every type the
  declaration names (path parameters, descriptor and generic signature, so
  return and throws types too), the supertypes and outer classes of its class,
  and the same for every overload of the same name, resolve on the consumer
  closure exactly when they resolved on the producer classpath. A type next to
  a jar without an interface table is undetermined, so the declaration does not
  bind. Overloads matter: `SecurityService#getSecurityRequirements(SecurityRequirement[])`
  was undocumented on the producer because its sibling names `HandlerMethod`.
- **References**: a producer classpath jar with no jar of the same
  group:artifact on the consumer closure makes every site of a file unbound
  when the file reaches it (a target in that jar, an `unresolved` target, or a
  class whose supertypes reach that jar's classes).

| Language | Bound but different (refs / decls) before | after | Reference coverage before | after | Declarations bound before | after |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Java | 1,185 / 575 | 0 / 0 | 0.994 | 0.986 | 641,807 | 636,991 of 642,382 |
| Kotlin | 0 / 0 | 0 / 0 | 0.770 | 0.770 | 40,545 | 30,615 of 40,545 |
| mixed | 0 / 68 | 0 / 0 | 0.955 | 0.950 | 237,751 | 237,445 of 237,819 |
| all | 1,185 / 643 | 0 / 0 | 0.974 | 0.967 | 930,465 | 915,413 of 931,108 |

Exports lose 28,228 (673,384 to 645,156) and declaration unit coverage falls
from 99.0% to 90.9%. In the units inspected the cause is a producer classpath
jar with no interface table (e.g. `httpcore:4.4.13` on `httpclient`'s producer classpath is not a
produced release), which leaves every type it might hold undetermined (the split between this
and real resolution differences was not counted). A producer-side class list for every classpath jar, not only inventory releases,
would win most of this back.

**Kotlin coverage (0.770), diagnosed, not fixed.** Counting each Kotlin site
the name witness rejects by the first jar it blames (159,070 rejections with
the pairwise tables off; 97,497 sites stay unbound after the tables):

| Blamed jar | Reason | Sites |
| --- | --- | ---: |
| `io.ktor:ktor-client-okhttp-jvm` | consumer's own project jar (kind `private`, no facts) is in the closure of its own dependencies (ktor-client-core, ktor-http, ktor-io, ... in the ktor-client-okhttp configurations), so the witness has no table for it | 72,548 |
| `kotlin-stdlib` | the producer's kotlin-stdlib version is not a produced release (no table) | 42,676 |
| `kotlin-stdlib` | same names declared differently in the consumer's version (`<init>`, `compareTo`, `String`, `plus`) | 18,663 |
| `okhttp-jvm`, `okio-jvm`, `ktor-client-core-jvm` | the producer classpath has no jar of that artifact | 23,690 |
| `org.jetbrains:annotations` | names differ | 1,484 |

The dominant cause (46%) is a 00 closure defect: Maven/Elide closures put a
configuration's root artifact on the classpath of its own dependencies (the
same shape put `springdoc-openapi-starter-webmvc-api` in
`springdoc-openapi-starter-common`'s closure). The next (27%) is a producer
classpath jar without a table, as for declarations above. Pairwise tables
cannot help either: a table needs producer facts for the blamed jar. 48 of
185 demanded tables were consulted in this run.

## Corpus revision 3, closure fixes and classpath tables (2026-11-17, UNSCORED; results/20261117T014815Z-26dc2c1c, JVM only)

Same producer store as f06551ef plus two changes upstream in 00/jvm (commits
`13e5cab`, `26dc2c1`; 00/jvm README, "Elide closure fixes and producer
classpath tables"):

- **Consumer closures.** Elide POM edges now inherit parent `<dependencies>`
  and read POMs Elide lacks from Maven's repository, and the no-POM fallback
  never puts the configuration's root in a dependency's closure. This removes
  `ktor-client-okhttp-jvm` (the consumer's own jar) from ktor's dependency
  closures and gives `jackson-datatype-jsr310` its jackson-core/databind. 10
  Elide configurations were re-extracted (local truth changed for their
  affected units).
- **Producer classpath tables.** 00's producer publishes ClassFacts class and
  member lists for the 22 producer classpath jars that are not produced
  releases (httpcore 4.4.13, kotlin-stdlib 1.9.10 to 2.3.20, guava -android,
  ...; 9.9 CPU s, 0.9 MB zst). `build` turns them into interface-only shards
  (`table_only`); the binder uses them for the javadoc-join check, the family
  and Kotlin name witnesses and removed-jar class lists, and never binds a unit
  from them ("release not produced").

| Language | Reference coverage before | after | Declarations bound before | after | Bound but different (refs / decls) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Java | 0.986 | 0.996 | 636,991 / 642,382 | 642,382 / 642,382 | 0 / 0 |
| Kotlin | 0.770 | 0.946 | 30,615 / 40,545 | 40,545 / 40,545 | 0 / 0 |
| mixed | 0.950 | 0.953 | 237,445 / 237,819 | 237,819 / 237,819 | 0 / 0 |
| all | 0.967 | 0.983 | 915,413 / 931,108 | 931,108 / 931,108 | 0 / 0 |

Declaration unit coverage 0.909 to 1.000 and exports 645,156 to 673,384 of
673,384 (unit coverage 0.901 to 1.000): the JVM gates pass (unscored). Client
bind CPU median 1.25 s (1.26 before). Kotlin's "name changed in a jar the
producer did not have" falls from 97,003 to 1,536 sites. Remaining reference
unbinding (249,068 sites): file taint 128,654; unresolved on the producer's
classpath with a different classpath 60,526; producer classpath jar absent from
the consumer closure 57,068 (mostly mixed units); 2,820 other.

## Published tables (for reuse, e.g. by `interface/`)

| File | Content |
| --- | --- |
| `build/rust/shards/<name@version>.json.zst` | `profiles.<pid>`: `class`, `class_record`, `closure` (slot → [release, class, proc_macro, crate]), `iface_items` (decl key → digest), `iface_digest`, `impl_hash_slots`, `std_loaded`; facts per part as `{identity: [[slot-form value, [pids]]]}`; `references` per site with the witness class as the first character of each target (round 3: `s` shared span, `a` alias); values' profile sets as indexes into `pidsets` (round 3); `macro_files`; `vocabulary`, `monotone`, `html_root` |
| `build/rust/tables/releases.json.zst` | per release on disk: feature vocabulary and `html_root_url` |
| `build/jvm/shards/<jar sha256>.json.zst` | `variants` (`--release` → mr, refs, classpath), `iface.<mr>` (`classes`, `members`), facts as above keyed by mr or `--release`; `table_only` shards (no facts) for producer classpath jars that are not produced releases |
| `build/jvm/tables/jars.json.zst`, `build/jvm/pairwise/<R>-r<N>-<D>.json.zst` | sha256 → coordinates; pairwise deltas (`delta`, `removed`, `classpath`) |
| `build/ts/shards/<name, / as %2f>@<version>.json.zst` | `profiles.<pid>`: entries, labels, bindings, augmentations, `iface_items`; facts with `@global:` ambient slots and `name@*` slots |
| `build/ts/merge/<key>.json.zst` | `{key, table: {chain: [merged targets, merged kind] or null}}` |
| `build/rust/graphs/<release>.json.zst` | round 3: interface-graph node digests per profile (`pids`, `nodes`) |
| `build/rust/slices/<release>.json.zst` | round 3: per profile `crates` {crate: [digest, keys]}, `unwitnessed`, `deps_sysroot`, `releases`, cost |
| `build/rust/pairwise/facts/<release>/pw~<D>@<v>~<profile>/` | round 3: pairwise table extraction (published as shard profiles) |
| `build/<eco>/clients/<project>__<config>.json.zst` | client inputs per configuration (no facts) |

## Layout

```
config/evaluation-v1.toml  draft contract: plan gate, budgets
rote11/common.py           locations, canonical digests, storage, client audit, comparison
rote11/rust.py jvm.py ts.py shards, condition classes, interface tables, witnesses, binder,
                           replay adapters (JVM: pairwise tables via javac + RoteIndex)
rote11/jvm_kotlin.py       Kotlin: classifiers and JVM names in tables, package members, name
                           witness, kotlinc pairwise tables, results by language
rote11/ts_globals.cjs      TypeScript global merge table builder (registry side)
rote11/rust_graph.py       round 3: Rust interface graphs, module resolution, use scan, slices
rote11/rust_slices.py      round 3: dependency-closure documenting runs, slices (registry side)
rote11/rust_pairwise.py    round 3: Rust pairwise binding tables (registry side)
rote11/ts_produce.py ts_decls.cjs  round 3: TS peer variants, pairwise tables, declaration index
rote11/worker.py           per-configuration bind (audited) and replay
rote11/report.py           aggregation, gate, report.md
tests/                     `make check`: hand-computed expectations
interface/                 risk-0 proof (separate harness; not touched by these targets)
results/<utc>-<commit>/    ignored: summary.json, report.md, units.json.zst
```
