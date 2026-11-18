# Java Find Usages with a portable Rote attachment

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
