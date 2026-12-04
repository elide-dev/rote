# Apache NetBeans's Java LSP server as a second JVM baseline (draft, UNSCORED, 2026-12-03)

Added at the owner's request (2026-12-03). The baseline is the IDE's own Java language
server (`java.lsp.server`, the module the "Apache NetBeans Language Server" VS Code
extension drives), run inside a stock NetBeans 32 distribution with no window system,
over the same query set and the same lenient checks as JDT LS. Code in
[`rote15/netbeans.py`](../rote15/netbeans.py); pins in
[`config/evaluation-v1.toml`](../config/evaluation-v1.toml) `[tools]`; wired into
`baselines.run_extras`, `run.py` and the report as a **further baseline** beside JDT LS
(the gates still use JDT LS).

**Run on the corpus on 2026-12-04** (`results/20261204T012042Z-ed5373f0`, the 9 Java
configurations, cold and warm, 2 repetitions; see "Corpus run" below). The session was
first verified end to end on a synthetic one-dependency inventory
(`org.graalvm.polyglot:polyglot:25.4.4.1.1` with its sources jar, from a local Maven
repository; "Smoke results" below). Every number here is from a shared laptop and is
UNSCORED.

## Corpus run (2026-12-04, UNSCORED; `results/20261204T012042Z-ed5373f0`)

Medians over the 9 Java configurations (the 4 Kotlin consumers are unmeasured for both
language servers). "Q_both" = queries both the baseline and Rote tier 1 answer.

| Side | Answered (all / decl / prefix / refs / own) | TTR cold broadband / far / lan | TTR warm | CPU s | vs Rote tier 1, TTR cold (min–max) | Q_both of 225 |
| --- | --- | --- | ---: | ---: | --- | ---: |
| Rote tier 1 | 1.00 / 1.00 / 1.00 / 1.00 / 1.00 | 2.33 / 2.68 / 2.19 | 2.18 | 2.13 | – | – |
| JDT LS | 0.60 / 0.77 / 0.33 / 0.38 / 0.78 | 10.20 / 11.90 / 8.48 | 8.25 | 34.28 | 4.0× (0.2–6.9) | 136 |
| NetBeans LSP | 0.63 / 0.76 / 0.33 / 0.64 / 0.67 | 19.39 / 21.49 / 17.76 | 18.01 | 69.18 | 7.7× (0.4–13.6) | 142 |

Per configuration (answered of 25; TTR(Q_both) cold broadband / warm in seconds; CPU
of the cold session; Rote tier 1 cold TTR for scale):

| Configuration | NetBeans answered | NetBeans TTR cold / warm | NetBeans session cold s | NetBeans CPU s | JDT LS answered | JDT LS TTR cold / warm | JDT LS CPU s | Rote t1 cold |
| --- | ---: | --- | ---: | ---: | ---: | --- | ---: | ---: |
| google-java-format-1.37.0 | 21 | 17.60 / 18.01 | 21.28 | 69.18 | 18 | 7.56 / 6.87 | 28.69 | 2.33 |
| jib-core-0.28.2 | 21 | 19.39 / 17.47 | 22.26 | 66.85 | 19 | 10.12 / 8.25 | 34.28 | 2.52 |
| retrofit-3.0.0 | 2 | 13.02 / 12.48 | 18.18 | 48.69 | 7 | 6.30 / 5.71 | 23.23 | 1.19 |
| swagger-parser-v3-2.1.48 | 19 | 16.96 / 16.01 | 20.15 | 62.69 | 15 | 8.79 / 7.91 | 31.19 | 2.64 |
| hibernate-core-7.4.16.Final | 14 | 84.75 / 80.67 | 137.05 | 272.27 | 10 | 31.02 / 28.00 | 76.25 | 194.64 |
| s3-transfer-manager-2.58.0 | 18 | 29.75 / 27.16 | 28.08 | 89.03 | 18 | 12.56 / 10.02 | 39.43 | 2.18 |
| spring-boot-4.1.2 | 19 | 20.35 / 19.66 | 23.12 | 71.57 | 19 | 10.26 / 9.02 | 37.90 | 6.18 |
| springdoc-openapi-starter-webmvc-api-3.1.1 | 13 | 17.52 / 14.24 | 19.13 | 62.96 | 12 | 11.17 / 7.55 | 27.69 | 1.61 |
| grpc-netty-1.85.1 | 15 | 20.60 / 19.17 | 24.50 | 79.28 | 18 | 10.20 / 8.76 | 34.97 | 2.23 |

Reading, with the same lenient checks for both servers:

- **Coverage.** NetBeans answers slightly more queries than JDT LS (142 vs 136 of 225
  on Q_both): the same declarations and the same prefix misses (its `workspace/symbol`
  is types only, so member-name prefixes are unanswered), clearly more dependency
  references (0.64 vs 0.38 of the references queries: its reference search over
  opened sources-jar entries finds the sites JDT LS misses), fewer own references
  (0.67 vs 0.78, all of the difference in retrofit, below).
- **Time to ready.** About twice JDT LS's: median 19.4 s cold against 10.2 s, 18.0 s
  warm against 8.3 s, and twice the CPU (69 s against 34 s per session). Cold and warm
  are alike for both: each session starts from an empty workspace, and NetBeans's
  start-up without the window system (3 s to the port) and its classpath scan
  (JDK + every dependency jar, until `Indexing completed.`) are the same every time.
  The `cachedir` kept between sessions, NetBeans's real warm start, is the restart
  session of the second run (below).
- **hibernate-core** (32.8 MiB closure): 85 s to the last answer, a 137 s session,
  272 CPU-s. JDT LS: 31 s / 76 CPU-s. (Rote's 195 s there is its own-code javac of
  hibernate, not dependency work.)
- **retrofit** answers 2 of 25: every own-references query returns an empty result
  (`textDocument/references` on the own-code anchor finds 0 sites where JDT LS finds
  all of them), the dependency-references anchors resolve to no definition, and the
  10 declarations are Kotlin-level members of Kotlin libraries (okio, okhttp,
  kotlin-stdlib), which neither server can place in Java sources. The empty own
  references are unexplained: retrofit's own tree is Java (54 files) and its
  classpath is mostly Kotlin libraries, so a classpath or indexing problem in
  NetBeans's Maven project model is the likely cause. Not investigated.
- **Unanswered otherwise** (cold, first repetition): 15 dependency references and 6
  own references with "no definition at anchor" (`textDocument/definition` on the
  anchor returned nothing, mostly in hibernate and springdoc), 4 declarations whose
  hover came back without contents, 4 Kotlin-level declarations.
- **Process.** Every session ended with the JVM gone within the 20 s grace period
  given to NetBeans 32's `exit` (see finding 4) or by the launcher's kill; no process
  was left behind across 36 sessions.

Conditions: a 10-core, 16 GB laptop kept awake with `caffeinate` (an earlier run of the
same tree, `results/20261203T190519Z-ed5373f0`, gave the same NetBeans and JDT LS
figures but ran while the machine slept between sessions, and without 16's demand
store, so Rote answered own queries only there; it is superseded).

## Tool (pinned)

| Item | Value |
| --- | --- |
| Distribution | Apache NetBeans 32 (released 2026-11-16), local install `/Applications/Apache NetBeans.app/Contents/Resources/netbeans` (`[tools] netbeans_home`, override `ROTE15_NETBEANS_HOME`) |
| Build id | `32-fc5046fd498585541bc4319289bacced991054ec` (`OpenIDE-Module-Build-Version` of `java/modules/org-netbeans-modules-java-lsp-server.jar`; `make check` verifies it) |
| Download fallback | `https://downloads.apache.org/netbeans/netbeans/32/netbeans-32-bin.zip`, sha512 `f4a7e658…3f0c24` (the published `.sha512`), extracted by `make build` into `build/tools/netbeans/32/` when no local install is found. Not exercised here (a local install was present). |
| JDK | the session's `java` (mise's Corretto 25 in the experiment), resolved to its `java.home` through launcher shims and passed as `--jdkhome` |
| Protocol | lsp4j 0.24.0 inside NetBeans; the experiment's stdlib client ([`lsp.py`](../rote15/lsp.py)), now with a loopback-socket transport |

## How the server is started

```
platform/lib/nbexec --jdkhome <jdk> --branding nb --clusters <nb:ide:extide:java:…>   # every cluster but ergonomics
    <netbeans_default_options from etc/netbeans.conf>
    --userdir <work>/userdir --cachedir <work>/cachedir --nogui --nosplash
    -J-Djava.awt.headless=true -J-Duser.home=<work>/home
    --start-java-language-server=listen:0
```

Findings that shaped this (all from NetBeans 32's binaries and sources):

1. **Features on demand must be off.** The IDE's `ergonomics` cluster keeps every Java
   module disabled until a Java project is opened through the IDE. With it,
   `--start-java-language-server` is listed by `--help` but reported as
   `Unrecognized option` and the IDE exits (status 50346). Passing `--clusters` without
   that cluster (which is how `nbexec` sets `-Dnetbeans.dirs`) enables the Java cluster
   at startup; the owner confirmed this is the intended knob.
2. **Connection.** The option takes `stdio`, `listen:<port>` or `connect:<port>`
   (`ConnectionSpec`). `listen:0` binds a loopback port and prints
   `Java Language Server listening at port N` on stdout; the client connects there.
   stdio would share the launcher's stdout with the IDE's startup output.
3. **`nbcodeCapabilities` are required.** NetBeans 32 answers `initialize` with
   `Internal error` (a NullPointerException in `NbCodeClientCapabilities.get`) when the
   initialization options carry no `nbcodeCapabilities` element. The session sends the
   VS Code extension's set (`wantsJavaSupport: true`, `wantsGroovySupport: false`,
   command prefix `nbls`, configuration prefixes `netbeans.`/`java+.`). A patch making
   them optional (defaults when absent) was made in the owner's NetBeans checkout
   (`java/java.lsp.server/src/org/netbeans/modules/java/lsp/server/protocol/NbCodeClientCapabilities.java`,
   uncommitted); the session keeps sending them so it also works on the released build.
4. **`exit` does not always end the process.** `LanguageServerImpl.exit` calls
   `LifecycleManager.exit`. With a task still pending at that moment (in the smoke:
   the "Background scanning of projects" progress of the Maven project), the
   core.execution on-stop hook tries to show the "pending tasks" dialog; without a GUI
   that throws (headless: `Fontconfig head is null` here) or would block, and the
   exception counts as a refusal to close, so the IDE stays up with the client gone.
   With nothing pending, `exit` ends the JVM within about a second. Fixed in the owner's
   NetBeans checkout: without a GUI the hook waits until the pending tasks have finished
   (keeping the event queue running) instead of asking, a throwing on-stop hook is no
   longer a veto, and `--nogui` skips the exit dialog like headless does. Verified
   against a patched copy of NetBeans 32: the scan is waited for, then the JVM exits
   (3 s after `exit` in the smoke). The session gives the server 20 s to exit by itself
   after reading the launcher's descendants' CPU time from `ps`; the released build does
   not, and is then killed (`lsp.kill_tree`).
5. **No `$/progress`.** Scanning reports no work-done progress to this client; the
   server sends `window/showMessage` `Indexing completed.` (type Info) when the scan is
   done. The session treats that message as "started" for the quiet rule, like JDT LS's
   `ServiceReady`. Headless start-up logs a `java.awt.HeadlessException` from the Apple
   menu module and a `Fontconfig head is null` error from the progress status line;
   both are harmless here.

## Project model: Maven

By the owner's choice (NetBeans's Java support works best with Maven projects):

- `pom.xml` lists **every component of 00's resolved closure as a direct dependency at
  its exact version** (classifier kept), compiler release = the configuration's JVM. This
  is the Maven form of JDT LS's flat `.classpath`: the closure NetBeans sees is 00's, not
  a re-resolution of the root's POM. Transitive information is not needed, so a missing
  or unreadable POM in the local repository costs a warning, not a dependency.
- The consumer's own sources are copied to `src/main/java` (own-code truth paths are
  mapped under it).
- `<work>/home/.m2/settings.xml` sets `<offline>true</offline>` and `localRepository`
  to the Maven-layout repository that holds the closure's jars (00's Elide repository
  for the `elide-jvm21` configurations, derived from the artifact paths); components
  outside that root are counted and reported (`components_outside_repository`).
- NetBeans resolves the project with its embedded Maven **in-session**, so resolution
  is measured, not charged from 00's record (`charges_resolution = False`;
  `report.baseline_side` skips 00's resolution wall/CPU for this baseline, unlike JDT
  LS). The cold download model (bytes, round trips) applies as for JDT LS.
- Sources jars present in the local repository are attached by NetBeans itself:
  definitions resolve to `jar:file:<x>-sources.jar!/<path>` URIs.

An earlier smoke used an Ant-based J2SE project (`nbproject/project.xml`,
`file.reference`/`source.reference` properties): it worked the same way, but the IDE
writes `build.xml`, `build-impl.xml` and `private/` into the project; Maven is cleaner.

## Query mapping (same checks as JDT LS)

| Kind | Request | Note |
| --- | --- | --- |
| declaration | `textDocument/documentSymbol` on the declaring sources-jar entry, the member at the truth line ±1, then `textDocument/hover` at it | The server answers hover, document symbols and definition on a `jar:` URI only after `textDocument/didOpen` with the entry's text, which the session reads from the sources jar. Hover carries the Javadoc. Units without a sources jar are unanswered (JDT LS reads class files instead) |
| prefix | `workspace/symbol` with the prefix, every truth leaf among the names | Types only, like JDT LS on binaries: `newBuilder` or `asInt` return no methods; `Polyglot` returns the three polyglot types (and JDK types from `nbjrt:` roots) |
| references | definition at the first truth site (anchor in the sources jar), then `textDocument/references` at it; every truth `(jar, file, line)` must be in the result | Results inside dependencies come back as positions in the **sources jar** (mapped to the binary jar's name for the site key); own code as `file:` URIs. Find usages of `polyglot.Context` returned 31 sites: the consumer's 5 and 26 inside `Engine.java` of the sources jar, i.e. closure-wide usages are found |
| own | the same, anchored at the consumer's own use | |

## Which startup is measured

[Startup](https://wiki.apidesign.org/wiki/Startup) classifies an application's
start by what is already cached. The same classification applies to a language
server opening a project, and it says which of experiment 15's sessions is
comparable with Rote's premise (the dependency indexes are precomputed and
published, so a consumer's machine never computes them):

| Startup case (Startup essay) | What is cached | Experiment 15 session | Rote's counterpart |
| --- | --- | --- | --- |
| Post-install initial launch | OS I/O cache warm, no application caches | **cold** and **warm** baseline sessions: `userdir`, `cachedir` (NetBeans) and the workspace data (JDT LS) are empty, the server rebuilds its start caches and scans the JDK and every dependency jar; cold additionally models the dependency downloads | cold tier: no local state, the precomputed indexes fetched over the modeled network |
| Restart | OS I/O cache warm, application caches persisted | **restart** baseline session (added 2026-12-04): the server started again over the warm session's project, `userdir`, `cachedir` or workspace data | warm tier: the indexes already on disk, only the own code is new work |
| Morning launch | OS I/O cache cold | not measured (dropping the cache needs root on macOS; `purge`) | not measured |
| Multi-user initial launch | an administrator's install, each user's first start after boot | not measured | not applicable: the published indexes are per release, not per user |
| Configuration change | application caches partly invalidated | not measured; the case where one dependency is bumped is the one to add next | fetching one release's index instead of a rescan |

The first corpus run (above) measured the initial launch only, which the essay
calls the case not worth optimizing: the NetBeans rows there pay for the platform
start caches and for the project scan every time. The restart session is the
subsequent start the essay's "Restart" case means, and the one that matches
Rote's warm tier. It is reported beside cold and warm (a third column in the
report's tables, `restart` in `summary.json`), for JDT LS and NetBeans alike;
rust-analyzer and tsserver keep nothing on disk, so their restart would be the
warm session again and is not run.

## Restart run (2026-12-04, UNSCORED; `results/20261204T065639Z-f1d2d38b`)

The same 9 Java configurations and 2 repetitions as the corpus run above, with a
restart session after every warm session for both language servers (`make run
ONLY=jvm` on the tree with the restart mode added). Cold and warm reproduce the
first run within 0.5 s; the restart column is new. Medians over configurations,
TTR over Q_both, seconds:

| Side | TTR cold broadband | TTR warm | TTR restart | CPU cold / restart | first dependency answer cold / restart | restart vs Rote warm tier (min–max) |
| --- | ---: | ---: | ---: | --- | --- | --- |
| Rote tier 1 | 2.29 | 2.14 | (warm tier) | 2.08 | – | – |
| JDT LS | 10.15 | 8.19 | 5.42 | 34.23 / 24.28 | 6.76 / 1.67 | 2.4× (0.1–3.5) |
| NetBeans LSP | 19.33 | 17.60 | 9.35 | 67.53 / 46.30 | 7.86 / 2.87 | 4.2× (0.2–9.6) |

Per configuration (TTR(Q_both) cold broadband / warm / restart; CPU of the cold
and the restart session; Rote tier 1 cold / warm for scale):

| Configuration | NetBeans TTR cold / warm / restart | NetBeans CPU cold / restart | NetBeans first dependency answer cold / restart | JDT LS TTR cold / warm / restart | JDT LS CPU cold / restart | Rote t1 cold / warm |
| --- | --- | --- | --- | --- | --- | --- |
| google-java-format-1.37.0 | 18.20 / 17.60 / 9.28 | 67.53 / 46.30 | 6.62 / 2.87 | 7.44 / 6.82 / 4.41 | 28.47 / 19.80 | 2.29 / 2.14 |
| jib-core-0.28.2 | 19.33 / 17.56 / 9.35 | 67.35 / 45.36 | 7.86 / 2.72 | 10.11 / 8.19 / 5.29 | 34.23 / 24.28 | 2.45 / 2.24 |
| retrofit-3.0.0 | 12.88 / 12.44 / 3.76 | 46.55 / 26.73 | 12.65 / 3.44 | 6.23 / 5.61 / 3.35 | 22.68 / 14.82 | 1.18 / 1.02 |
| swagger-parser-v3-2.1.48 | 16.91 / 16.17 / 8.42 | 61.64 / 39.49 | 6.94 / 2.82 | 8.73 / 7.95 / 5.42 | 31.26 / 22.31 | 2.63 / 2.45 |
| hibernate-core-7.4.16.Final | 82.59 / 80.02 / 46.31 | 248.24 / 183.66 | 11.01 / 3.15 | 30.90 / 28.05 / 16.17 | 75.84 / 47.35 | 192.88 / 192.68 |
| s3-transfer-manager-2.58.0 | 29.47 / 27.39 / 18.91 | 86.93 / 65.26 | 8.10 / 2.31 | 12.53 / 10.07 / 7.01 | 39.41 / 29.67 | 2.19 / 1.98 |
| spring-boot-4.1.2 | 20.88 / 19.74 / 10.85 | 73.27 / 46.80 | 7.27 / 2.94 | 10.17 / 9.01 / 5.72 | 37.05 / 24.99 | 6.21 / 6.04 |
| springdoc-openapi-starter-webmvc-api-3.1.1 | 17.73 / 14.39 / 6.45 | 64.53 / 38.68 | 9.24 / 2.79 | 11.14 / 7.79 / 4.40 | 27.12 / 16.57 | 1.63 / 1.32 |
| grpc-netty-1.85.1 | 20.71 / 19.16 / 11.25 | 77.89 / 57.02 | 7.73 / 2.98 | 10.15 / 8.75 / 6.01 | 34.58 / 26.98 | 2.27 / 2.08 |

Reading:

- **Restart halves NetBeans and takes a third off JDT LS.** NetBeans: 17.6 s warm
  to 9.4 s restart (median), CPU 68 s to 46 s; JDT LS: 8.2 s to 5.4 s, CPU 34 s to
  24 s. Answered queries are the same in all three sessions of a configuration
  (swagger-parser varies by one query between repetitions, in every mode). The
  ranking stays: NetBeans's restart is 1.7× JDT LS's restart and 4.2× Rote's warm
  tier, the tier the restart is comparable with; JDT LS's restart is 2.4× it.
- **What the kept state buys NetBeans.** The port opens in about 1.3 s instead of
  2.6 s (platform start caches), and the first dependency answer comes at 2.9 s
  instead of 7.9 s (the class-path index exists). What it does not buy: the
  remaining 6 s to the last answer, `Indexing completed.` is still sent, and the
  restart session still burns 46 CPU-s against JDT LS's 24.
- **Where a restart's time goes, and the timestamp check.** `userdir/var/log/messages.log`
  of a warm and a restart session of google-java-format (a rerun of that configuration
  alone, `results/20261204T075431Z-f1d2d38b`, which otherwise repeats the figures
  above) shows RepositoryUpdater's work. Warm: `Resolving dependencies took: 170 ms`,
  `Complete indexing of 78 binary roots took: 2 765 ms`, `Indexing of: …/src/main/java
  took: 813 ms (New or modified files: 53, Deleted files: 0)`. Restart: 294 ms, `78
  binary roots took: 717 ms`, `src/main/java took: 603 ms (New or modified files: 0,
  Deleted files: 0)`. The kept `cachedir` saves the binary indexing and the indexing
  of the 53 own files, but not the walk: `FileObjectCrawler` visits every file of every
  source root and compares its `lastModified` with the stored one
  (`TimeStamps.isUpToDate` in `ide/parsing.indexing`), and for every binary root the
  jar's `lastModified` is compared with `ArchiveTimeStamps` before the binary indexers
  are still called and decide for themselves what to skip. The 603 ms over 53
  unchanged files is that check; Eclipse loads its saved workspace state without
  validating it against the file system, which is why JDT LS's restart has no such
  pass (stated from experience with both platforms, not verified in JDT's sources
  here). The check is small, though: of the 9.3 s restart TTR, the port opens at
  1.3 s, RepositoryUpdater's three steps are about 1.6 s, the first answer comes at
  2.9 s, and the remaining 6.4 s are the 21 answers themselves (7 passes; the warm
  session's answers took 8–11 s after the first, JDT LS's 18 answers take 2.8 s).
  After a restart, NetBeans's gap to JDT LS is mostly per-query latency (javac over
  the opened sources-jar entries, the reference searches), not start-up work.
  Also in that code: `RepositoryUpdater.getRemoteIndexURL` asks `IndexDownloader`
  providers for a prebuilt index of a source root before crawling it; nothing
  registers one in NetBeans 32, but the hook for Rote's idea exists.
- **Quality is unchanged, and one of the unanswered queries is the harness's.**
  google-java-format's `d1603` (declaration of `ForwardingDeque#pollLast()` in
  guava's sources jar) fails for both servers with "member pollLast (line 109) not
  among the file's symbols": the truth span starts at the first of two annotation
  lines, both servers put the symbol's selection range on the identifier two lines
  below, and the harness accepts a match only within one line. It is the only
  declaration in the corpus with two annotation lines. The other three
  (`p2000`, `p2001`, `p2003`: member-name prefixes `com`, `new`, `exp` over guava
  and commonmark) are the `workspace/symbol` limit: NetBeans's
  `WorkspaceServiceImpl.symbol` takes types from `JavaTypeProvider` over the whole
  class path but members from `JavaSymbolProvider.doComputeSymbols`, which queries
  `ClassPath.SOURCE` roots only, so members declared in dependency jars never
  appear (JDT LS behaves the same). The matcher tolerance is not changed in this
  run, so the scores stay comparable with the first run; widening it would give
  both servers one more answer on google-java-format.

## Smoke results (synthetic inventory, 1 dependency, 2026-12-03, single runs)

| Step | Time |
| --- | --- |
| port announced (IDE start-up without GUI) | 2.7–2.9 s |
| `initialize` answered | +0.2 s |
| `Indexing completed.` (JDK + 1 jar + 1 file) | 6–7 s after start |
| session (9 queries, 6 passes, quiet rule) | 15.4 s; 46 CPU-s |

Answers: 2/2 declarations with hover (plus a negative control refused), 1/2 prefix
(`Polyglot` answered; the member-name prefix is not, as for JDT LS), 1/1 references
(3 of 3 sites, plus a negative control refused), 1/1 own (3 of 3 sites, plus a negative
control refused). No process left after the session.

## What a corpus run needs

1. 00's JVM build (corpus v3), 12, 13, 14, 16 (the demand store 14's `jvm_link =
   "demand"` links through) and 15's `make build` (kits, inventories, query sets), as
   for JDT LS. `make check` then verifies the NetBeans build id.
2. `make run ONLY=jvm`: JDT LS and NetBeans run for every Java configuration (cold and
   warm, 2 repetitions each; `--skip extras` leaves NetBeans out). Kotlin consumers are
   unmeasured for both (no Kotlin front end).
3. The report shows NetBeans in the time-to-ready and ratio tables as a second row per
   ecosystem and in "Further baselines, per configuration"; `summary.json` carries it
   under `baselines.netbeans` per configuration and per ecosystem.

Open points for the owner:
- Whether to also measure a **kept cache** variant (NetBeans's `cachedir` persists its
  index between sessions; the session now starts from an empty one every time, like JDT
  LS's fresh workspace), which would be NetBeans's real warm start.
- Whether declarations in units without a sources jar should be attempted on the
  server's `jar:…!/?CLASS#fqn` class URIs instead of being reported unanswered.
