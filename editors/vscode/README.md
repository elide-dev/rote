# Open Graal in VS Code

Install **Rote for Graal** once, then open the root of a Graal checkout with **File → Open Folder…** or `code /path/to/graal`. Trust the folder when prompted. Go to Definition (F12) and Find All References (Shift+F12) work across Java source projects. Opening a fresh checkout needs no Graal build or `mx` import.

## Install once

The desktop workspace host needs Git, Python 3 and a full JDK 25 or newer. The extension discovers the JDK automatically. To select a specific one, set the VS Code user setting `rote.graal.javaHome` to its installation directory.

Download and unzip the `rote-graal-navigation` artifact from a successful [JVM pilot run](https://github.com/elide-dev/rote/actions/workflows/pilot.yml), then use **Extensions → Install from VSIX…**. Alternatively build and install from the Rote repository:

```sh
bazel build //editors/vscode:vsix
code --install-extension bazel-bin/editors/vscode/rote-graal-navigation.vsix
code /path/to/graal
```

Reload an already-open window after installing. The VSIX includes the navigation server. The extension keeps its state in memory and leaves the Graal checkout and project settings untouched.

## Use the native compiler worker

The same Rote server and javac can run as a native executable. Build it on the workspace host with GraalVM 25 and its Native Image toolchain:

```sh
GRAALVM_HOME=/path/to/graalvm-25 bazel build --action_env=GRAALVM_HOME //editors/vscode/server:native_worker
```

Set the VS Code user setting `rote.graal.nativeWorker` to the absolute path of `bazel-bin/editors/vscode/server/rote-nav` or an installed copy. The extension restarts and logs the executable it launches. The native compiler reads platform modules from a full JDK 25 selected by `rote.graal.javaHome` or automatic discovery. Clear `rote.graal.nativeWorker` to use the bundled JVM server.

## Try it

Open `compiler/src/jdk.graal.compiler/src/jdk/graal/compiler/truffle/AbstractKnownTruffleTypes.java`. Place the cursor on `resolveType` in `runtime.resolveType(metaAccess, className)` and press F12. It opens the two-argument declaration in Truffle’s `TruffleCompilerRuntime.java`. Shift+F12 finds both two-argument calls in the compiler file. Add `, false` to one call without saving and repeat. Navigation follows the other overload. Undo restores the original answer.

## Coverage

The worker inventories the checkout and reads the declared mx project dependencies and local Visualizer Maven modules. It asks javac to resolve source-backed types, fields, and methods on demand. Find All References builds a reusable in-memory spelling index. For methods, it parses candidate files to rule out incompatible argument counts and implicit receivers before loading project dependencies. It verifies the remaining references against the exact compiler-selected declaration. Compiler facts stay warm across queries. Unsaved buffers overlay disk sources, including when the declaration is in a different project.

The VS Code Java language status shows workspace readiness, long-running reference searches, and partial results. **Rote: Show Graal Navigation Log** gives the reason for a partial result. **Rote: Restart Graal Navigation** reloads the project model. Generated sources and third-party classes can require existing local build outputs. Go to Definition and references target the selected source declaration. Searching override hierarchies, completion, diagnostics, and debugging are outside this extension’s scope. This prototype computes facts locally. Published Rote index attachment retrieval and IntelliJ integration are separate work.

## Reproduce the desktop test

Use a separate checkout at the test revision. The extension itself accepts other Graal revisions; these assertions use known source positions. The harness opens the full folder in a temporary VS Code profile, invokes the standard definition and reference providers, and checks unsaved edits and undo.

```sh
git clone https://github.com/elide-dev/graal.git /tmp/graal-editor-test
git -C /tmp/graal-editor-test checkout 370893e99663ea92e427818e6455f31a0230b29d
bazel build //editors/vscode:vsix
python3 editors/vscode/test/run.py /tmp/graal-editor-test
```

Use `--vscode /path/to/Code` to select another desktop executable, `--java-home /path/to/jdk` to test a specific JDK, or `--native-worker /path/to/rote-nav` to run the same assertions on the native worker.
