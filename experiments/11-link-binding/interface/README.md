# 11 / interface — analyzer-consumable interface proof (risk 0)

This is risk 0 of [PLAN-consumer-impact.md](../../PLAN-consumer-impact.md) §7, the precondition for the plan's hard gate. The question: **can a consumer
index its own code using only producer-published interface artifacts, with no
dependency parsing, compiling or extraction on the client? And how close does
that get to a full local baseline?** The binder in the rest of experiment 11 is
separate; this directory reads nothing from it and writes nothing outside
`interface/`.

**Status: draft contract ([`config/interface-v1.toml`](config/interface-v1.toml)), every run is UNSCORED.**

```sh
(cd experiments/11-link-binding/interface && mise trust && mise install)   # once
make -C experiments/11-link-binding/interface build check run   # ECOSYSTEMS=jvm,ts,rust
```

Requirements:
- `mise.toml` pins Corretto 25.0.4.8.1, Node 24.22.1 and uv; Python is 3.14.
- Rust uses the rustup toolchain `nightly-2026-10-09` (00's pin) with `rust-src` and `rust-analyzer`.
- macOS: `sandbox-exec` and `/usr/bin/cc` for the audit shim.

Inputs are read-only. They come from experiment 00's three harnesses, which
must have run `build run`: the Rust producer backfill, `jvm/` and `ts/`. When an
input is missing, `build` names the 00 target to run.

What each target does:
- `build` regenerates the producer side: stub jars, declaration bundles and stub
  crates. Its only network use is fetching the TS consumers' own sources from
  `codeload.github.com`. Their sha256 values were pinned on first fetch in
  [`corpus/ts-consumer-sources.toml`](corpus/ts-consumer-sources.toml) and are
  verified on every later build.
- `run` is offline, sequential and niced. Every tool runs with an allowlisted
  environment (`rote11i/harness.py`, mirroring `rote00/fetch.py`), and no
  credentials are recorded.
- A full `build check run` takes about 15 minutes on an 18-core M5 Max.

## Definitions (from the config)

- **Allowed on the client:**
  - reading the consumer's lockfiles and manifests (including Cargo's unit graph and the resolved Gradle/Maven closure);
  - fetching and loading producer-published interface artifacts, sha256-verified against the producer's manifest;
  - analyzing the consumer's own files;
  - the analyzer's own toolchain (rust-src/std, the JDK's `ct.sym`, TypeScript's `lib.*.d.ts`), reported separately.
- **Forbidden:**
  - parsing or compiling any dependency source or registry `.d.ts`;
  - running dependency build scripts, proc macros or annotation processors;
  - running dependency extractors.
- **When an artifact is itself source text** the client parses (Rust stub crates, TS declaration bundles), the report says so and measures that parse separately. It is producer-generated interface text, not the registry artifact, but it is still parsing.
- **Dependency files opened** is enforced and counted (`rote11i/harness.py`, `audit/openlog.c`):
  - *Enforced:* every client process runs under `sandbox-exec`, with `file-read*` denied on every dependency location on the machine and on the producer's work trees.
  - *Counted:* a DYLD interposer logs every `open`/`openat`/`fopen`/`opendir`/`scandir`/`stat` call, including denied attempts.
  - Any path under a dependency root fails the gate.
  - A run whose log shows that the shim did not load is refused, so a silent 0 is impossible.
  - `make check` proves the mechanism: a client that does read a denied dependency file is caught, in all three ecosystems.
- **Ground truth:** a full local baseline over the consumer's *own* code, with all dependencies present. 00 excluded this code as private.
  - Rust: rustdoc `--generate-link-to-definition` of the root crate, as 00 recorded it.
  - JVM: `javac` with 00's `RoteIndex` over the root's sources jar and the real jars.
  - TS: the compiler API over the project's files with its real `node_modules`.
- **Reference verdicts:**
  - *bound*: the client's target equals the truth target (release, symbolic item), and the item exists in the producer's interface table;
  - *bound_no_item*: equal, but the item is not in that table;
  - *unbound*: no target;
  - *wrong*: a different target. Wrong must be 0.

## Routes chosen

| Ecosystem | Producer artifact | Client | Parses interface text? |
| --- | --- | --- | --- |
| JVM | **ABI stub jar** per release: JDK class-file API; `Code` and `SourceDebugExtension` stripped; signatures, constants, annotations (incl. `@kotlin.Metadata`), `InnerClasses`, multi-release entries and `module-info` kept | stock `javac` + `RoteIndex` + `OwnDecls` plugin, classpath = verified stubs only | no: class files are binary interfaces, and javac decodes only the entries it needs |
| TS | **declaration bundle** per release (zstd JSON): every `.d.ts`/`.d.mts`/`.d.cts` + `package.json`, plus an item table | stock `tsc`; a CompilerHost serves an in-memory `node_modules` built from the bundles the lockfile names | **yes**: the checker parses the bundle text |
| Rust | **stub crate** per release and profile, from the producer's rustdoc JSON: definition-path module tree, public signatures, impls, `macro_rules!` text, proc-macro declarations, `loop {}` bodies; plus an item → rustdoc URL table | `rust-analyzer scip` over a `rust-project.json` built from Cargo's unit graph, deps = verified stubs | **yes**: rust-analyzer parses stub text |

Alternatives not taken:
- **JVM:** compiling against the real jars is already allowed (they are interfaces). Stubs are cheaper to fetch and prove that bodies are not needed. Kotlin consumers use the same stubs with a pinned `kotlinc` (see "Kotlin consumers").
- **TS:** a reached-only bundle, pruned to files reachable from the entry points, was measured and is unsafe: 186 references unbound, from deep imports in class-validator. The non-parsing form (a bound symbol table per release plus a global merge table per (TS version, lib, ambient packages)) needs a modified checker. It is proposed, not measured.
- **Rust (a), producer-published rmeta:** analysed. It needs the same rustc commit, the exact compile inputs of the crate and of its whole extern closure, and the same Cargo `-C metadata`. Proc-macro crates are host code. **0 of 18** configurations could compile their root crate from producer rmeta; the median match is 37% of direct externs and 58% of the closure. (b) is the prototype.

## Results (run `results/20261116T035019Z-2d6e4bda`, dirty tree on `2d6e4bd`, unscored)

| | JVM (4 Java projects × 3) | TS (8 TS projects × 3) | Rust (8 crates, 18 configs) |
| --- | ---: | ---: | ---: |
| own declarations equal / truth | 16,152 / 16,152 | 8,265 / 8,265 | 9,718 / 9,784 |
| dependency references (truth) | 30,132 | 19,380 | 7,993 |
| bound (in producer table) | 28,383 | 19,380 | 7,888 |
| equal to truth, no producer-table item | 1,749 | 0 | 0 |
| unbound | 0 | 0 | 105 |
| **wrong** | **0** | **0** | **0** (37 more if multi-namespace imports must name one target) |
| bound fraction (proposed gate) | 0.942 (≥ 0.95: **fail**; 0.9998 in the Kotlin run below) | 1.000 (pass) | 0.987 (≥ 0.90: pass) |
| client CPU / wall s (median) | 1.58 / 1.04 | 1.39 / 0.69 | 3.67 / 1.66 |
| ... of which interface text parsed | 0 (class files) | 0.68 | 2.62 (stubs + std; std alone ~1.4) |
| baseline CPU s (median; dependency part) | 3.52 (2.34) | 1.41 (0.62) | 47.3 (46.4) |
| interface bytes fetched (median) | 1.8 MiB stubs (3.8% of class entries actually read) | 829 KiB (vs 8.9 MiB node_modules type inputs) | 568 KiB |
| producer: releases, CPU per release (median) | 66, 0.014 s | 368, 0.001 s | 426, 0.013 s (+ 00's rustdoc JSON run, 0.14 s) |
| **dependency files opened / probed** | **0 / 0** | **0 / 0** | **0 / 0** |

Notes:
- **JVM.** The baseline is javac over the real jars plus 00's ClassFacts over every closure jar, which stands in for IntelliJ-style jar indexing. 00's full dependency extraction (36.8 CPU s median) and resolution (8.9 s) are listed per row in the report and not charged to either side.
- **JVM, references with no table item.** 1,437 are Java references into Kotlin-only okhttp 4.12.0: 00's shard has only Kotlin-level names for it. Another 306 are class literals and 6 have a missing owner class.
- **JVM, javac errors** are identical on the truth and client sides. They come from compile-only inputs absent from 00's runtime closures.
- **Rust, by kind.** Every path, type, trait, variant and `macro_rules!` reference binds. The unbound ones are mostly method calls and associated functions that are type-dependent:
  - impls generated by derives (proc macros are never expanded);
  - impls bounded by private traits that rustdoc JSON omits (anyhow's `.context()`);
  - releases with no producer artifact (yanked, or the producer build failed).
- **Rust, comparison rules.** Imports of a name that exists in several namespaces (`use serde::Serialize`) are answered with every same-named item in the producer's re-export table, by a client-only rule. Wrong bindings for links whose truth target is own code or std are also 0; they are reported as `wrong_nondep`.

Proc macros (Rust):
- 15 of 18 configurations have a dependency proc-macro crate in the closure.
- 262 truth links are own-code uses of dependency derive or attribute macros.
- The client never expands them. Uses of derive-generated impls (e.g. `Parser::parse`) appear as unbound method calls.
- How many references bind only after expansion is **unmeasured**: 00 deleted its target directories, so no proc-macro dylibs exist for a probe.

Annotation processors (JVM): both sides run with `-proc:none`, as 00 does. No processor-shaped unresolved names were found.

## Round 2: cheaper JVM interface artifacts (2026-11-16, UNSCORED)

15 found the JVM stub jars to be 1.8 of the client's 2.3 MiB, 0.31 of the
baseline's download against a 0.25 gate. Yet javac read 3.8% of their class
entries. Round 2 publishes two more forms of the same interface, and every run
measures them beside v1 on every configuration:

| Form | Producer | Client |
| --- | --- | --- |
| `jvm-abi-stub-v1` (round 1) | StubJar `abi-v1`, deflated zip | javac over the jars |
| `jvm-abi-stub-v2` (`.stubz`) | StubJar `abi-v2`: v1 minus private and synthetic members, local and anonymous classes, and `SourceFile`; the stub's entries sorted into one zstd-19 frame | verify the sha256, decompress, write a stored jar into the cache, then run javac |
| `jvm-abi-pages-v1` | the same entries cut per package into pages of at most 64 KiB, each compressed with one shared zstd dictionary, plus a directory per release | `PagedJavac`: stock javac via `javax.tools`, behind a file manager that opens a page only when javac reads a class in it |

How `PagedJavac` fetches:
- Round 1 is the dictionary, every directory, and the pages that hold the
  classes the own code imports. The imports are read syntactically from the
  consumer's own files.
- Each later miss is one sequential round trip. The child asks its parent
  (`FETCH`); the parent copies the page out of the published store, verifies
  it and decompresses it.

Every client runs under the same sandbox and open-file audit.

**Corpus revision 1 (`results/20261116T190952Z-93a41fff`, the 12 Java
configurations of round 1).** Medians per configuration:

| | Bytes fetched | Round trips | References and declarations vs v1 | Wrong | Dependency files opened |
| --- | ---: | ---: | --- | ---: | ---: |
| v1 stub jars | 1.82 MiB | 1 | (reference) | 0 | 0 |
| v2 `.stubz` | **0.38 MiB (0.187 of v1)** | 1 | equal in 12 of 12 | 0 | 0 |
| lazy pages | 0.28 MiB (0.26 of it in round 1) | **10 (max 21)** | equal in 12 of 12 | 0 | 0 |

- **Stripping and solid compression together cut the bytes 5.3×** with no
  change in any answer. The abi-v2 stripping removed 4.4k local and
  anonymous classes and 76k private or synthetic members from 20k classes. On
  a v1-sized sample, solid zstd alone gave 4× and abi-v2 a further 1.3×. A
  shared dictionary does not help whole-stub frames.
- **Lazy pages save little and cost round trips.** Half of their bytes are the
  112 KiB shared dictionary. Each miss costs a sequential round trip, because
  javac's reads depend on what it attributed before. Ten round trips at 20 ms
  is 0.2 s, more than the 0.1 MiB saved is worth at 100 Mbit/s (8 ms).
  `.stubz` is the form 15 uses; pages stay a measured alternative.
- Producer: 2.1 MiB of `.stubz` for 66 releases, 6.4 CPU s in total (StubJar
  plus packing).

Since then, Gradle was removed from the experiments by decision (2026-11-16),
and this harness's `javac` (truth and clients) became `elide javac` (Elide
1.6.3's embedded JDK 25 compiler). It loads RoteIndex and OwnDecls, gives
identical occurrences on the fixture, and loads the open-audit shim. The JDK
pin stays for `java` (StubJar, PagedJavac) and the fixture library's own build.
Elide reads the account's `~/.m2` and `~/.elide` whatever `HOME` says, so every
javac run denies both.

## What this implies

- **Spec / data model.** The plan's "analyzer-consumable interface artifact" is needed, and it has to be per-release and per-condition, not per-consumer:
  - JVM: the published jar already is one; a stub jar is a cheaper form of it.
  - TS: the release's own declaration text, plus `package.json`, verified.
  - Rust: a stub-crate / def-map export of the rustdoc-visible interface.

  Interface tables must name **JVM binary names for Kotlin releases**. Without them, 1,437 Java→okhttp references bind correctly but have no table item, which is why the JVM bound fraction is 0.942. Class literals need an item form too (306).
- **Rust rmeta is not a viable published interface.** Exact context equality across the whole closure never held in this corpus.
- **Experiment 15 (headline).** The client side is a *modified analyzer configuration*, not a stock IDE session: a custom javac file manager, a TS CompilerHost, and a rust-project.json over stubs. 15 must state that.
  - Own-code indexing is cheap everywhere. Rust is where it pays: 3.6 CPU s for the client against a 47 CPU s baseline, 46 s of which is dependency work.
  - For TS, CPU is a wash (the checker re-parses interface text). The gain is bytes and never touching registry artifacts. That matches the plan's warning that the TS CPU claim is weak.
  - Proc-macro expansion is Rust's open coverage hole.
- **Unmeasured:**
  - JS consumers (winston, node-red);
  - Rust references needing proc-macro expansion;
  - rust-analyzer over the real dependency sources, which would separate stub losses from rust-analyzer-vs-rustc disagreement;
  - IntelliJ's real jar indexing (00's ClassFacts CPU stands in for it);
  - the non-parsing TS form;
  - build-script-generated own code (tokei, 15 references);
  - repeated timings: every number is a single run on a shared machine.

## Kotlin consumers and JVM items (run `results/20261116T202813Z-ac6d84a9`, JVM only, unscored)

**Route** ([`rote11i/jvm_kotlin.py`](rote11i/jvm_kotlin.py)). The Kotlin
consumers (okhttp, moshi-kotlin, ktor-client-okhttp, clikt) index their own
code with 00's pinned `kotlinc` 2.4.21 (K2) and its `RoteKotlinIndex` plugin
over the same producer stub jars, sandboxed and audited exactly like javac.
The compiler jars and plugin are copied from 00's build at `build` time,
verified against 00's sha256 pins, and are the client's analyzer toolchain.
Ground truth is the same command over the real closure jars. The own unit is
the private component that has a jar and sources jar (the `-jvm` component of
a Kotlin Multiplatform root under Gradle); its KMP source sets are compiled as
fragments reconstructed from the sources jar layout, as in 00. kotlinc stops
after analysis, so stripped method bodies (inline functions included) are
never read. Stubs now keep `*.kotlin_builtins` (kotlin-stdlib's serialized
built-ins, which kotlinc reads from the classpath): without them kotlinc
reported every built-in type as inaccessible (13,365 errors on okhttp's stub
side against 272 in truth), although every reference still matched.

| | Java consumers (4 × 3) | Kotlin consumers (4 × 3) |
| --- | ---: | ---: |
| configurations indexed | 12 | 9 (3 Maven KMP roots are not JVM units) |
| dependency references (truth) | 30,132 | 11,491 |
| bound (in producer table) | 30,126 | 11,489 |
| equal, no table item | 6 | 2 |
| unbound / **wrong** | 0 / **0** | 0 / **0** |
| bound fraction (gate ≥ 0.95) | **0.9998** (was 0.942) | **0.9998** |
| own declarations equal / truth | 16,152 / 16,152 | 6,638 / 6,638 (Kotlin keys, spans, KDoc) |
| client CPU s, median | 2.00 | 3.45 (okhttp 11.2) |
| baseline CPU s, median (own compile + ClassFacts proxy) | 3.55 | 6.37 |
| compiler errors truth / client | identical | identical (okhttp 272 / 272, others 0 / 0) |
| **dependency files opened / probed** | **0 / 0** | **0 / 0** |

- **JVM items.** 00's producer shards now publish the JVM binary names of
  Kotlin classes (`jvm_names`), and a class literal `X#class` is an item of its
  class. The 1,437 Java→okhttp 4.12.0 references and 306 class literals that
  bound without an item are now items; 6 references remain to classes that are
  not public or not exported.
- **Kotlin consumers bind as well as Java ones.** By target kind: 4,622
  `kotlin_function`, 4,509 `kotlin_class`, 1,127 `kotlin_property` (2 to
  internal declarations, no item), 483 constructors, 404 enum entries, 181
  type aliases, and 165 Java members of Java libraries.
- **Maven KMP roots** (okhttp, ktor-client-okhttp and clikt under Maven): Maven
  resolves the KMP root coordinate to a klib-metadata jar with no class files,
  and its closure to other root jars. No JVM compilation exists to index, on
  either side; reported, not indexed.
- **Unmeasured:** entries read per jar (kotlinc maps whole jars; javac's
  `-verbose` has no kotlinc counterpart), a Kotlin IDE baseline, and Kotlin
  consumers whose builds run compiler plugins (kotlinx.serialization,
  Compose): their generated declarations would need the plugin on the client.

## Merged code on corpus revision 3 (run `results/20261117T004245Z-3ed35535`, JVM only, UNSCORED)

First run after the Kotlin and Gradle-removal merges (commit `3ed3553`, dirty
tree), on 00's Maven/Elide corpus revision 3 build. It predates the 00
closure fixes of 2026-11-17 (POM parent dependencies, no-POM fallback without
the root; 00/jvm README), so units in jib-core, ktor-client-okhttp,
springdoc, swagger-parser, grpc-netty and s3-transfer-manager were extracted
on the old closures.

- **Java:** 25 configurations; 226,884 of 226,907 dependency references bound
  (23 equal with no table item), 0 wrong, 0 unbound; own declarations
  323,604 / 323,604 equal; dependency files opened 0 (probed 0); client CPU
  median 1.20 s.
- **abi-v2 stubz:** median 0.51 MiB against 3.50 MiB for v1 (ratio 0.167);
  lazy pages median 0.379 MiB over a median of 12 sequential round trips; 0
  wrong.
- **Kotlin:** all 10 Kotlin configurations are indexed under Maven/Elide,
  including okhttp, ktor-client-okhttp and clikt (Maven KMP roots now reach
  their `-jvm` jar through 00's linkage facts); 11,970 of 11,972 bound, 0
  wrong, dependency files opened 0.

## Layout

```
config/interface-v1.toml    draft contract: definitions, ground truth, verdicts, proposed gates
corpus/ts-consumer-sources.toml   sha256 of the TS consumers' source tarballs (pinned on first fetch)
audit/openlog.c             DYLD open/stat interposer (dependency-file audit)
rote11i/harness.py          allowlisted env, measured runs, sandbox profile, open-log classifier
rote11i/report.py           results/<utc>-<commit>/{summary.json,report.md,<eco>.json}
rote11i/jvm.py   jvm/src/rote11/jvm/{StubJar,OwnDecls}.java
rote11i/jvm_kotlin.py  Kotlin consumers: kotlinc over the same stubs (00's pinned compiler and plugin)
rote11i/ts*.py   ts/indexer.cjs (truth, client and producer modes), ts/fixtures/
rote11i/rust*.py (plan, stubs, scip decoder, truth parser, rmeta analysis), rust/fixture/
tests/                      unit tests (hand-computed expectations)
build/  results/            ignored (see .gitignore)
```
