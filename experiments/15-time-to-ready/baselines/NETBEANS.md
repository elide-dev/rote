# Apache NetBeans's Java LSP server as a second JVM baseline (draft, UNSCORED, 2026-12-03)

Added at the owner's request (2026-12-03). The baseline is the IDE's own Java language
server (`java.lsp.server`, the module the "Apache NetBeans Language Server" VS Code
extension drives), run inside a stock NetBeans 32 distribution with no window system,
over the same query set and the same lenient checks as JDT LS. Code in
[`rote15/netbeans.py`](../rote15/netbeans.py); pins in
[`config/evaluation-v1.toml`](../config/evaluation-v1.toml) `[tools]`; wired into
`baselines.run_extras`, `run.py` and the report as a **further baseline** beside JDT LS
(the gates still use JDT LS).

**Run on the corpus on 2026-12-07** (`results/20261207T081501Z-c5698ea1`, the 9 Java
configurations, cold and warm, 2 repetitions, declaration ranges scored against javac; see
"Corpus run" below). The session was
first verified end to end on a synthetic one-dependency inventory
(`org.graalvm.polyglot:polyglot:25.4.4.1.1` with its sources jar, from a local Maven
repository; "Smoke results" below). Every number here is from a shared laptop and is
UNSCORED.

## Corpus run (2026-12-07, UNSCORED; `results/20261207T081501Z-c5698ea1`)

Medians over the 9 Java configurations (the 4 Kotlin consumers are unmeasured for both
language servers). "Q_both" = queries both the baseline and Rote tier 1 answer. This run
supersedes `results/20261204T143921Z-7f3d6cc5` (same tree except the symbol-name match
below, which gives both language servers one more declaration) and
`results/20261204T012042Z-ed5373f0` (before the javac-range scoring).

| Side | Answered (all / decl / prefix / refs / own) | TTR cold broadband / far / lan | TTR warm | CPU s | vs Rote tier 1, TTR cold (min–max) | Q_both of 225 |
| --- | --- | --- | ---: | ---: | --- | ---: |
| Rote tier 1 | 1.00 / 1.00 / 1.00 / 1.00 / 1.00 | 2.47 / 2.89 / 2.28 | 2.26 | 2.15 | – | – |
| JDT LS | 0.62 / 0.81 / 0.33 / 0.38 / 0.78 | 10.25 / 12.02 / 8.54 | 8.52 | 34.41 | 4.1× (0.2–6.8) | 140 |
| NetBeans LSP | 0.64 / 0.79 / 0.33 / 0.64 / 0.67 | 19.37 / 21.46 / 17.73 | 17.59 | 68.16 | 7.8× (0.4–13.6) | 145 |

Per configuration (answered of 25; TTR(Q_both) cold broadband / warm in seconds; CPU
of the cold session; Rote tier 1 cold TTR for scale):

| Configuration | NetBeans answered | NetBeans TTR cold / warm | NetBeans session cold s | NetBeans CPU s | JDT LS answered | JDT LS TTR cold / warm | JDT LS CPU s | Rote t1 cold |
| --- | ---: | --- | ---: | ---: | ---: | --- | ---: | ---: |
| google-java-format-1.37.0 | 22 | 18.01 / 16.50 | 21.66 | 68.16 | 19 | 7.50 / 6.87 | 28.17 | 2.74 |
| jib-core-0.28.2 | 21 | 19.37 / 17.59 | 22.18 | 67.84 | 19 | 10.18 / 8.29 | 34.41 | 2.47 |
| retrofit-3.0.0 | 2 | 13.15 / 12.46 | 18.25 | 47.22 | 7 | 6.35 / 5.68 | 23.23 | 1.19 |
| swagger-parser-v3-2.1.48 | 20 | 17.11 / 15.13 | 20.23 | 63.25 | 17 | 8.98 / – | 31.88 | 2.68 |
| hibernate-core-7.4.16.Final | 15 | 84.72 / 82.54 | 135.81 | 262.18 | 11 | 31.00 / 28.17 | 75.86 | 194.96 |
| s3-transfer-manager-2.58.0 | 18 | 29.67 / 27.34 | 28.01 | 85.96 | 18 | 12.81 / 10.18 | 39.41 | 2.18 |
| spring-boot-4.1.2 | 19 | 20.51 / 19.51 | 23.31 | 71.73 | 19 | 10.25 / 9.03 | 37.47 | 6.29 |
| springdoc-openapi-starter-webmvc-api-3.1.1 | 13 | 17.18 / 14.34 | 18.74 | 62.75 | 12 | 11.06 / 7.69 | 27.01 | 1.63 |
| grpc-netty-1.85.1 | 15 | 20.81 / 19.38 | 24.67 | 79.75 | 18 | 10.32 / 8.75 | 35.37 | 2.26 |

(JDT LS warm on swagger-parser: its warm session answered 16 of the 17 queries the cold
one did, so no time to ready over Q_both is defined for it.)

Reading, with the same lenient checks for both servers:

- **Coverage.** NetBeans answers slightly more queries than JDT LS (145 vs 140 of 225
  on Q_both): the same declarations and the same prefix misses (its `workspace/symbol`
  is types only, so member-name prefixes are unanswered), clearly more dependency
  references (0.64 vs 0.38 of the references queries: its reference search over
  opened sources-jar entries finds the sites JDT LS misses), fewer own references
  (0.67 vs 0.78, all of the difference in retrofit, below).
- **Time to ready.** About twice JDT LS's: median 19.4 s cold against 10.3 s, 17.6 s
  warm against 8.5 s, and twice the CPU (68 s against 34 s per session). Cold and warm
  are alike for both: each session starts from an empty workspace, and NetBeans's
  start-up without the window system (3 s to the port) and its classpath scan
  (JDK + every dependency jar, until `Indexing completed.`) are the same every time.
  The `cachedir` kept between sessions, NetBeans's real warm start, is not measured.
- **hibernate-core** (32.8 MiB closure): 85 s to the last answer, a 136 s session,
  262 CPU-s. JDT LS: 31 s / 76 CPU-s. (Rote's 195 s there is its own-code javac of
  hibernate, not dependency work.)
- **retrofit** answers 2 of 25: every own-references query returns an empty result
  (`textDocument/references` on the own-code anchor finds 0 sites where JDT LS finds
  all of them), the dependency-references anchors resolve to no definition, and the
  10 declarations are Kotlin-level members of Kotlin libraries (okio, okhttp,
  kotlin-stdlib), which neither server can place in Java sources. The empty own
  references are unexplained: retrofit's own tree is Java (54 files) and its
  classpath is mostly Kotlin libraries, so a classpath or indexing problem in
  NetBeans's Maven project model is the likely cause. Not investigated.
- **Unanswered otherwise** (cold, first repetition, 80 of 225): 15 dependency
  references and 6 own references with "no definition at anchor"
  (`textDocument/definition` on the anchor returned nothing, mostly in hibernate and
  springdoc), 4 declarations found by `documentSymbol` whose hover came back without
  contents, 4 Kotlin-level declarations, the prefix queries (types only), and
  retrofit's own references.
- **Process.** Every session ended with the JVM gone within the 20 s grace period
  given to NetBeans 32's `exit` (see finding 4) or by the launcher's kill; no process
  was left behind across 36 sessions.

### Declaration ranges against javac: the most javac-compatible language server

NetBeans runs JDK's own `javac` for its model, so what it reports for a declaration is
what the compiler sees (the owner's "WYSIWYG IDE"). From 2026-12-04 the session scores
every declaration a side reports against that reference instead of tolerating a line
of drift: `tools/JavacPositions.java` (javac's public API, run from source by the
session's JDK over the sources-jar entry) prints `SourcePositions.getStartPosition`
and `getEndPosition` of the declaration tree, the range from the first modifier or
annotation to the closing brace or semicolon, without the doc comment. A language
server's `documentSymbol` `range` that equals it scores +1, one that differs −1; Rote
is scored by the same rule on the span its published facts carry (RoteDoclet's
begin/end, in javac's `LineMap` columns). The tally counts every declaration whose
symbol the server reported, whether or not its hover then had contents (4 of
NetBeans's have an empty hover and are not "answered"). The "found" rule for
declarations is "the symbol of the member's name whose `selectionRange` starts on a
line of javac's range" (before 2026-12-04: within a line of the truth line, which
missed declarations whose annotations put the name two lines below the truth; ±1 is
kept as the fallback where javac has no position, i.e. Kotlin-level declarations and
non-Java entries), and the member's name is the symbol name before its parameter or
type-parameter list (`sessions.symbol_name`; until 2026-12-07 `EntityGraph<T>` was
"not among the symbols" for both servers).

Cold sessions, first repetition, summed over the 9 Java configurations (74 Java
declarations with a javac position; the other 16 are Kotlin-level):

| Side | agree | differ | score |
| --- | ---: | ---: | ---: |
| Rote tier 1 (and tier 3) | 74 | 0 | **+74** |
| NetBeans LSP | 74 | 0 | **+74** |
| JDT LS | 26 | 46 | −20 |

Per configuration (agree / differ, in the row order of the table above): NetBeans
10/0, 10/0, 0/0 (retrofit: Kotlin-level), 10/0, 7/0, 8/0, 10/0, 9/0, 10/0; JDT LS 3/7,
5/5, 0/0, 3/7, 0/6, 4/4, 5/5, 4/5, 2/7.

- **NetBeans** reports every one of the 74 declarations with javac's range.
- **Rote** agrees on all 74, start and end. It did not before 2026-12-04: RoteDoclet's
  spans had no end position, because javadoc's javac records end positions only
  under `-Xjcov` or with a diagnostic listener (`JavaCompiler.genEndPos`); 00's
  extraction now passes `-XD-Xjcov` to the doclet run
  ([00's README](../../00-useful-coverage/jvm/README.md)), and every downstream
  build (12, 13, 14, 16, 15) was redone from those facts. The RoteIndex
  (class-file) side records the start only and is not what the sessions serve for
  Java declarations.
- **JDT LS** differs on 46 of the 72 it reports: its `range` starts at the Javadoc or
  line comment that precedes the declaration (e.g. d1600: server 604:2–621:3, javac
  608:2–621:3). The 2 declarations it does not report are nested ones, the enum
  constant `io.grpc.Status.Code.UNIMPLEMENTED` and the constructor of
  `AnnotationAppender.Target.OnRecordComponent` (byte-buddy): its `documentSymbol`
  over the class-file URI has no symbol of that name on a line of javac's range.
  Not investigated further.

So on this corpus the most javac-compatible language servers are NetBeans and Rote,
level at +74 on every Java declaration, with JDT LS behind. IntelliJ is not measured
([INTELLIJ.md](INTELLIJ.md), draft, ±1 rule, no ranges recorded), and Kythe reports
no ranges for this check.

Conditions: a 10-core, 16 GB laptop kept awake with `caffeinate`.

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
| declaration | `textDocument/documentSymbol` on the declaring sources-jar entry, the member whose selection range lies on a line of javac's range for the declaration (`tools/JavacPositions.java`; until 2026-12-04 the truth line ±1), then `textDocument/hover` at it; the symbol's `range` is scored against javac's (+1 same, -1 different) | The server answers hover, document symbols and definition on a `jar:` URI only after `textDocument/didOpen` with the entry's text, which the session reads from the sources jar. Hover carries the Javadoc. Units without a sources jar are unanswered (JDT LS reads class files instead) |
| prefix | `workspace/symbol` with the prefix, every truth leaf among the names | Types only, like JDT LS on binaries: `newBuilder` or `asInt` return no methods; `Polyglot` returns the three polyglot types (and JDK types from `nbjrt:` roots) |
| references | definition at the first truth site (anchor in the sources jar), then `textDocument/references` at it; every truth `(jar, file, line)` must be in the result | Results inside dependencies come back as positions in the **sources jar** (mapped to the binary jar's name for the site key); own code as `file:` URIs. Find usages of `polyglot.Context` returned 31 sites: the consumer's 5 and 26 inside `Engine.java` of the sources jar, i.e. closure-wide usages are found |
| own | the same, anchored at the consumer's own use | |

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
