# 10 — Context factoring: implementation

Implements [BRIEFING.md](BRIEFING.md), experiment 10 of
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md) section 5. It is an
analysis of experiment 00's stored facts. Nothing is extracted, built or
downloaded. Contract: [`config/evaluation-v1.toml`](config/evaluation-v1.toml)
(draft, so every report says UNSCORED).

```sh
mise exec -- make -C experiments run ONLY=10-context-factoring   # build, check, run
make build    # check that 00's facts exist (Rust, JVM, TS); names the make to run if not
make check    # unit tests against hand-computed expectations (no 00 inputs)
make run      # offline, niced; WORKERS=4 by default, ONLY=rust,jvm,ts
```

Requirements: uv and Python 3.14 (stdlib only, `compression.zstd`). Inputs are
read-only, from `../00-useful-coverage/build/`, `../00-useful-coverage/jvm/build/`
and `../00-useful-coverage/ts/build/` (plus `jvm/corpus/producer/maven-lock.json`,
which names producer closure jars by sha256). They come from
`make -C experiments/00-useful-coverage build run`. A full `run` takes about
1 minute (4 workers, about 240 CPU-s, worker peak RSS about 1.4 GiB).

## Contexts and releases

| Ecosystem | Context | Release | Facts compared |
| --- | --- | --- | --- |
| Rust | a documented registry unit in a consumer configuration (`build/facts/<p>/<c>/units.json`), or a producer profile (`build/producer/facts/<release>/<profile>/`) | `name@version` | `<key>.release.json.zst` (release-identity facts: every key already replaced by `name@version`) |
| JVM | a consumer unit (`facts/<p>/<c>/units.json`) or a producer variant (`producer/facts/producer.json`) | the jar (sha256), labelled `group:artifact:version` | consumer `<key>.json.zst` with every key of the configuration rewritten to `group:artifact@version`; producer `iface` + `refs` files with `rel:<sha256>` rewritten the same way |
| TS | a `tsdoc` unit in a consumer configuration, one per install path, or a producer profile (`producer/out/<release>/<profile>.json.zst`) | `name@version` | consumer facts with every 64-hex key of the configuration rewritten to `name@version` |

A release seen under at least two contexts is analysed. Rust: 433 releases,
3,016 contexts (5 releases with one context are skipped). JVM: 110 releases,
670 contexts. TS: 389 releases, 2,380 contexts. After rewriting, no 64-hex key
or `rel:` target remains in any reference (checked during development over
about 21.7 million reference targets).

## Identities

- **Item.** Declaration: `path|kind|file:first line`. Exported name: `path|kind`.
  Unresolved export: its canonical record. No rustdoc id, context key or
  dependency version appears.
- **Edge.** A reference occurrence: `file:line:column:length>symbolic target`,
  where every dependency release `name@version` (or `group:artifact@version`)
  is replaced by its import slot `name@*`, and a Rust `html_root_url` link loses
  its docs.rs version. A second occurrence at the same site and target gets `~2`.
- **Value.** The fact's canonical JSON. *Raw* form names dependency releases
  exactly; *slot* form replaces them with slots, which is what an intrinsic
  shard would store.

An identity is **invariant** when present in every context with equal raw bytes,
**slot-invariant** when only the bound dependency release differs, and
**varying** otherwise. **Presence-only** varying identities are equal wherever
present: one stored copy plus a condition would serve them. Because an edge's
identity includes its target, varying edges are always presence-only. The
report therefore also counts reference *sites* whose symbolic target differs
between contexts.

## Cause attribution

A varying identity's per-context slot value is tested against the recorded
context inputs (dimensions). A dimension explains it when the value is a
function of the dimension (*consistent*) and some class of equal dimension
value holds contexts that differ in another input (*informative*). Otherwise
the test proves nothing. The order is:

1. a single dimension, coarsest first, with ties broken by priority;
2. a pair of dimensions;
3. a group, for example all condition dimensions;
4. elimination: the only category whose combined dimensions are consistent is
   attributed `by elimination`; several are `confounded`.

If two contexts have identical recorded inputs and different facts, the
identity is `unexplained`.

| Category | Rust | JVM | TS | Counts as explained |
| --- | --- | --- | --- | --- |
| condition | features, target, build-script cfgs, optional dependency present | multi-release selection, classpath entry present | module resolution, modes (import/require), dependency present | yes |
| dependency | version of a dependency present in every context; its context (projected key) | classpath versions | dependency versions | yes (a witness), except type-dependent Rust edges |
| globals / platform | | JDK `--release` | `lib`, `@types/node`, environment packages | yes (an ambient slot) |
| augmentation | | | an augmenting package in the program | yes (applied at link time) |
| compiler | | | TypeScript version | yes (a profile condition) |
| generated, environment, artifact, other | OUT_DIR / rustc-env, env reads | sources jar | | no |
| confounded, unexplained | | | | no |

**Extractor artifacts, fixed by normalization and counted:**
- Rust: rustdoc prints `CfgAttrTrace` attributes with span syntax-context ids
  (`(#879)`), which number macro expansions in compilation order (62,829
  declarations).
- TS: 00 joins a merged symbol's declarations in program file order (3,998
  targets sorted).

**Extractor artifacts, set aside and counted:**
- TS: a second install of the same `name@version` is redirected by TypeScript
  to the first, and its facts are an empty stub (30 contexts).
- JVM: Gradle pairs Guava's android jar with the `-jre` sources jar
  (1 consumer context; the producer reads the release's own sources). This
  came from 00's corpus revision 1. Gradle was removed from the experiments by
  decision (2026-11-16); Maven and Elide take each jar's own sources.

**Rust slot form, a stated approximation.** 00 names impl members
`impl:<trait>:for:<hash>`, and the hash is taken over the release-named type,
so it cannot be re-slotted from the facts. The slot form masks the hash. The
strict form is kept, and the report counts identities that are slot-invariant
only because of the mask (`masked`).

## Witnesses and interface classes

- **Interface table.** Per release, and per target triple for Rust, every
  declared path with the digests of its kind, signature, attrs and deprecation
  in slot form. Docs, spans and links are left out, and so are Rust impl lists
  (an impl is its own item, and derives behind `cfg_attr` change the list).
- **Witness sizing.** Covers edges whose target varies by dependency release.
  The witness item is the target. Each edge is compared across the bound
  versions that have facts.
- **Syntax classes (Rust).** Read from the source at the site:
  - `path`;
  - `method call` (`.f` linking to a method);
  - `field access`;
  - `associated path` (`T::f` to an associated item, type-relative);
  - `html_root_url link`;
  - `unknown` when no source is available.

  Type-dependent classes get a lower bound of 2 items (the method and its owner
  type or trait). Their true witness (receiver type, impls in scope, negative
  entries) is not in the facts, and is reported as unmeasured.
- **Pairwise classes.** For each (release R, dependency D) with at least two
  compatible versions of D in the data (caret ranges for Rust and npm, all
  versions for Maven): the number of distinct digest tuples over the D items
  R references.

## First run (2026-11-16, UNSCORED, dirty tree on `ef433bc`; results/20261116T024234Z-ef433bca)

| Ecosystem | Scope | Identities | Invariant raw / slot | Invariant or presence-only | Explained (without elimination) | Gate |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| Rust | items | 333,720 | 24.5% / 24.9% | 93.2% | 99.9% (81.9%) | fail |
| Rust | edges | 1,844,141 | 52.6% / 53.5% | 100% (sites: 2.0% change target) | 99.97% (84.2%) | fail |
| JVM | items | 243,281 | 96.4% / 96.4% | 100% | 100% | pass |
| JVM | edges | 1,435,838 | 99.2% / 99.8% | 100% (sites: 0.1%) | 100% (87.7%) | pass |
| TS | items | 204,499 | 81.8% / 82.3% | 98.3% | 99.9% | fail |
| TS | edges | 267,122 | 82.4% / 83.1% | 100% (sites: 2.5%) | 99.6% | fail |

Per part:
- Rust: declarations 17.6% invariant, exports 34.0%, references 53.5%.
- JVM: declarations 100%, exports 91.2%, references 99.8%. JVM has no
  unresolved exports.
- TS: declarations 84.9%, exports 77.7%, references 83.1%.

Every part of Rust and TS fails the 90% invariance clause, and every part
passes the 95% explained clause. The run's `report.md` (under the ignored
`results/` directory) has the full tables.

**Findings.**

1. **Explanation holds; invariance does not, for Rust and TS.**
   - Almost every varying identity is explained by a condition:
     - Rust: target 77.6k declarations, features 14.4k, optional dependency
       present, build-script cfgs.
     - TS: module-resolution conditions selecting `dist/commonjs` or
       `dist/esm` (16.4k declarations, 15.6k exports, 34.0k references).
   - The variation is presence, not content. With one stored copy plus a
     predicate, items would be 93.2% invariant for Rust and 98.3% for TS.
   - The gate as written measures per-context byte invariance, and that fails.
2. **Rust variation is concentrated.** Each release counted once, items have
   a median invariant share of 99.8%, and 261 of 433 releases are at or above
   90%. The identity-weighted share is dominated by a few crates:
   - `linux-raw-sys` 0.11/0.12 (18% of all varying identities);
   - `libc` (about 4% per version);
   - `objc2-io-kit`.

   These crates' items exist per target. Four producer profiles over two
   targets under-sample this (plan risk 2).
3. **Rust elimination carries weight.** 43.8k of 151.9k varying declarations
   and 134.6k of 857.8k varying references are attributed to conditions only
   by elimination. Feature sets are almost unique per context, so a single
   dimension is rarely informative. 384 identities stay confounded (condition
   or dependency, dependency or generated). Nothing is unexplained.
4. **Dependency versions are a small share of variation once slots are used.**
   - Rust: 33.4k references and 1.9k declarations.
   - JVM: 0 after the classpath is named by slot. 3,218 member and 5,376
     type-name edges are slot-invariant.
   - TS: 1,999 slot-invariant edges.
   - In 00 these were the dominant Rust cause because whole units were
     compared. Per identity, a different dependency release almost never
     changes a fact.
5. **Witnesses (Rust).**
   - Of 89,462 dependency-targeted edges, 6,540 (7.3%) are type-dependent:
     4,587 method calls and 1,953 type-relative associated paths.
   - Of those, 1,553 vary by dependency release, but only 55 vary in presence
     with the dependency version (counted unbounded, not explained).
   - Most version-varying edges cannot be compared: fewer than two of their
     bound versions have facts, because publish-time versions are outside the
     producer inventory.
   - Where they can be compared, path witnesses keep their digest in 1,023 of
     1,225 edges; method-call witnesses in 67 of 68.
   - 19,539 edges are `html_root_url` links that name no exact version.
6. **Interface classes collapse versions partially.**
   - Pairwise, over (release, dependency) pairs with at least two compatible
     versions:

     | Ecosystem | Versions | Witness classes | Pairs collapsing to one class |
     | --- | ---: | ---: | ---: |
     | Rust | 1,136 | 668 | 187 of 311 |
     | JVM | 91 | 60 | 22 of 39 |
     | TS | 454 | 254 | 102 of 172 |

   - Whole interfaces barely collapse (Rust: 237 versions, 212 digests), so
     binding tables must be keyed on witnessed items, not whole interfaces.
   - `libc` is the worst case: 7 versions give 7 classes for every dependent,
     because module reorganizations move canonical paths.

**Implications for experiment 11.**
- The binder must evaluate condition predicates:
  - Rust cfg over target, features and optional-dependency presence;
  - TS resolution conditions and modes, plus the global merge table (`lib`,
    `@types/node`, environment packages) and augmentation by packages in the
    program;
  - JVM multi-release selection and the JDK release.
- Producer profiles need wider coverage of targets and features than 00's four
  Rust profiles, or presence-only items must be stored with predicates.
- Rust type-dependent references look feasible to bind or to leave explicitly
  unbound: they are 7% of dependency edges and rarely vary.
- Their witnesses are unmeasured. The facts do not record the receiver type,
  candidate impls or negative entries, so 11 must extract them before claiming
  soundness.
- Pairwise tables should be keyed on witnessed items. `libc`-style path churn
  will dominate their count.

**Limitations.**
- Attribution uses only the inputs 00 recorded.
- Rust `dep_contexts` (projected keys) is nearly unique per context, so
  "dependency" is consistent with much of the data. This is why elimination
  and confounding are reported separately.
- The TS edge syntax is not classified. All TS edges are treated as
  path-like, since declaration files have few type-dependent sites.
- JVM type-dependent resolution (overloads, receivers) is likewise not
  separated.

## Layout

```
config/evaluation-v1.toml  draft contract: identities, gate, explained categories, budgets
rote10/core.py             classification, attribution, gate (ecosystem-independent)
rote10/rust.py jvm.py ts.py adapters: contexts, dimensions, normalization, identities
rote10/factor.py           per-release factoring in worker processes; aggregation
rote10/witness.py          interface tables, witness sizing, pairwise classes
rote10/report.py           report.md
tests/                     `make check`: hand-computed expectations
results/<utc>-<commit>/    ignored: summary.json, report.md, releases.json.zst (per release:
                           part counts, causes, examples, interface tables, edges)
```
