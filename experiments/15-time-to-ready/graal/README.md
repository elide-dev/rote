# Graal compiler-stage benchmark

This experiment compares native Elide javac and a JVM-hosted JDK 25 javac on calls to `TruffleCompilerRuntime.resolveType`. It uses Graal revision `b8f15b0730d7dc74225bb16d6e214c0ab25afc9b` with matching JDK 25 mx build outputs for the compiler, Truffle and SubstrateVM projects and their dependencies. Build those projects in the checkout with mx before running the benchmark. Use Python 3, a full JDK 25 and an Elide distribution with embedded javac. Elide 1.6.3 was tested.

From the Rote repository root, run

```sh
bazel build //editors/vscode/server:server_deploy.jar //jvm:rote_deploy.jar
python3 experiments/15-time-to-ready/graal/compare.py /path/to/graal \
  --javac /path/to/jdk-25/bin/javac --elide /path/to/elide
```

Candidate preparation runs once. It uses the editor's Java source inventory and spelling index, then checks whether each source project's declared dependencies reach the Truffle definition. On this revision 24 spelling matches yield 16 candidate files in nine project groups. Each compiler gets identical explicit sources, mx binary classpaths and module options. A javac plugin checks which runtime it is executing in and uses the existing RoteIndex extractor to emit compiler-resolved occurrences.

Each reported time sums nine sequential, fresh compiler processes including plugin execution and fact serialization. Verification checks the complete set of occurrences for the two overloads. The two-argument calls are at lines 67 and 89 of `AbstractKnownTruffleTypes.java`. The three-argument calls are at line 73 there and line 300 of `TruffleCompilerRuntime.java`. The driver also checks the source columns, declaring type and erased parameter types.

Project preparation, candidate discovery, output verification and editor startup are outside the timer. The benchmark assumes that the existing compiled dependencies match the sources. Establishing that match and updating it for unsaved edits are separate IDE requirements. All benchmark outputs are temporary.
