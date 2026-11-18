# Graal IDE navigation feasibility plan

**Proposed benchmark, 2026-11-17.** Before building an editor plugin, test whether a developer opening Graal can jump from a compiler call site to its Truffle declaration and find all its callers. Repeat after an unsaved edit that changes the answer. Use the result to decide whether to integrate Rote into Elide Studio’s Java language server and, subsequently, IntelliJ IDEA.

The [desktop VS Code prototype](../../editors/vscode/README.md) now opens the full Graal tree and exercises these queries and unsaved edits in an editor host. It attributes source locally. Comparing published-index reuse with Studio and IDEA on the cold-open and edit workloads below remains open.

## Native compiler measurements

On a 16,389-file checkout at `b8f15b073`, the source-backed worker tested both `resolveType` overloads and an unsaved call change. The first full reference query followed a Go to Definition in a fresh process. Both workers used the same GraalVM JDK 25 platform modules and a 6 GiB heap limit on an Apple M5 Max with a warm filesystem. Each cell is a single worker measurement. The query returned the two-argument calls at lines 67 and 89 and excluded the three-argument call at line 73.

| Worker | First definition | First references | Repeated references |
| --- | ---: | ---: | ---: |
| Rote on the JVM | 2.79 s | 1.12 s | 4 ms |
| Rote compiled with GraalVM Native Image | 2.12 s | 1.69 s | 1 ms |

Before filtering calls by their syntax, the first reference search on the same workload took 23.66 s on the JVM and 44.21 s with Native Image. A [separate compiler-stage experiment](graal/README.md) ran the Rote fact extractor on 16 explicit candidate files in nine projects using existing mx class directories. Native Elide javac took 1.16 s across nine compiler processes, and JVM javac took 3.75 s. The compiler-stage timings assume matching build outputs and exclude discovery, build time and freshness verification.

## What the local probe established

The probe used Rote commit `4b931da` and a loopback Maven repository. The compiler and Truffle API inputs were local `mx` 25.5.5-dev distributions indexed from bytecode. In three fresh JVMs with a warm filesystem, we timed opening each downloaded index, then issued 200 exact declaration queries over two symbols after 40 warm-ups. The table gives the median open time and the median of the three within-process query medians.

| Artifact | Declarations | Open and verify | Declaration lookup |
| --- | ---: | ---: | ---: |
| Graal compiler | 34,914 | 125 ms | 2.1 ms |
| Truffle API | 6,925 | 64 ms | 0.12 ms |

Across those two JARs and an SDK collections JAR, a plain install fetched 46.6 MiB of primary JARs. Requesting indexes fetched another 7.25 MiB in 1.7 s. A repeat fetched zero JARs. Rebuilding collections with the producer’s JDK yielded JavaDoc and 25 references to `EconomicMap`. The compiler and Truffle API measurements cover binary declarations only.

The SDK edit probe added a method to `ImageInfo.java`. Reanalyzing all 123 Java files in its module took 550 ms. Reanalyzing the changed file against cached interfaces for its peers and dependencies took 291 ms. Both found the added declaration. These are medians of three CLI runs including JVM startup. Cross-module edit correctness and editor latency are still open. [SDK module and dependencies](https://github.com/elide-dev/graal/blob/370893e99663ea92e427818e6455f31a0230b29d/sdk/mx.sdk/suite.py#L451-L459)

## The benchmark

The [runnable SDK example](../../pilot/navigation/README.md) exercises cursor navigation, an overload change, and undo on the `nativeimage` → `word` dependency. Use it to check reader changes before running the compiler/Truffle workload below.

1. **Pin the workspace and publish the clean indexes.** Use Graal revision `370893e99663ea92e427818e6455f31a0230b29d`. Import the compiler project, its `truffle:TRUFFLE_COMPILER` dependency, and their closure from `mx`. Record the JDK, compiler options, module access, ordered classpaths, annotation processors, and digests of generated sources and artifacts. Keep producer build time and storage separate from consumer costs. This revision has 15,004 tracked Java files across 14 suites. Across the tree, 140 projects list annotation processors. Of 233 projects with explicit Java compliance, 41 require a release above the producer’s Java 21 target. The probe rejected a Java 24 SubstrateVM JAR. Report unsupported projects and missing source facts alongside coverage. [Pinned Graal tree](https://github.com/elide-dev/graal/tree/370893e99663ea92e427818e6455f31a0230b29d) · [Compiler dependency](https://github.com/elide-dev/graal/blob/370893e99663ea92e427818e6455f31a0230b29d/compiler/mx.compiler/suite.py#L131-L139)
2. **Query from an editor position.** In `AbstractKnownTruffleTypes.java`, Go to Definition at line 67 must land on the two-argument `TruffleCompilerRuntime.resolveType` at line 336. Find Usages must include lines 67 and 89 and exclude the three-argument call at line 73. Generate the full expected set of paths and ranges with a fresh compiler analysis of the pinned slice. Those three known call sites are spot checks. [Call sites](https://github.com/elide-dev/graal/blob/370893e99663ea92e427818e6455f31a0230b29d/compiler/src/jdk.graal.compiler/src/jdk/graal/compiler/truffle/AbstractKnownTruffleTypes.java#L65-L90) · [Overloads](https://github.com/elide-dev/graal/blob/370893e99663ea92e427818e6455f31a0230b29d/truffle/src/com.oracle.truffle.compiler/src/com/oracle/truffle/compiler/TruffleCompilerRuntime.java#L336-L349)
3. **Change the answer while the workspace is open.** Move the two-argument declaration within its interface. From an untouched caller, verify that navigation reaches its new range. Then change one caller to use the three-argument overload and verify that its location leaves one usage set and enters the other. Have the resident process overlay changed files on the published index and invalidate affected callers. Exercise unsaved buffers, save, and undo. For each document version, compare both operations with a fresh analysis of the same source snapshot. Count stale locations, wrong overloads, incomplete results, and files reanalyzed.
4. **Run paired baselines.** Drive the same positions and edits through Rote headlessly, Studio’s active Java language server, and IDEA with shared indexes built for the same revision and IDE version. Record which shared indexes IDEA actually uses. Start cold with a fresh checkout and empty client caches, reopen with warm caches, then time the edits. Report time to the first correct answer and to *all* required answers, edit-to-correct-answer latency, client CPU, peak RSS, transfer bytes, requests, and analysis of dependency code. Use the same machine and network profile and retain timings by trial. Measure editor readiness separately. [Experiment 15 contract](config/evaluation-v1.toml) · [Headless IntelliJ baseline](baselines/INTELLIJ.md)

## Decision before plugin work

Freeze the query set, edit sequence, repetitions, cache policy, and latency budgets before collecting comparative timings.
Use experiment 15’s draft **4× cold time-to-ready improvement at broadband** as the proposed Studio target.
For edits, the proposed target is a p95 edit-to-correct-answer time at or below Studio’s p95.
A wrong or stale answer fails the run. A missing or partial answer counts against coverage and cannot satisfy a required query.
Require zero client-side analysis of unchanged dependency code. Account separately for bytes read to verify artifact digests. [Draft pilot gates](https://elide-dev.github.io/rote/#table-pilot-gates)

If correctness and timing pass, integrate through Studio’s active Java provider and repeat the test inside the editor. If a gate fails, use the trace to decide whether the next work is `mx` import, source attribution, invalidation of callers, or query cost. Pursue IntelliJ integration once the same workload shows a gain against IDEA’s own shared-index baseline. Verify startup and native Java indexing costs inside IDEA before claiming an IDE-wide speedup. [Studio Java integration](https://github.com/elide-dev/studio/blob/055738768c4ea81e388f5e8fda5a391f06b780dc/docs/extensions.md) · [IntelliJ shared indexes](https://www.jetbrains.com/help/idea/shared-indexes.html)
