# Rote inside IntelliJ's identifier index

This plugin serves precomputed Java identifier postings through IDEA's built-in `IdIndex`. Open the normal Java editor and use **Find Usages** on a method. IDEA uses the word index to find candidate files, then resolves the references against Java PSI to distinguish overloads.

The experiment targets **IntelliJ IDEA IU-263.7307.200** and uses a JetBrains-internal extension point. The producer runs that exact build's Java identifier mapper once and stores its word hashes and usage contexts alongside each file's project-relative path and SHA-256. This is an experimental IDEA-specific projection. The portable Maven `rote-index` attachment carries different facts. [IDEA index extension](https://github.com/JetBrains/intellij-community/blob/idea/263.7307.200/platform/indexing-impl/src/com/intellij/util/indexing/FileBasedIndexInfrastructureExtension.java#L19-L59) · [Rote JVM attachment](../../jvm/README.md)

## Build and test

Run these commands from `experiments/17-intellij-index` with Python 3.11 or newer. By default the build uses [experiment 15's pinned IDEA installation](../15-time-to-ready/config/baseline-intellij-v1.toml). For another local installation of that build, set `ROTE_IDEA_HOME` to the IDEA app or unpacked IDE directory. The bundled JBR supplies `javac`. The launcher has been exercised on macOS arm64.

```sh
python3 experiment.py build
python3 test.py
```

The installable plugin is `build/rote-intellij-index.zip`. The test starts separate producer and consumer IDE processes with isolated caches. Its disposable Java project has unchanged covered files, a file changed between export and open, and an uncovered file. It checks word contexts and the exact overload results before editing, with an unsaved edit, and after saving. It also reopens the same cache with the snapshot enabled and disabled. Use `--work /path/to/new-directory` to retain the snapshot and IDE logs.

## Open Graal

Use an existing Graal checkout with its IDEA modules configured, or create the source model in a fresh checkout. The probe's expected call sites are pinned to revision `b8f15b0730d7dc74225bb16d6e214c0ab25afc9b`. The model helper reads the same mx metadata as the VS Code experiment and includes Java sources outside the mx modules. Run it once at the checkout's final location. It writes a new `.idea` directory and refuses to overwrite an existing one.

```sh
git clone https://github.com/elide-dev/graal.git build/graal
git -C build/graal checkout b8f15b0730d7dc74225bb16d6e214c0ab25afc9b
python3 graal_model.py build/graal
python3 test.py --graal build/graal --full --work build/graal-run
python3 experiment.py open build/graal build/graal-run/snapshot.rote
```

The last command launches a desktop IDE with a fresh cache and the plugin already enabled for that project and snapshot. In `TruffleCompilerRuntime.java`, use **Find Usages** on the two-argument `resolveType`. The stock Java search should return lines 67 and 89 in `AbstractKnownTruffleTypes.java`. The three-argument overload has a caller at line 73 and a delegating call in the interface at line 300. The headless probe exercises the same Java method-search API. In a fresh desktop profile, select JDK 25 as the project SDK if IDEA prompts.

For a shorter test, omit `--full` to project only the caller and declaration files. To run the same search with the native index, use `python3 test.py --graal build/graal --native`. To reuse a snapshot across checkouts or try another Java project, export it separately and pass it to the same desktop launcher.

```sh
python3 experiment.py export /path/to/project build/project.r17
python3 experiment.py open /path/to/project build/project.r17
```

For manual installation, use **Settings → Plugins → Install Plugin from Disk** with the ZIP. Set both of the following lines in **Help → Edit Custom VM Options**, substitute absolute paths, and restart IDEA. A cold sandbox is the easiest way to exercise imports. On a warm cache IDEA can continue using the postings it already has.

```text
-Drote17.project=/absolute/path/to/project
-Drote17.snapshot=/absolute/path/to/project.r17
```

## What the consumer does

* The plugin verifies the snapshot checksum, IDEA build, and Java indexer version. For a candidate Java file it checks the path, UTF-8 encoding and content digest before supplying the postings. Verifying a covered file still reads its bytes. The local snapshot is an explicitly trusted input.
* The plugin serves accepted postings under the ordinary IDE index ID and keeps a durable copy in IDEA's storage so native edits, uncovered files and later opens can use the same index. IDEA continues to build class stubs and its other indexes.
* A full project open also pays for source verification, importing the projection, and the rest of IDEA's indexing. Warm caches can answer from IDEA's durable copy without rebuilding the in-memory Rote postings.

## Graal result

On November 18, 2026, a fresh checkout at the revision above produced **16,389 Java rows** in a **32,619,979-byte** snapshot. The project model contained 306 modules. We ran the native and Rote probes in that order with separate empty IDEA caches on the same macOS arm64 machine. The bundled JDK shared index was enabled in both.

| Measure | Native IDEA | IDEA with Rote |
| --- | ---: | ---: |
| Distinct files supplied by Rote during scanning | 0 | 16,379 |
| Rote posting reads during the two stock method searches | 0 | 38 |
| Time on the IDE log clock to both correct search results | 13.61 s | 19.35 s |

Both runs found the same four calls across the two overloads and a Javadoc reference to the three-argument method in `TruffleTypes.java` at line 45. The two-argument overload excluded that reference. The fixture also verified correct results on a warm reopen with zero Rote imports or reads. This first implementation was slower on the cold Graal run. The times are single observations, exclude snapshot production, and measure the headless search checkpoint.
