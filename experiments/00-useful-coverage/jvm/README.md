# 00 — Useful coverage: JVM ecosystem (Java and Kotlin)

Implements [../BRIEFING.md](../BRIEFING.md) for a second ecosystem: **Java and
Kotlin libraries on Maven Central**, resolved by **Gradle and Maven**. It asks
00's question in 00's terms, so the two ecosystems can be compared: does reusing
public facts under an exact context avoid enough local work?

**Status: draft contracts; every run is UNSCORED.** The primary model is now the
**producer-backfill store** ([`config/evaluation-v2.toml`](config/evaluation-v2.toml),
see "Producer-backfill store" below): a registry-side job extracts facts for every
published release without seeing any consumer, and a consumer applies them only
where an applicability rule holds. v1's leave-one-project-out store
(`config/evaluation-v1.toml`) is kept as a secondary comparison. The thresholds are 00's frozen Rust thresholds, copied unchanged
as the starting proposal. Everything this harness reads or writes stays in this
directory. That includes Gradle and Maven state: `GRADLE_USER_HOME` is
`build/gradle-home`, the Maven repository is `build/m2`, and `HOME` is
`build/home`.

```sh
(cd experiments/00-useful-coverage/jvm && mise trust && mise install)   # once
make -C experiments/00-useful-coverage/jvm build check run
make lock           # maintainer only: rewrite corpus/locks/ and corpus/producer/ (network)
make lock-producer  # maintainer only: rewrite corpus/producer/ only (network)
```

Requirements: `jvm/mise.toml` pins Corretto `25.0.4.8.1`, Gradle `9.8.2` and
Maven `3.9.16`. The harness checks these exact versions and refuses others. It
also needs uv and Python 3.14, and imports the Rust harness `rote00` one
directory up, read-only, through `PYTHONPATH=..`.

**Network.** `build` contacts only Maven Central: `repo.maven.apache.org`
(Gradle `mavenCentral()` and Maven's default repository) and `repo1.maven.org`
(the two tool libraries, and `kotlin-compiler-embeddable` 2.4.21 with the seven
runtime jars its POM names, all sha256-pinned in `config/evaluation-v1.toml`). Maven downloads `maven-dependency-plugin` 3.9.0 and
its dependencies from the same host. `mise install` downloads the toolchain, with
URLs recorded in `jvm/mise.lock`: Corretto from `corretto.aws`, Gradle from
`github.com/gradle/gradle-distributions`, and Maven from `archive.apache.org`. `run` is offline: Gradle runs with
`--offline` and Maven with `-o`.

**Cost.** A full `build check run` on an 18-core M5 Max takes about 10 minutes
of wall time and about 17 CPU minutes for `run` (about 20 for `build check run`), with 6 extraction workers. `build/`
grows to about 1.1 GB, of which 0.84 GB is per-run raw tool output in `build/runs/`.

## What is compared

| | Local baseline (per project configuration) | Exact-context reuse |
| --- | --- | --- |
| Declaration + docs | every dependency jar's class files (JDK `java.lang.classfile`; Kotlin classes through kotlin-metadata-jvm 2.4.21), joined to doc comments and spans from a javadoc doclet run over its sources jar | facts for the same unit key, produced by another project |
| Exported-name prefix | the same class-file extraction: public API, restricted to `module-info` exports when present, Kotlin `internal` excluded | same |
| References | `javac` over the sources jar's Java files with the `RoteIndex` plugin, and `kotlinc` 2.4.21 (K2) over its Kotlin files with the `RoteKotlinIndex` plugin: every compiler-resolved occurrence and the class file its target was loaded from | same |

The store is simulated leave-one-project-out, exactly as in 00.

The tools are in [`tools/src/rote/jvm`](tools/src/rote/jvm). Each one turns a
pinned JDK tool's own output into JSON, and adds no analysis of its own:

- [`ClassFacts`](tools/src/rote/jvm/ClassFacts.java): reads a jar's class files,
  including multi-release selection and `@kotlin.Metadata`.
- [`RoteDoclet`](tools/src/rote/jvm/RoteDoclet.java): records javadoc's doc
  comments and positions. Its keys match the class-file keys exactly, including
  javac's outer-instance parameter on inner-class constructors.
- [`RoteIndex`](tools/src/rote/jvm/RoteIndex.java): a javac `Plugin` that scans
  attributed trees after flow analysis. It names each target the way
  declarations are named and gets the defining class file from
  `Elements.getFileObjectOf`.
- [`RoteKotlinIndex`](tools/kotlin/src/rote/kindex/RoteKotlinIndex.kt): a K2
  compiler plugin (a FIR file checker, so it sees fully resolved trees) run by
  the pinned `kotlin-compiler-embeddable` 2.4.21. See "Kotlin references".

## Corpus ([`corpus/projects-v1.toml`](corpus/projects-v1.toml))

Eight published artifacts serve as consumers. Each one's own components are
private, as 00's root crates were:

- Java: jib-core, google-java-format, swagger-parser-v3, retrofit;
- Kotlin: okhttp 5 (Kotlin Multiplatform), moshi-kotlin, ktor-client-okhttp
  (Kotlin Multiplatform), clikt (Kotlin Multiplatform).

Each project has three configurations, 24 in total. Each configuration varies
one or more of: Gradle or Maven, target JVM 21/17/11, `java-runtime` or
`java-api` usage, and `standard-jvm` or `android` environment.

JVM artifacts ship no lockfile. `make lock` therefore resolved every
configuration once and committed the result under
[`corpus/locks/`](corpus/locks):

- Gradle: a strict `gradle.lockfile`, plus `verification-metadata.xml` with the
  sha256 of every jar, sources jar, POM and module file.
- Maven: `maven-lock.json`, listing the selected components and the sha256 of
  every jar and sources jar.

`build` re-resolves against these locks and fails on any difference. The
selection policy is in the manifest; it is not a popularity claim.

**Admission:** a Maven Central jar or sources jar whose sha256 equals the
committed lock entry. Gradle enforces its own verification metadata; Maven runs
with `--strict-checksums`. The harness rechecks every file's sha256 in both
cases. Other files would be `refused`: they stay in the denominator and are
never reused. No file was refused in this corpus.

## Exact context (`jvm-context-v1`)

Unlike Rust, JVM dependencies arrive precompiled. A jar's own compile context
(its compiler, flags and dependency versions) is baked into its bytes, and
nothing the consumer does can change them. The extraction invocations observe:

| Input | In the key | Why |
| --- | --- | --- |
| coordinates, jar file name, jar sha256 | always | the bytes every tool reads |
| sources jar sha256 | always | doclet and javac read it; null when none was found |
| multi-release selection: the highest `META-INF/versions/N` ≤ target JVM | multi-release jars | `ClassFacts` reads the selected entries (javac does the same on the classpath) |
| `--release <target JVM>` | units with Java sources | javadoc and javac resolve the sources against that platform API; the JDK targets of references are only exact for it |
| classpath: this jar, then the base identity of every jar in the unit's transitive closure as resolved in this consumer, in order | units with Java sources | javadoc and javac resolve names against it. Reference targets embed the keys of the defining jars, and duplicate classes resolve by order. A jar's own classpath never reaches another jar's extraction, so entries are base identities, not recursive keys |
| toolchain: JDK identity, tool source digest, tool library sha256s, JVM flags, extraction profile string | always | changes in any of them change facts |
| Gradle variant name and attributes | **recorded, not keyed** | the tools never observe them; selection reaches extraction only through which jar was chosen (its sha256) and which edges were resolved (the classpath) |
| resolver (Gradle or Maven), consumer scope | not keyed | same reasoning; their effect is the selected jars and edges |

Unknown inputs only ever split keys. The classpath is kept whole even though a
declaration-only fact set may not need it; the candidate below tests that
separately. Since the Kotlin run, units with Kotlin sources and class files are
indexed by kotlinc, so their keys contain the release and classpath exactly as
Java-sourced units do (`extract.indexed`). Kotlin Multiplatform root jars (klib
metadata, no class files) are not JVM units: they are not indexed and their
keys contain no classpath.

**Candidate projection (unscored, not adopted).** Key only on the artifact's own
bytes, sources, multi-release selection and tools. FLOW-1 already separates
artifact-derived facts from facts that depend on resolution inputs, and this is
that separation for declarations and exports. The report states how many
projection keys had differing facts, by part, and what coverage the projection
would reach. Adopting it would need a new revision with this justification.

## Facts and correctness

[`rotejvm/facts.py`](rotejvm/facts.py) writes each unit's facts with rote00's
`canonical_bytes`, in rote00's shape:

- `declarations` (`path|kind` → path, kind, span, docs, deprecation, attrs,
  signature, links);
- `exports` (`path|kind` → path, kind, target);
- `unresolved_exports`;
- `references` (file, line, col, len, target).

These are additive and documented differences:

- Export paths are written `package::Type::Nested::member`, so that rote00's
  final-segment prefix matcher applies unchanged.
- Declarations carry an `origin`: `classfile` or `kotlin-metadata`.
- Reference targets follow 00's forms: `<key>|<symbol>|<kind>`,
  `<key>|src:<file>#<line>:<col>` for locals, and `toolchain|...` for JDK
  platform classes. They add `unresolved|<name>` for names javac could not
  resolve.
- `links` is empty: javadoc `{@link}` targets are not extracted.
- `unresolved_exports` is always empty, because class files leave nothing
  unresolved.
- JVM unit records (`build/facts/<p>/<c>/units.json`) keep rote00's row fields:
  `unit`, `crate` (the artifactId), `package`, `key`, `self_key`, `externs`,
  `cpu_s`, `refs_cpu_s`, `facts*` and `counts`. They add `closure_keys`,
  `variant`, `material`, `language`, and byte counts.

rote00's `analyze()` cannot read JVM runs directly. Its graph and cost model are
keyed on `tool == "rustc"/"rustdoc"`, build scripts and Cargo timings.
[`rotejvm/analyze.py`](rotejvm/analyze.py) therefore imports rote00's
`answer`, `pct`, `median` and `verdict` and keeps the same three checks:

1. equal keys give byte-identical facts, corpus-wide;
2. every reused unit's facts equal the evaluated run's own extraction;
3. every fully reused sampled query answers the same as local.

## Accounting

All costs are in CPU seconds, from `wait4` rusage of each process and every
process it waited for.

- **Context establishment** is the measured offline Gradle or Maven resolution
  for the configuration. The client must know its closure, the selected jars,
  their checksums and the edges before it can compute any key. The JVM has no
  build scripts, so this replaces 00's build-script charge. It is paid on both
  sides.
- **Baseline:** context establishment, plus for every dependency unit
  `ClassFacts` and the doclet (declaration and prefix), or javac with
  `RoteIndex` (references).
- **With reuse:** context establishment, plus the same extraction for uncovered
  units only. Jars are precompiled, so fallback never compiles anything.
- **Extraction only** leaves resolution out of both sides. This brackets the
  cold-resolution charge (see Limitations).
- **Bytes:** sources jars the baseline reads, sources bytes reuse avoids, and
  compressed facts fetched. Binary jars are needed by the consumer's build
  either way.

## First results (unscored development run)

Run `results/20261115T231326Z-4a85c2bd` covered 24 of 24 configurations,
with no failures. The tree was dirty, the contract is a draft, and the run is
UNSCORED. Figures below are medians over configurations unless stated.

| Check (00's thresholds) | JVM value | Rust 00 (scored) |
| --- | ---: | ---: |
| unit coverage (≥ 0.50) | 0.125 | 0.290 |
| declaration query coverage (≥ 0.50) | 0.003 | 0.141 |
| prefix query coverage (≥ 0.25) | 0.000 | 0.000 |
| references query coverage (≥ 0.25) | 0.000 | 0.013 |
| avoided extraction share (≥ 0.40) | 0.025 | 0.172 |
| context establishment share (≤ 0.50) | 0.556 | 0.481 |
| warm / cold query p95 ms (≤ 5 / 250) | 2.5 / 270 | 0.9 / 78 |
| fetched MiB per run (≤ 64) | 0.17 | 1.40 |
| failed configurations (≤ 0.25) | 0 | 0.143 |
| answer mismatches (= 0) | 0 | 0 |

- **Correctness held.** Equal keys never gave different facts, no reused unit
  differed from local extraction, and no answer differed among 19,200 sampled
  queries.
- **Fragmentation is lower than Rust's but still present.** 110 artifact
  identities produced 153 keys; 37 identities have more than one key (at most
  3). The differing key inputs were `classpath` (19 pairs), `release` (16),
  both together (13), and multi-release selection with release (1).
  Declarations and exports were byte-identical under 43 redundant keys.
- **Version diversity, not context, is the main JVM limit.** The 8 closures
  hold 84 dependency modules. 19 of them occur in two or more projects, but only
  5 of the 109 module@version pairs do; kotlin-stdlib alone appears in 6
  versions. The median share of a run's jars whose exact bytes another project
  resolved is 15%. That is the ceiling for *any* key on this corpus.
- **The candidate interface projection is empirically sound for declarations
  and exports, and its ceiling is low.** It keys on the artifact's own bytes,
  sources, multi-release selection and tools. No two units with the same
  projection key had different declaration or export facts (0 conflicts); 35
  had different references, as expected. Median unit coverage would rise only
  from 12% to 15%.
- **Context establishment** is the cold, daemon-less resolution: a median of 5.7
  CPU s (1.8 s wall). Gradle takes about 6 CPU s and Maven about 3 CPU s. On
  small closures this is more than all the extraction it is meant to save
  (retrofit, okhttp, clikt: 58–78% of baseline). Jib-core's 30-unit closure costs
  about 31 CPU s of extraction against 4–7 s of resolution. With resolution left
  out of both sides, avoided extraction is 7% (median).
- **Bytes.** Reuse would avoid 2.2 of the 65.4 MiB of sources jars the baseline
  reads, and fetch 0.6 MiB of compressed facts, both summed over all runs.
- **Extraction health.** There are 153 distinct units:
  - Javadoc doc comments joined class-file declarations for 131,930 of 132,996
    doclet elements; 1,066 are source-only.
  - javac reported errors in 19 of 110 Java units. 5,772 of 2.24M references
    (0.26%) are unresolved and kept as `unresolved|`.
  - Reference targets are 41% exact items, 32% exact locals, and 27% JDK
    platform classes.
  - Prefix coverage is 0% for the same reason as in 00: one missing direct
    dependency forces a full fallback.

## Producer-backfill store (`evaluation-v2`, primary model)

Rote's facts come from the package distribution system or the package author,
for every published release, without seeing any consumer. Leave-one-project-out
reuse (above) measures how often this corpus's consumers happen to share exact
library versions, which is irrelevant once the registry backfills every release.
[`config/evaluation-v2.toml`](config/evaluation-v2.toml) (draft, v1 thresholds
verbatim) therefore makes the producer-backfill store the primary model.
`make run` writes `v2-report.md` and `v2-summary.json` next to the v1 report.

**Campaign.** [`corpus/producer/inventory-v1.json`](corpus/producer/inventory-v1.json)
lists every non-private jar in the 24 build-time closures by its Maven Central
coordinates and sha256: 110 releases. Gradle's cache names some files after the
module metadata's `name` (clikt-core-jvm's jar is `clikt-jvm.jar`) and stores
Guava's android jar under `32.1.2-jre`; the harness reads the module metadata's
`url` to recover the Central release. Producer closures are locked with sha256
in [`corpus/producer/maven-lock.json`](corpus/producer/maven-lock.json) and
admitted against it, as consumer closures are.

**Producer context (`jvm-producer-v1`, [`rotejvm/producer.py`](rotejvm/producer.py)).**
For each release, from its own bytes and its own published POM only:

- *Resolution:* Maven 3.9.16, the release as the sole dependency of an empty
  module (nearest-wins, compile and runtime scopes, optional dependencies
  excluded, `dependencyManagement`/BOM imports as published). All 110 releases
  are one reactor build with one module each; the measured CPU is divided
  equally. This is the closure the POM gives any project depending on the
  release alone. What the release was really compiled against (its
  compile-only and provided dependencies) is not published.
- *Variants,* fixed by the profile and the artifact: releases 8, 11, 17, 21, 25
  at or above the jar's own class-file level. ClassFacts runs once per distinct
  multi-release selection; the doclet and javac+RoteIndex once per release for
  releases with Java sources, with exactly the consumer baseline's command
  lines (`extract.run_classfacts` / `run_source_tools`).
- *Key:* jvm-context-v1's material with resolver-local labels (coordinates, file
  name) replaced by content identity: jar and sources sha256, multi-release
  selection, toolchain and tools, and, when Java sources were indexed, the
  release and each classpath entry's content identity in classpath order. The
  same function keys every consumer unit. Producer facts name defining jars
  `rel:<jar sha256>`; a client translates them to its own unit keys.

**Applicability** ([`rotejvm/backfill.py`](rotejvm/backfill.py)). *exact*:
the consumer's key equals a variant's key, so every part applies. *interface*:
the same jar, sources and multi-release selection, so declarations, exports
and unresolved exports apply (v1's projection). The candidate
`backfill-refs-projected` also applies references from the variant at the
consumer's release whenever the bytes match. It makes no soundness claim and
is measured only. Every applied part is compared with the consumer's own
extraction in every configuration. References are compared after both sides
name defining jars by content. Every sampled query is answered from served
facts and compared with the local answer.

### First v2 run (2026-11-16, unscored, dirty tree on `5a17dce`)

`results/20261116T003725Z-4919cc66`; an earlier pass over the same build gave
the same coverage and soundness figures. Medians over the 24 configurations
(range in brackets):

| Check (threshold) | leave-one-out (v1) | backfill | backfill + partial | refs projected |
| --- | ---: | ---: | ---: | ---: |
| unit coverage (≥ 0.5) | 0.125 | 1.00 [0.77–1] | 1.00 | 1.00 |
| declaration queries (≥ 0.5) | 0.003 | 1.00 [0.88–1] | 1.00 | 1.00 |
| prefix queries (≥ 0.25) | 0.000 | 1.00 [0–1] | 1.00 [0.79–1] | 1.00 |
| references queries (≥ 0.25) | 0.000 | 1.00 [0.21–1] | 1.00 [0.31–1] | 1.00 [0.73–1] |
| avoided work, declaration (≥ 0.4) | 0.025 | 0.44 [0.22–0.88] | 0.44 | 0.44 |
| context establishment share (≤ 0.5) | 0.558 | **0.558** [0.12–0.78] | **0.558** | **0.558** |
| warm / cold p95 ms (≤ 5 / 250) | 2.5 / 265 | 2.3 / **376** | same | same |
| fetched MiB per run, max (≤ 64) | 0.17 | 5.1 | 5.1 | 5.1 |
| mismatches + applied-part differences (0) | 0 | 0 | 0 | **29** |

- **Applicability is sound where it was claimed.** Declarations, exports and
  unresolved exports were applied to 284 unit × configuration pairs and equal
  local extraction in all 284. References were applied under equal exact keys
  in 169 pairs and equal in all 169. Partial answers were checked on all
  19,200 sampled queries, with 0 mismatches. 285 dependency pairs: 256 exact,
  28 interface only, and 1 inapplicable. That one is Gradle's android Guava jar,
  which Gradle pairs with the `-jre` sources jar while the release's own
  sources differ. It is why jib-core/android has 0% prefix coverage without
  partial answers.
- **Producer references are not safe for consumers with another classpath.**
  For 28 pairs the exact key differed. In every one the producer's POM closure
  held other versions or other modules than the consumer's resolution. 21 of
  those 28 had different references: 25,671 occurrences resolved to the same
  symbol in another version's jar, 263 resolved only on the producer's
  classpath, and 4 occurred only on the producer side. Applying them gives 8
  wrong answers and 21 part differences, so `backfill-refs-projected` is
  rejected. The 28 pairs are Java-sourced dependencies of jib-core (6–7 per
  configuration), swagger-parser, moshi-kotlin and ktor/Gradle (1 each), so
  references query coverage drops to 21–60% in those configurations.
- **Store contents no longer limit coverage; context establishment does.**
  Extraction-only avoided work is 100% (median; minimum 77%). What remains is
  the cold, daemon-less Gradle/Maven resolution, a median of 8.6 CPU s in this
  run against 5.7 in v1's. A concurrent job shared the host, so take the
  absolute figure as noisy. It is 56% of baseline (median), above 50% in 16
  of 24 configurations, and 12–31% only for the large jib-core and
  swagger-parser closures. Key computation (jar layouts and keys) costs 0.003
  CPU s and verification 0.001 CPU s per configuration.
- **Cold latency fails** (376 ms p95 for prefix queries). Cold queries
  decompress whole per-release objects: Guava's and jackson-databind's
  interface objects are about 6.5 MiB of compressed facts each. 03's lazy
  views and 02's cuts address this; this harness does not.
- **Producer cost.** 110 releases with 386 variants (333 indexed) took 686 CPU s
  of extraction (258 s wall on 4 workers). Resolution took 5.8 CPU s for all
  110, or 0.05 per release. Per release: median 4.8 CPU s, mean 6.3 CPU s and
  690 KiB of compressed facts (median 54 KiB). 74 MiB in total, from 72 MiB of
  jars and sources jars. javac reported errors in 58 variants.
- **Ecosystem scale.**
  - (a) `maven-metadata.xml` lists 5,986 versions of the 84 closure modules.
    At each module's measured per-release cost, backfilling all of them takes
    about 12 CPU-hours and 4.9 GiB. jackson-databind and Guava are a third of
    the CPU.
  - (b) Central's search index (search.maven.org) counts 16.8 M
    group:artifact:version entries and 662 k group:artifacts. At the corpus
    median (or mean) per-release cost, that is 2.5 (3.3) CPU-years and 0.86
    (10.8) TiB. This is rough: the entries include every packaging, and how
    many versions publish a jar and sources jar is unmeasured, as is how
    representative these popular libraries are.

## Kotlin references (2026-11-16, UNSCORED)

**Tool.** [`RoteKotlinIndex`](tools/kotlin/src/rote/kindex/RoteKotlinIndex.kt) is a
K2 compiler plugin: a FIR file checker, so it runs after full body resolution,
in every source-set fragment's session. `make build` downloads the pinned
`kotlin-compiler-embeddable` 2.4.21 and the runtime jars its POM names
(sha256-pinned in `config/evaluation-v1.toml`) and compiles the plugin with that
compiler (plain `java -cp … K2JVMCompiler`; no Gradle). `extract.kotlinc_cmd`
is the one command line shared by the consumer baseline, the producer and
11/interface: `-Xjdk-release=<release>`, `-no-stdlib` (kotlin-stdlib comes from
the closure), PSI front end, classpath = the unit's own jar then its closure,
the unit's Java files as resolution input. kotlinc stops after analysis (the
plugin exits before lowering; with errors kotlinc stops by itself), like
javac's `-XDshould-stop=FLOW`.

**Naming** matches ClassFacts so targets bind to declarations:
`kotlin:<class>|kotlin_class`, `kotlin:<class or package>#f(<receiver>;<params>)|kotlin_function`,
`…#<init>(…)|kotlin_constructor`, `…#<receiver>;p|kotlin_property`,
`…#E|kotlin_enum_entry`, `kotlin:<name>|kotlin_typealias`, with types rendered
as kotlin-metadata-jvm renders them (type aliases expanded, `suspend` function
types as `FunctionN+1<…, Continuation<R>, Any?>`). Java targets are named as
javac + RoteIndex names them (binary name, erased parameters; synthetic
properties name their getter or setter). Fake overrides name the declaring
class. Kotlin built-ins (`kotlin.String`, `kotlin.collections.List`) come from
the compiler's built-ins and are `toolchain|builtin:…`, like `ct.sym` for Java.
The defining jar is the first classpath jar holding the target's (outermost or
facade) class file, which is how kotlinc and the JVM pick it.

**ClassFacts additions** (they change Kotlin declaration facts): enum entries;
synthesized members (data-class `copy`/`componentN`, enum
`values`/`valueOf`/`entries`); the Kotlin package of `@JvmPackageName` facades
(kotlin-stdlib's `kotlin.use` was named `kotlin.jdk7.use`); and `jvm_names`, the
JVM binary names of every JVM-visible Kotlin class and member, each mapped to
the Kotlin declaration it implements (what Java code names; used by 11's
interface tables).

**KDoc.** The plugin also records KDoc and spans of the source declarations it
compiles, keyed like ClassFacts; `facts.unit_facts` joins them as it joins the
doclet's Javadoc.

**Kotlin Multiplatform.** A KMP `-jvm` sources jar holds the source sets of the
JVM compilation as top-level directories (`commonMain/`, `jvmMain/`,
`concurrentMain/`…) but not their dependency graph. They are compiled as K2
fragments with `jvmMain` refining every other set and every other set refining
`commonMain` (`extract.kotlin_fragments`). KMP *root* jars (Maven's pick for a
KMP coordinate) hold klib metadata and no class files: they are
`kotlin-metadata-root` units, not JVM compilation units, and keep
`references: null`.

**Correctness.**
- `tests/test_kotlin.py` (`make check`): a KMP-shaped fixture library
  (expect/actual) and a Kotlin + Java consumer, with hand-written expected
  targets at hand-counted positions (classes, enum entries, constructors,
  extension functions and properties, type aliases, `suspend` parameters, JDK
  constructors, synthetic-property writes, same-unit Java, locals); every
  library target names a ClassFacts declaration; `jvm_names` and KDoc checked.
- Independent cross-check, every configuration (`v2-report.md`): each target
  naming another dependency unit is looked up in that unit's ClassFacts
  declarations and `jvm_names` (a different tool reading class files and
  metadata). Development run `results/20261116T192607Z-93a41fff`: Kotlin-level
  targets 73,537 declared, 52 not (internal declarations and type-alias
  constructors); Java-sourced units 163,686 declared, 1,323 not (1,287 class
  literals, a javac pseudo-member).
- Consumer baseline and producer use one command line; equal keys gave equal
  references (below).

**Results** (development run `results/20261116T192607Z-93a41fff`, dirty tree,
tool before the local-class fix in `2d6e4a2`; the final run's `build/` facts and
producer store are complete, but its analysis was interrupted by a reboot and
will be rerun on the Maven/Elide corpus):

| Unit × configuration pairs | Java | Kotlin | mixed (stdlib, reflect, moshi) | KMP root |
| --- | ---: | ---: | ---: | ---: |
| pairs | 177 | 58 | 21 | 11 |
| with references (before: Kotlin 0) | 177 | **58** | 21 | 0 (not JVM units) |
| local references | 3,658,679 | 572,965 | 1,684,123 | – |
| references applied under an exact key (units) | 153 | 27 | 16 | – |
| applied and equal to local extraction | 153 | 27 | 16 | – |

- **Sound where claimed:** 0 applied-part differences in every language.
- **Kotlin exact-key reuse is low** (27 of 58 pairs): Gradle consumers resolve
  other kotlin-stdlib / kotlinx versions than a release's own POM closure, so
  the classpath part of the key differs. 11's binder recovers them (Kotlin
  references 0.995 bound, 0 different; see 11's README).
- Unit coverage (median) falls from 1.00 to 0.77 because Kotlin units now have
  a references facet that must match; query coverage medians stay 1.00; references
  query coverage is now below 1 for moshi-kotlin (10–52%) and ktor-client-okhttp
  under Gradle (55–63%), as it already was for jib-core and swagger-parser. Cold prefix p95 rises to
  1,951 ms because whole per-release objects now carry kotlin-stdlib's 1.5 M
  references (03/12's paging addresses this; this harness does not).
- **Producer cost (final run):** 2,535 CPU s for 110 releases (686 before),
  714 s wall on 4 workers. kotlinc ran on 180 variants of 36 releases,
  1,696 CPU s (median 7.5 per variant); 126 variants reported errors.
- **kotlinc errors** come from inputs a release does not publish: its compiler
  flags (`-opt-in`, language features, `-Xexplicit-api`), compile-only
  dependencies, and for kotlin-stdlib its special compilation mode. Opt-in
  errors do not change resolution; references at genuinely failing sites are
  `unresolved|` (consumer and producer alike).
- KDoc: 58,379 (Kotlin) and 149,215 (mixed) source declarations with spans,
  joined to Kotlin declarations.

## Findings recorded while building the harness

These are part of the result. Each one changed the harness instead of being
hidden:

- **Gradle and Maven resolve different closures for the same coordinates.**
  - Maven picks the nearest version and Gradle the highest. For okhttp,
    kotlin-stdlib is 2.1.21 under Maven and 2.2.21 under Gradle.
  - Kotlin Multiplatform roots differ more. Gradle follows the module metadata
    to `-jvm` artifacts. Maven takes the root jars (`okhttp-5.5.1.jar`,
    `okio-3.18.1.jar`, `kotlinx-coroutines-core-1.11.0.jar`), which have other
    bytes. For ktor-client-okhttp, Maven's closure is 4 units against Gradle's
    21, because the root POM lists only the common dependencies.
  - The resolver is therefore an input to closure identity even though it is
    not a key input. Only google-java-format and swagger-parser resolved
    identically under both.
- **Gradle's variant-aware sources selection misses published sources.**
  Modules whose Gradle module metadata declares no sources variant, such as
  Guava 32.1.2-jre and Jackson 2.21, still publish `-sources.jar`. The harness
  falls back to classifier lookup (`ArtifactResolutionQuery`), as IDEs do, and
  records `sources_via`: 33 of 152 sources jars came that way.
- **Sources jars are not faithful compile inputs.**
  - auto-value-annotations' sources jar contains processor sources that are not
    in its binary.
  - opencensus-api needs jsr305, a compile-only dependency that is absent from
    its published closure.
  - The harness puts the unit's own jar first on the classpath, which fills in
    generated and missing classes, and keeps what javac still cannot resolve as
    `unresolved|` targets (0.26%).
- **Source encoding is unrecorded.** commons-compress 1.26.0 contains an
  ISO-8859-1 file, and `javadoc -encoding UTF-8` fails outright with no output.
  The harness now retries with ISO-8859-1 on "unmappable character".
- **Kotlin needs its metadata.**
  - Multi-file class parts, where most kotlin-stdlib top-level functions live,
    are package-private synthetic classes. Visibility from JVM flags dropped
    them, and the kotlin-stdlib fixture test caught it.
  - Kotlin `internal` declarations are JVM-public, so JVM-level exports
    overcount the API.
  - Both are decided from `@kotlin.Metadata` instead.
- **Static imports name overload sets.** javac resolves a static-imported
  method name to no single element. These names are counted separately instead
  of as unresolved.
- **Cold JVM build-tool start-up dominates small closures.** See "First
  results". The rate at which resolution cost falls with a warm daemon is
  unmeasured.
- **The local references baseline does cover dependency sources.** This is
  unlike rust-analyzer's SCIP in 00. The harness compiles every sources jar
  itself, and javac produced an index for 110 of 110 units with Java sources,
  19 of them with errors.

## Unmeasured

- **Kotlin, partly.** References of KMP root jars (klib metadata, no class
  files): they are not JVM units; indexing their common code needs a metadata
  compilation against other roots' klibs. A release's real compiler flags and
  source-set graph are not published (reconstructed or absent). Kotlin compiler
  plugins (kotlinx.serialization, Compose) are not run, so declarations they
  generate are unresolved. Javadoc `{@link}` and KDoc `[links]` are not
  extracted.
- **scip-java / SemanticDB.** Not run. Like rust-analyzer's SCIP, its build
  integration indexes the build's own compilation units. Pointing its javac
  plugin at a sources jar is exactly what `RoteIndex` does, but SemanticDB
  symbols do not name the defining jar, and jvm-context-v1 references need that.
  `RoteIndex` gets it from javac.
- Warm (daemon) resolution cost and network transfer. Producer signing,
  publication and discovery are not measured; producer extraction and store
  size are (see "Producer-backfill store").
- What a release was really compiled against: compile-only and provided
  dependencies are not in its published closure, on either side.

## Layout

```
mise.toml                    pinned JDK, Gradle, Maven
config/evaluation-v1.toml    draft contract (00's thresholds), tool library pins
config/evaluation-v2.toml    draft contract: producer-backfill store (same thresholds)
corpus/projects-v1.toml      8 projects × 3 configurations
corpus/locks/<p>/<c>/        committed lock state per configuration
corpus/producer/             backfill inventory (110 releases) and producer closure lock
gradle/resolve.gradle        consumer build template (Groovy DSL)
tools/src/rote/jvm/          ClassFacts, RoteDoclet, RoteIndex (Java, built by `make build`)
tools/kotlin/src/rote/kindex/ RoteKotlinIndex (K2 compiler plugin, built by the pinned kotlinc)
rotejvm/                     harness (stdlib-only Python; imports rote00 read-only)
tests/                       `make check`: keys, targets, resolvers, accounting, tool fixture,
                             producer keys, applicability, soundness comparison
build/                       ignored: gradle-home, m2, tools, resolve, sources, runs, facts,
                             producer/ (reactor, facts per release variant, Central metadata)
results/<utc>-<commit>/      ignored: summary.json + report.md (v1), v2-summary.json +
                             v2-report.md (producer backfill) per analysis
```
