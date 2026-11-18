# Browse the pinned Graal checkout

Run these commands from `experiments/17-intellij-index`. The measured host has the populated repository and a separate clean consumer worktree at the paths below. The loopback server needs only read access.

```sh
python3 -m http.server 18745 --bind 127.0.0.1 --directory build/full-repository
```

In a second terminal, build the plugin once and open the checkout. Set `ROTE_IDEA_HOME` to the installation of IDEA IU-263.7307.200 if experiment 15's installation is unavailable.

```sh
python3 workspace.py build
python3 workspace.py open build/full-consumer http://127.0.0.1:18745/
```

The launcher selects the manifest by Git HEAD. The disposable IDEA project exposes the whole worktree, opens Java as text, and installs the experiment's registered Go to Declaration and Find Usages actions. Its object cache is shared across launches. The launcher performs no compiler or publisher work. A previously downloaded revision can be used offline for queries whose objects are cached.

## Publish from build inputs

Use Python 3.11+, Bazel 9.3.2, mx 7.87.1, Maven and the pinned macOS arm64 LabsJDK. Use a fresh **producer** checkout for a fresh capture. Maven's incremental build may skip javac in an already built reactor. Keep the consumer checkout separate so generated files and local Maven output cannot satisfy attachment tests. Allow network access for the producer to resolve the upstream build and Maven dependencies. The additional suites for the JS and Python embedding fixtures are sibling repositories.

```sh
export JAVA_HOME="$HOME/.mx/jdks/labsjdk-ce-latest-jvmci-25.4-b23_aarch64/Contents/Home"
mkdir -p build/reproduce
cd build/reproduce
git clone https://github.com/elide-dev/graal.git graal
git -C graal checkout --detach b8f15b0730d7dc74225bb16d6e214c0ab25afc9b
git -C graal worktree add --detach ../consumer HEAD
git clone https://github.com/graalvm/graaljs.git graaljs
git -C graaljs checkout --detach c2331f7187696c9ff4547a393c9a2953669ecb2c
git clone https://github.com/graalvm/graalpython.git graalpython
git -C graalpython checkout --detach dd115ab3c2511c2e06bacc87b69f86dd68a66ba5
cd ../..
g=build/reproduce/graal
c=build/reproduce/capture
r=build/reproduce/repository
python3 full/pilot.py "$g" "$c"
python3 full/seed.py "$g" "$c" build/reproduce/pilot-repository
# For the two-unit acceptance test, serve pilot-repository and run check_window.py with --partial.
python3 full/capture_units.py "$g" "$c"
python3 full/capture_visualizer.py "$g" "$c"
python3 full/example_deps.py "$g" "$c"
python3 full/capture_examples.py "$g" "$c"
python3 full/capture_gate.py "$g" "$c"
python3 full/capture_auxiliary.py "$g" "$c"
python3 full/capture_upgrade_tests.py "$g" "$c"
python3 full/truth.py "$g" "$c"
python3 full/seed.py "$g" "$c" "$r"
python3 full/report.py "$r"
```

The pilot wraps the compiler executable passed to mx. It preserves javac's arguments and adds a listener to the compilation. A separate classfile pass reads the invoke instructions. The full publication also captures Maven main and test invocations, annotation processor output, the dynamic Espresso benchmarks, the JDK 25 patch overlay and the gate's generated example POM. Three Visualizer Upgrade tests live outside its Maven test roots. Their auxiliary compilation uses Upgrade's classpath and Data's reactor test dependencies. Sulong's native TCK prerequisite failed on the host SDK. Its Java unit compiled with the declared JUnit and Polyglot TCK inputs. A language build and its native test results are distinct from Java publication coverage.

The repository serves a revision ref and SHA-256 objects. Per-file cursor pages link to declaration and usage shards keyed by compiler origin and symbol. Separate attachment objects hold sources and documentation. In the editor context menu, **Rote: Show Documentation** fetches the selected declaration’s documentation. Compiler context objects retain ordered inputs and effective release. The capture stores compiler archives by content digest so subsequent builds can replace a local JAR without changing the selected class bytes. The system image and release-17 signatures come from the same pinned LabsJDK. The platform catalog includes module descriptors. Source and documentation coverage varies by declaration. A binary declaration can carry its origin without a matching source span. The CLI and VS Code interoperability probe use the same pages and attachment digests as IDEA.

## Verify the served snapshot

```sh
url=http://127.0.0.1:18745/
python3 full/check_idea.py build/full-consumer "$url" --edit-test --extended
python3 full/check_window.py build/full-consumer "$url"
python3 full/check_idea.py build/full-consumer "$url" --latency
python3 full/check_delivery.py build/full-consumer build/full-repository
python3 full/check_vscode.py build/full-consumer "$url"
python3 full/benchmark.py build/full-consumer build/full-repository build/new-visible-trials
python3 full/report.py build/full-repository --trials build/new-visible-trials/trials.json
python3 full/audit_pages.py build/full-repository
python3 full/sample.py build/graal build/full-pilot-4 build/full-repository build/full-consumer
```

Find Usages has independent completeness certificates for the two requested overloads. The certifier checks compiler results, missing candidate files, failed compilation contexts, the published call positions, and the full tracked inventory. Other symbols return explicitly partial project results. Dirty sources can invalidate an otherwise certified result. The cursor audit counts published columns where the reader can identify a source or binary declaration, an ambiguous selection, or a missing origin or declaration. It cannot establish semantic accuracy at untested locations or count tokens for which javac emitted no range.

[Visible results](RESULTS.md) · [Measured coverage and trials](MEASUREMENTS.json) · [Independent compiler sample](COMPILER-SAMPLE.json) · [Cursor availability by suite](CURSOR-COVERAGE.json) · [Benchmark contract](BENCHMARK.md)
