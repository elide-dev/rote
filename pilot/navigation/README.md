# JVM navigation example

From the repository root, run the two-module example with Bazel. It uses the pinned JDK and runs entirely on the local machine.

```sh
bazel run //pilot/navigation:demo
```

The reader starts at a call to `WordFactory.unsigned(int)` and returns the defining source location and the recorded usages in the two modules. The demo holds the verified indexes open in one JVM and replays two unsaved buffers. First, two blank lines move the declaration. The binary digest stays the same, so the original caller index still binds. Next, a cast changes one call to `unsigned(long)`. The demo checks both overloads’ usage sets, then discards the buffers and queries the original snapshots. Each stage checks exact expected source positions.

## Run on Graal

Pass a local Git clone of Graal that contains commit `370893e99663ea92e427818e6455f31a0230b29d`. The Python 3 adapter reads the pinned Git objects into a temporary directory, regardless of the branch checked out.

```sh
python3 pilot/navigation/graal.py /path/to/graal
```

This runs the same reader on the 12 Java files in `org.graalvm.word` and the 123 in `org.graalvm.nativeimage`. From `UnmanagedMemory.java` line 87, column 35, the clean result is `WordFactory#unsigned(int)` with three usages. The cast moves one site to the `long` overload and leaves two in the `int` set. Declaration locations begin at the first annotation when present. [Pinned SDK sources](https://github.com/elide-dev/graal/tree/370893e99663ea92e427818e6455f31a0230b29d/sdk/src)

## Inspect a snapshot

Both commands accept `--output` with a new directory. This example keeps the fixture and queries the edited call independently.

```sh
snapshots="$(mktemp -d)/snapshots"
bazel run //pilot/navigation:demo -- --output "$snapshots"
bazel run //jvm:rote -- navigate example/Memory.java 5 24 \
  "$snapshots/application-buffer/module.jar" "$snapshots/application-buffer/module-rote-index.jar" \
  "$snapshots/library-buffer/module.jar" "$snapshots/library-buffer/module-rote-index.jar"
```

Use `application/` and `library/` for the clean pair. Each directory includes the exact sources for its version. A cursor is a source-archive-relative path and a 1-based javac line and column. The CLI returns JSON. A host can open each index once and call `ReleaseIndex.navigate` repeatedly. [Reader API](../../jvm/README.md)

The example stages buffers privately and rebuilds the **whole edited module** with the existing producer. It reuses the other module when its recorded dependency digests still match. These are correctness checks for the Java 21 reader. The compiler/Truffle workload, general invalidation after API changes, and paired measurements inside Studio and IntelliJ are the next feasibility tests. [Graal benchmark plan](../../experiments/15-time-to-ready/GRAAL-IDE-PLAN.md)
