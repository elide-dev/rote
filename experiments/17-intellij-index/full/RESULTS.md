# Visible IDEA results for the Graal JDK 25 checkout

On 18 November 2026 the Rote-only IDEA window opened the clean Graal worktree at `b8f15b0730d7dc74225bb16d6e214c0ab25afc9b`. The workspace manifest SHA-256 was `cfba591da6b9ee972d57a364f917681717ceaf713a88c41722ce020494b3772a`. IDEA, the CLI and the VS Code extension-host probe read the same manifest. All eight Rote timing trials and the separate five-jump window test recorded **zero native files scanned and zero scheduled**. Each timing trial checked its own new indexing diagnostics.

## Time from launch

Medians in seconds, two independent cold/warm pairs per row. Each trial opened a showing text editor, invoked the registered Go to Declaration action, verified the destination, returned to the two-argument call and invoked the registered Find Usages action. The last column ends when the result contains both verified project usages. Stock used the native usage view.

| Editor and transport | Cache | Visible editor | Correct cross-module jump | Complete Find Usages |
| --- | --- | ---: | ---: | ---: |
| Rote, loopback | Cold | 3.24 | 3.50 | 4.00 |
| Rote, loopback | Warm | 3.14 | 3.25 | 3.77 |
| Rote, 20 ms / 100 Mbit/s | Cold | 2.94 | 3.38 | 3.96 |
| Rote, 20 ms / 100 Mbit/s | Warm | 2.91 | 3.04 | 3.49 |
| Stock IDEA | Cold | 3.45 | 17.13 | 17.74 |
| Stock IDEA | Warm | 2.96 | 3.18 | 4.10 |

The 100 warmed definition-service queries had a p50 of **45.78 ms** and a p95 of **65.59 ms**. A cold Rote trial fetched 282,539 bytes across 10 requests including revision resolution. A warm trial fetched the 65-byte revision ref and reused every query object locally. The cold median to complete usages was about 4.4 times faster than stock on loopback. Machine load and filesystem caches were uncontrolled. Two pairs per profile give limited precision for small differences between transports. [Per-trial timings, CPU, peak RSS, request counts and decoded bytes](MEASUREMENTS.json)

The host was a 48 GiB Apple M5 Max running macOS 26.6.2 (25G83) and IDEA IU-263.7307.200. Both implementations used isolated profiles and the same visible workload. Stock indexed a generated 306-module native IDEA model with the pinned SDK. The clock excludes build, publication, model preparation and launcher revision resolution. The previous 1.79 s measurement used a headless single module. [Measurement contract](BENCHMARK.md)

## Coverage and correctness

Of 16,389 tracked Java files, 16,386 were compiler inputs in the selected configuration. The remaining three are the Espresso JDK 21 overlay. The snapshot contains 334 compilation contexts and 24,824 distinct Java inputs. Of the 8,438 additional inputs, 8,189 live in generated-source directories, 109 in other mx output directories and 140 elsewhere. The 15-suite inventory contains 369 declared projects. Of 253 projects with Java compliance, 251 produced compiler facts, one was the excluded overlay and one was an empty warmup test project.

The sole platform was LabsJDK CE 25.0.4.1.1+1-jvmci-25.4-b23. Publication included its 64 system-image modules, its release-17 signature view and 14,581 platform source files. Of 98 external binary views, 13 had a verified matching source archive. The offline seed from captured compiler inputs took **146.47 s** with a populated repository and caches. This excludes upstream compilation, acquisition and the independent oracle. The producer work was interleaved with development, so a clean total build time is unavailable. Navigation pages occupy 3.03 GB, distinct source objects 572.46 MB and documentation objects 22.02 MB. The repository also retains compiler context and platform metadata and previous immutable snapshots.

The visible checks verified lines 67 and 89 of AbstractKnownTruffleTypes.java landing on TruffleCompilerRuntime.java:299 and line 73 landing on line 312. From the same files the editor opened ResolvedJavaType.java:35 and String.java:144 in the matching pinned sources. Independent javac analysis checked 32 candidate sources across 13 compilation contexts. It found the two two-argument calls and two three-argument calls, including the forwarding call on line 300. It found zero documentation links to these exact declarations and zero failed candidate contexts. The bytecode oracle also found the four invokes. Both certified usage sets passed from calls and declaration names.

The extended tests checked two separate GraphOutput definitions with the same binary name, the JDK 25 Espresso patch, generated SL bytecode source, both sides of the EconomicMap dependency diamond, external JUnit source, optional String documentation, saved and unsaved edits and undo. The delivery tests exercised offline reuse, a second checkout sharing the object cache, a missing source, a different checkout revision, an unpublished platform and a corrupt object.

**Completeness is established for the two audited overloads.** Other project-scoped searches show partial results. A successful Java compilation does not establish complete navigation coverage for the file. Most JDK member declarations have a binary identity without a source location. The repository serves historical release signatures without guessing current-source positions. The auxiliary Visualizer test compilation and the missing native Sulong TCK payload are described in the [reproduction guide](README.md).

Across the full snapshot, 112,135,689 published cursor columns were covered by at least one range. A source declaration was available at 74.63%, a binary-only declaration at 4.38%, a declaration was missing at 20.60%, an origin was missing at 0.22% and 0.18% were ambiguous. These percentages describe selection within emitted ranges. They exclude columns with no emitted range and cannot independently verify a selected symbol's identity. [Counts by suite](CURSOR-COVERAGE.json)

An independent javac sample selected four tracked files per top-level Java tree, covering 60 files in 15 trees. Eight had no explicit call to sample. Of 147 compiler-resolved calls, the reader identified 145 correctly, returned two explicit misses and returned zero wrong targets. The misses were the implicit enum method SynchronizationScope.values() and record accessor Main.Options.isolated(). The sample checks call identity and does not estimate whole-project recall. [Individual compiler expectations and reader answers](COMPILER-SAMPLE.json)
