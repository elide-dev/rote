# Java Find Usages with a portable Rote attachment

The full-project prototype publishes 334 compilation contexts for the pinned Graal checkout. Its launcher, publication recipe, verification commands and measurements are in the [full-project guide](full/README.md).


The plugin reads the same JVM release attachment as the Rote CLI. The ordinary producer builds one artifact for a binary, its matching sources and producer classpath. The editor contributes no input to that build. There is no IDEA export step.

From this directory, run the fixture or probe a modeled Graal checkout on IDEA IU-263.7307.200. Set `ROTE_IDEA_HOME` to the IDEA installation or use experiment 15’s local installation. The build needs Python 3.11+, Bazel and the repo’s Java toolchain.

```sh
python3 test.py --work build/portable-fixture
# Check both overloads against exactly the same attachment in the VS Code extension host and IDEA.
python3 test.py --vscode "/Applications/Visual Studio Code.app/Contents/MacOS/Code"
# For a fresh Graal checkout without an IDEA model, first run python3 graal_model.py /path/to/graal
python3 test.py --graal /path/to/graal --work build/portable-graal
python3 experiment.py open /path/to/graal build/portable-graal/library-rote-index.jar build/portable-graal/library.jar /path/to/graal/sdk/src/org.graalvm.word/src
```

Use a new directory for each test run. The desktop launcher installs the plugin in an isolated profile. For manual installation, build with `python3 experiment.py build`, install `build/rote-intellij-index.zip`, and set the absolute paths in the JVM properties `rote17.project`, `rote17.snapshot` (release attachment), `rote17.binary` and `rote17.sources` (checkout directory corresponding to the root of the published sources JAR).

## How the lookup works

New JVM attachments carry file digests and store occurrences ordered by resolved target. The shared reader binary-searches those rows after opening the JSON payload. Older readers can scan the same rows. The current reader retains its scan path for older attachments. The plugin contributes only positions with a matching source digest. Opening still parses the release into memory.

IDEA’s Java method-search extension receives the selected overload, looks up its erased JVM signature, checks the search scope and verifies that each candidate resolves to that method in the current project. Unsaved buffers, stale files, missing coverage and constructors use the ordinary IDEA search. The extension adds results to stock Find Usages. It writes zero Rote postings on the client. IDEA still builds its own indexes and also runs its normal search.

## Coverage

The fixture checks published and uncovered callers of two overloads, dirty-buffer fallback, saved edits and warm reopen. The Graal test opens the complete project and produces an attachment for the Java 21-compatible Graal SDK Word module. Search for `LocationIdentity.isAny()` to exercise the portable path. The compiler/Truffle `resolveType` probes exercise native fallback outside that module. This experiment configures one source root and release at a time. It measures correctness and does not establish a cold-open speedup.

The optional VS Code interoperability probe runs the common reader through the CLI, checks both overloads against open editor documents and verifies the attachment digest. The production VS Code navigation provider remains source-backed.

## Rote-only IDEA

The [full-project implementation plan](FULL-PROJECT-PLAN.md) covers the JDK repository, publication of every Graal Java unit, and the acceptance tests for opening the checkout with Rote alone.

Use this mode to measure published navigation with native project indexing disabled. From this directory, substitute your attachment paths or use the existing Graal Word test outputs:

```sh
python3 only.py open build/graal build/portable-graal1/library-rote-index.jar \
  build/portable-graal1/library.jar build/graal/sdk/src/org.graalvm.word/src
python3 only.py bench build/graal build/portable-graal1/library-rote-index.jar \
  build/portable-graal1/library.jar build/graal/sdk/src/org.graalvm.word/src \
  --queries only/graal-queries.json
```

The launcher creates a disposable project and profile. The checkout is its browsing root. It has zero source roots and no project SDK. Java opens as plain text. The pinned IDE's `idea.skip.indices.initialization` flag cancels native project scans and a global index filter excludes files from file-based indexes in this profile. IDEA still starts its platform services and VFS. Keep the Rote-only plugin in the launcher’s isolated profile.

Open a file from the checkout and place the caret on a **reference token**. Go to Declaration and Find Usages call the portable Rote reader directly. In the pinned Graal checkout, try either `isAny` call on line 187 of `LocationIdentity.java`. The definition is at line 152. Find Usages returns occurrences within the published release. An unknown target, absent source, or changed source location produces a coverage message. This mode supports one self-contained release; platform definitions, other modules, new edits, and references absent from the published release are outside its coverage.

The benchmark queries every distinct published occurrence start by default. Use `--sample 200` for a repeatable subset. It reports tracked Java files, files named by the attachment, successful lookups, miss reasons, cold attachment-open time, launch to first answer and query latency. It checks returned target identities against the recorded occurrences. The separate Graal cases check an independently specified target and declaration line and an uncovered compiler call. The run fails if either native action is active, the scan cancellation evidence is missing, or any scan processed or scheduled files. Inspect the run directory's `results.json`, `summary.json` and `log/indexing-diagnostic`.

On Graal `b8f15b073` with the Word attachment, the November 18 run recorded 0 files scanned and 0 scheduled. Fourteen of 16,389 tracked Java files were published. Of 3,165 recorded cursors in those files, 2,273 returned a target, definition and published usages. There were 463 targets outside the release, 399 missing declarations and 30 ambiguous positions. In one cold headless process, the first answer took 1.79 s from launch, attachment open took 19 ms, and successful query latency was 0.69 ms median and 1.99 ms p95. Query times include source digest checks. Producer work and interactive rendering are outside these timings.
