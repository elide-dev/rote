# Kythe as a precomputed cross-reference index (draft, UNSCORED, 2026-11-17)

Added by owner decision on 2026-11-17. Kythe (kythe.io, Apache-2.0) is an existing index format
built ahead of time: extract a compilation (kzip), index it to a graph of entries, merge entries,
build serving tables, query them. This is the first working increment for **Java**: code in
[`rote15/kythe/`](../rote15/kythe/), pins in
[`config/baseline-kythe-v1.toml`](../config/baseline-kythe-v1.toml), raw output in
`results/kythe-20261117-gjf/` and `results/kythe-20261117-jib/` (git-ignored). Not integrated
into `baselines.py` or the report (see "Proposed integration").

**All timings are single runs on a shared machine.** During at least jib-core's precomputed run, the IntelliJ
baseline worker was running IntelliJ IDEA at up to 12 cores. Steps run sequentially; extraction
and indexing were run under `nice -n 10`. Everything is UNSCORED.

## Tools (pinned; all run natively on macOS arm64)

| Piece | Version / source | Digest |
| --- | --- | --- |
| Kythe release tarball | v0.0.76, `https://github.com/kythe/kythe/releases/download/v0.0.76/kythe-v0.0.76.tar.gz` | sha256 `eea430f7563db805c99e4d1a427ca60d7aef01cec7669986529cfe2c26296356` (matches the release's `.sha256` asset) |
| `javac_extractor.jar`, `java_indexer.jar` | from that tarball, run on Corretto 25.0.4.8.1 (15's JDK) | – |
| `write_tables`, `kythe` (query CLI), `entrystream` | the tarball's copies are Linux x86_64 only, so these were built from source at tag v0.0.76 (commit `26056edfc953b5d4ea0ed8e94db072caa7f7d4c7`) with `mise exec go@1.26.10 -- go build`, `CGO_ENABLED=1` | – |
| LevelDB (cgo dependency of the serving tables) | 1.23 source, `https://github.com/google/leveldb/archive/refs/tags/1.23.tar.gz`, static, built with CMake/Ninja into `build/kythe/leveldb` | sha256 `9a37f8a6174f09bd622bc723b55881dc541cd50747cbd08831c2a82d620f6d76` |
| brotli, zstd (cgo) | Homebrew's installed brotli 1.2.x and zstd 1.5.7 (not pinned; the Go build links them) | – |

No Docker or emulation was used, so every timing below is native.

Build commands (from `build/kythe/src/kythe`, a `git clone --depth 1 --branch v0.0.76`):
`GOPATH=…/build/kythe/gopath GOCACHE=…/build/kythe/gocache GOFLAGS=-mod=mod GOPROXY=https://proxy.golang.org,direct CGO_ENABLED=1 CGO_CFLAGS="-I…/build/kythe/leveldb/include -I/opt/homebrew/include" CGO_LDFLAGS="-L…/build/kythe/leveldb/lib -L/opt/homebrew/lib -lc++" mise exec go@1.26.10 -- go build -o …/build/kythe/bin/<tool> ./kythe/go/serving/tools/<tool>`
(and `./kythe/go/platform/tools/entrystream`). A `CGO_ENABLED=0` build fails: write_tables needs LevelDB through levigo.

**Kotlin: unsupported.** The v0.0.76 release ships `java_indexer.jar` (Java source) and
`jvm_indexer.jar` (class files only: JVM-level nodes, with no source anchors and no references from
Kotlin code). It has no Kotlin extractor or indexer. In the source tree, "kotlin" appears only as a
language enum (`kythe/proto/schema.proto`) and in one sentence of the JVM indexer's DESIGN.md. The
four Kotlin consumers and the Kotlin-level declarations of mixed closures are therefore unanswerable
(retrofit, the Java consumer with Kotlin dependencies, would get none of its declaration queries).

## How it is run

Commands (from `experiments/15-time-to-ready`):

```
uv run python -m rote15.kythe ready  <run> --mode cold|precomputed --out results/kythe-…
uv run python -m rote15.kythe answer <run> --mode cold|precomputed --out results/kythe-…
uv run python -m rote15.kythe crossver <run> --out results/kythe-…     # question C; needs both modes
uv run python -m rote15.kythe.summary results/kythe-…
```

- **Inputs** (read-only): 15's kits (the consumer's own sources: `build/kits/jvm/<run>/clone`),
  00's resolution for the configuration (`00-useful-coverage/jvm/build/runs/<run>/resolution.json`:
  closure jars and sources jars, the same inputs as 15's JDT LS session), 00's producer records
  (`producer/facts/producer.json`: each release's producer classpath for its `--release 21`
  variant; jars from 00's Maven `build/m2`), 15's query set and own-code truth.
- **Compilation.** One compilation per release (every `.java` in its sources jar except
  `module-info.java`), `--release 21 -encoding UTF-8 -proc:none -implicit:none`. The consumer's
  own code is compiled the way 15's own-code truth was compiled, against its closure. google-java-format
  has 221 javac errors (internal `com.sun.tools.javac` imports, not exportable with `--release`), as in
  the truth run.
- **VNames.** Corpus = the Maven release, `group:artifact:version`. The extractor names class files
  read from a Maven jar this way. Sources are given the same corpus and their sources-jar path. The
  consumer's files are corpus `consumer`. A reference from the consumer into `guava` therefore
  carries the same ticket as the definition indexed from guava's sources jar, and they join. Checked:
  every reference query joins across compilations.
- **cold**: own code plus every closure release with a sources jar, each extracted and indexed by the
  consumer against the consumer's closure. Then concatenate the entry streams, `write_tables`, query.
- **precomputed**: each release extracted and indexed once, against its own producer classpath, and
  stored zstd-19-compressed under `build/kythe/pre/<release>/` (the producer side, not charged to the
  consumer). The consumer extracts and indexes its own code, obtains and decompresses the entry
  streams of its closure, concatenates them, runs `write_tables` and queries.
- **Queries** go through the `kythe` CLI on the LevelDB serving tables (`-api <dir> -json`):
  - **declaration**: `decor --span <line>` on the declaring file. 15's JDT rule is applied: the line
    or ±1, and a `defines/binding` anchor whose text is the name. Doc lookup: `kythe docs` returns
    nothing on write_tables' (non-Beam) tables. Docs are reached through the graph API instead: an
    incoming `documents` edge from `edges`, then the `/kythe/text` fact from `nodes`. A declaration is
    credited when the node is found and doc text is returned where the truth has docs.
  - **references / own**: `decor` at the first truth site gives the ref anchor at that column (0- or
    1-based, as 15's `anchor_col`). Then `xrefs --references=all` on its target. Every truth
    (file, line) must be in the result; extra results are allowed.
  - **prefix: no equivalent.** Open-source Kythe has no name or prefix search. The `identifier`
    service takes an exact qualified name, and `write_tables` does not build its table (an
    `identifier` query returns nothing). Counted as unanswered.
  - Kythe makes no completeness claim, so "wrong" is not assignable. Any answer that lacks a truth
    site is counted missing.

## A and B: time to ready and answers

TTR = the sequential sum of measured local steps, plus answering the set, plus modeled transfer
(15's broadband model: 20 ms RTT, 100 Mbit/s; round trips = 15's JDT LS POM depth + 1, and one more
for entry streams in precomputed mode), plus 00's recorded Elide resolution wall. "obtained" is
what the consumer downloads: cold = jars + sources jars + POMs (as JDT LS); precomputed = jars
(still needed to compile its own code) + POMs + the closure's zstd entry streams. RSS is the peak
of any single step.

| Configuration | Mode | own wall / CPU s / RSS MiB | dependency wall / CPU s / RSS MiB | merge + write_tables wall / CPU s / RSS MiB | queries s | modeled transfer s | resolution s | TTR s | obtained MiB | tables MiB | decl / refs / own correct | prefix |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| google-java-format-1.37.0 (8 releases, guava 33.6.0-jre) | cold | 5.1 / 17.7 / 638 | 39.1 / 91.7 / 931 | 17.9 / 25.9 / 931 | 1.8 | 0.54 | 0.07 | 64.5 | 5.7 | 1,037 | 9/10 / 5/5 / 3/5 | no equivalent (5) |
| google-java-format-1.37.0 | precomputed | 4.4 / 17.1 / 669 | 0.4 / 0.3 / 14 (decompress) | 17.8 / 25.2 / 926 | 2.1 | 2.86 | 0.07 | 27.6 | 33.2 | 1,038 | 9/10 / 5/5 / 3/5 | no equivalent (5) |
| jib-core-0.28.2 (30 releases) | cold | 7.0 / 21.3 / 587 | 167.8 / 487.5 / 896 | 75.0 / 95.8 / 1,231 | 2.0 | 1.81 | 0.24 | 253.9 | 19.9 | 3,586 | 10/10 / 5/5 / 5/5 | no equivalent (5) |
| jib-core-0.28.2 | precomputed | 5.9 / 22.1 / 674 | 1.5 / 1.1 / 14 (decompress) | 60.8 / 78.4 / 1,292 | 1.7 | 10.35 | 0.24 | 80.5 | 121.5 | 3,532 | 10/10 / 5/5 / 5/5 | no equivalent (5) |

Producer side (precomputed mode, once per release, not charged to the consumer; summed over the
releases each closure needs): google-java-format 7 releases, 91.0 CPU s, 36.3 s wall, entries
631 MiB raw / 29.6 MiB zstd-19; jib-core 29 releases, 460.9 CPU s, 157.3 s wall, 2,487 MiB raw /
110.5 MiB zstd-19. `listenablefuture:9999.0-empty…` has no sources jar and is "not produced" in both
modes (Kythe has no way to say so to a client; its absence is just an absence). Some cold and
producer compilations exit 1 with javac errors (jib-core cold: jackson-core, google-auth-library-oauth2-http,
auto-value-annotations, commons-logging, opencensus-api, commons-compress, mostly optional dependencies
absent from the classpath); the extractor still writes a kzip and the indexer indexes what javac attributed.

For comparison, 15's run of 2026-11-17 (`results/20261117T022210Z-9dd1884f`, same machine, other
load): google-java-format, Rote tier 1 TTR cold broadband 1.71 s, JDT LS 7.27 s (18/25 answered),
download 5.74 MiB. jib-core: Rote 2.05 s, JDT LS 9.32 s (18/25), download 19.93 MiB.

**Answers.** On the 20 queries that have a Kythe operation, cold and precomputed give the same
answers for both consumers. Per consumer, of 25 queries: google-java-format 17 correct (declaration
9/10, references 5/5, own 3/5), prefix 0/5 (no equivalent); jib-core 20 correct (declaration 10/10,
references 5/5, own 5/5), prefix 0/5. No query has a "wrong" verdict (see above for why it is not assignable).
Misses: `ForwardingDeque#pollLast` (truth line 109 is the `@CanIgnoreReturnValue` line; the name is on
111, outside 15's ±1, the same rule JDT LS is held to); own-code `ImmutableList` 1 of 183 sites and
`Range` 2 of 99 sites: google-java-format files with javac errors (internal javac types), where
Kythe's indexer emitted no ref anchor at `ImmutableList.copyOf(annotatedTypeTree.getAnnotations())`
and at `yield Range.closedOpen(...)`; 15's javac truth plugin records them. Doc text was returned for
every declaration whose truth has docs (7/7 and 5/5). Per-query latency through the CLI: median
0.08 s, max 0.27 s. JDT LS answered 18/25 for each of these configurations in 15's run; Rote 25/25.

**What scales with the closure rather than with the queries.**
- cold: extraction and indexing of every closure release (dependency column). This is all of the
  work the queries would not need: 39.1 s wall / 91.7 CPU s for google-java-format, 167.8 s wall /
  487.5 CPU s for jib-core's 29 releases.
- both modes: the merge and `write_tables`, over the whole closure's entries. 17.8 s for
  google-java-format, 61–75 s for jib-core. It produces 1.0–3.5 GiB of LevelDB tables. No query can be
  answered before it finishes: Kythe's serving tables are built in one batch and are not incremental.
- precomputed: the bytes obtained grow with the closure. Every release's entry stream is fetched
  whole, whatever the queries touch: 29.6 MiB zstd for google-java-format (guava alone is 27.5 MiB) and
  110.5 MiB for jib-core,
  against Rote's ~1 MiB per configuration. Decompression grows with it too (631 MiB raw for
  google-java-format). With modeled transfer, precomputed is 2.3x (google-java-format) to 3.2x
  (jib-core) faster than cold, but 3.8x / 8.6x slower than JDT LS's TTR (on its 18/25) and 16x / 39x slower
  than Rote tier 1, using 15's 2026-11-17 numbers. The fixed
  cost of building the serving tables dominates.
- Own-code extraction and indexing scale with the consumer's own code. Each query takes 0.05–0.27 s
  through the CLI, which reopens LevelDB on every call.

## C: cross-version references in precomputed mode

Method: `rote15.kythe crossver` takes each closure release whose producer classpath (00's
`producer.json`, `--release 21` variant) differs from the consumer closure. It compares the release's
reference edges (`/kythe/edge/ref*`, anchor = file + byte span + edge kind) as indexed cold (against
the consumer closure) and as precomputed (against the producer classpath), anchor by anchor. Then it
asks both sets of tables for the cross-references of each moved target, using the ticket the
consumer sees (the consumer-version ticket, the one its own code's `decor` gives). An extra probe
(`results/kythe-20261117-jib/wrongjoin.json`) asks whether each moved precomputed target has a
definition in the merged precomputed tables.

**google-java-format.** `guava:33.6.0-jre` was produced against `error_prone_annotations:2.47.0`
and `jspecify:1.0.0`; the consumer has 2.50.0 and 1.0.1. Of guava's 239,411 reference anchors,
232,392 have the same target both ways. **7,019 point at a release the consumer does not have**:
4,916 to `jspecify:1.0.0`, 2,103 to `error_prone_annotations:2.47.0`. All have the same signature
as the consumer-version target. The other 6 releases' producer classpaths only lack jars the consumer
has, and their anchors are 100% identical. Asked about `org.jspecify.annotations.Nullable` (1.0.1):
cold returns 4,061 guava sites, precomputed 0. `CanIgnoreReturnValue` (2.50.0): 1,022 vs 0.
`LazyInit`: 160 vs 0. `DoNotCall`: 148 vs 0.

**jib-core** (29 releases; 492k anchors compared over the 10 releases that differ in any way):

| Release | Producer-only classpath entries | Anchors (cold) | same target | same signature, other version | different signature | one side only |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| httpclient 4.5.13 | httpcore 4.4.13 (consumer: 4.4.15) | 63,781 | 53,855 | 9,681 | 245 | 0 |
| google-auth-library-oauth2-http 1.10.0 | guava 31.0.1-android, error_prone 2.7.1, checker-qual 3.12.0, checker-compat-qual | 16,838 | 16,153 | 601 | 84 | 0 |
| guava 32.1.2-jre | j2objc-annotations 2.8 (consumer: 1.3, older) | 238,453 | 238,186 | 267 | 0 | 0 |
| google-http-client 1.42.2 | guava 30.1.1-android, error_prone 2.5.1, checker-compat-qual | 23,363 | 23,231 | 116 | 16 | 0 |
| opencensus-contrib-http-util 0.31.1 | guava 29.0-android, error_prone 2.3.4, checker-compat-qual | 1,915 | 1,808 | 100 | 7 | 0 |
| auto-value-annotations 1.9 | none (consumer has more) | 22,178 | 19,600 | 1,339 (other corpus) | 1,239 | 48 |
| opencensus-api 0.31.1 | none | 14,020 | 13,535 | 0 | 485 | 0 |
| commons-compress 1.26.0 | none (producer classpath is commons-io, commons-lang3; asm, commons-codec, xz are optional) | 110,377 | 109,606 | 0 | 745 | 38 |

Probes (consumer-version ticket, sites from that release; cold vs precomputed): httpcore 4.4.15
`Args` method, 593 vs 0 and 421 vs 0, and `HttpHost`, 333 vs 0, from httpclient. j2objc 1.3
`WeakOuter`, 121 vs 0, from guava. guava 32.1.2 `Preconditions` method, 64 vs 0, from
google-auth-library-oauth2-http. asm 9.9 `Label`, 47 vs 0, from commons-compress. In every probe, the
precomputed side returns 0 of the release's sites and still returns the sites from other compilations.

What happened to the moved anchors in precomputed mode (`wrongjoin.json`):
- **Version skew (producer has another version of the dependency):** the reference keeps the producer
  version's ticket, e.g. `httpcore:4.4.13` (9,704 anchors) or `guava:31.0.1-android` (668). That
  ticket has no node, file or definition in the consumer's tables, so the reference is **detached**:
  it does not join, nothing is wrong, and nothing is reported.
- **Jar missing on the producer classpath (optional dependency the consumer has):** javac could not
  resolve the type. The reference goes to a node with no corpus or corpus `other` (commons-compress
  289, auto-value-annotations 2,254, opencensus-api 485), which is again detached. Or javac resolved
  a method with an erroneous parameter type, so the method node gets another signature: 436
  commons-compress anchors (e.g. `verifyChecksum`, `checksum`, `read` in
  `FramedLZ4CompressorInputStream`, and `harmony/pack200`) join a node that *has* a definition, the
  release's own method under its producer-side signature. Inside the precomputed release this is
  consistent: definition and references agree. But the consumer compiles against its closure and
  names that method differently, so its own references to it would not join the release's definition.
  In these runs this was not exercised by a query. auto-value-annotations: 6 such anchors; 318 point to
  a closure corpus ticket with no definition.
- **Joined to the wrong thing:** not observed. Every moved anchor either keeps a ticket the consumer
  does not have, or joins the release's own differently-signed definition. No anchor moved to a
  *different* defined symbol of another release. The 2,821 "different signature" anchors are
  unresolved-on-one-side cases, not a different overload chosen.
- Totals for jib-core: 15,011 of ~492k anchors moved (3.0%), across 8 of 29 releases.
  google-java-format: 7,019 of 257k (2.7%), in 1 of 7. The query set's 10 reference and own queries
  did not land on any of them, so A and B show no difference between the modes.

**Nothing tells the consumer.** `write_tables` logs nothing about it (its log is the same 315 bytes in
both modes). The ticket the entries point at, `kythe://org.jspecify:jspecify:1.0.0?…`, is
dangling in the merged tables: `nodes` returns no facts, there is no file under that corpus, and no
definition. Yet `xrefs` on it returns the 4,778 references. The references are not lost: they hang
off a node that names a release the consumer does not have. A client asking about the
`Nullable` it can see (the 1.0.1 ticket, the one its own code's `decor` gives) gets 0 of
guava's 4,061 sites in precomputed mode, against 4,061 in cold mode. It gets no signal that any are
missing. In Rote's terms, these references are neither bound nor reported unbound. They silently
fall out of the closure-wide answer. The signatures are identical in every moved anchor here. So a
corpus without the version (`group:artifact`) would have joined them, but blindly: Kythe has no
check that the member exists in, or resolves the same way against, the consumer's version. That is
the question Rote's link step and 11's witnesses answer. That case (a different signature, or
a member missing in the consumer's version) did not occur in these two configurations, so it is
unmeasured here.

## Proposed integration (not done)

- A `kythe` side in `baselines.py`'s JVM path, per Java configuration (Kotlin consumers recorded as
  unsupported). It would run `consumer.ready` in both modes, then `answers.answer`, and record the
  steps as baseline stages: cold (JDT-equivalent) and precomputed (registry-equivalent; the producer
  cost reported separately, as 00's producer cost is for Rote).
- TTR in 15's terms: Kythe is not lazy. Every query's answer time is the end of `write_tables` plus
  its own latency, so `sessions.drive` is not needed. A long-lived `http_server` (or one `kythe`
  process) would remove the per-query LevelDB reopen. It is not built yet; it needs the same cgo build.
- `make build` would need the Go/cgo tool build, the LevelDB build, and a pinned Homebrew-free
  brotli/zstd. Or it could vendor the Go tools as prebuilt binaries with digests. Download ~354 MB
  tarball once.
- Report Q_both against Rote and JDT LS. Prefix stays "no equivalent". Add question C's counts as a
  standing row ("references silently detached by version skew").
- Cost: guava-sized closures make `write_tables` produce GiB-scale tables. The suite's disk budget
  needs checking before running all 9 Java configurations (hibernate-core, spring-boot and
  springdoc have bigger closures than jib-core).

## Open / needs Sam

- Whether the precomputed mode's corpus naming should be versioned (what was run: honest, but
  detaches references on version skew) or versionless (joins blindly). Kythe leaves this to the
  deployer. The draft config records `corpus_scheme = "versioned"`.
- Whether to accept Homebrew's brotli/zstd as cgo inputs, or to pin them too.
- Whether `wrong` should be assigned to Kythe at all. It makes no completeness claim, so this increment
  counts every shortfall as missing.
