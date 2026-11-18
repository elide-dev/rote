# JVM whole-release prototype

The campaign producer reads an exact binary JAR, its published sources JAR when available, and an ordered producer classpath. It packages declarations, exported names, Java references, source documentation and a compilation stub into a Maven attachment with classifier `rote-index`. The consumer reads that attachment after installation. The build uses JDK 25. The extraction target is JVM release 21.

## Commands

```sh
bazel run //jvm:rote -- produce lib.jar lib-sources.jar lib-rote-index.jar dep.jar
# A release without a sources classifier
bazel run //jvm:rote -- produce lib.jar - lib-rote-index.jar dep.jar
bazel run //jvm:rote -- query lib.jar lib-rote-index.jar declaration 'org.example.Api#run()'
bazel run //jvm:rote -- query lib.jar lib-rote-index.jar prefix Api
bazel run //jvm:rote -- query lib.jar lib-rote-index.jar references 'org.example.Dependency#value()'
bazel run //jvm:rote -- closure-references 'org.example.Dependency#value()' \
    lib.jar lib-rote-index.jar dep.jar dep-rote-index.jar
bazel run //jvm:rote -- own app/src lib.jar lib-rote-index.jar dep.jar dep-rote-index.jar
# Navigate from a reference token in the first release's matching source archive
bazel run //jvm:rote -- navigate org/example/Api.java 24 18 lib.jar lib-rote-index.jar dep.jar dep-rote-index.jar
bazel run //jvm:rote -- stub lib.jar lib-rote-index.jar lib-abi.jar
bazel test //jvm:rote_test
```

- `produce` accepts any number of dependency JARs in resolved classpath order. Compilation or archive validation errors leave the previous bundle in place. When the release has no sources JAR, pass `-` or omit the [Bazel rule](../bazel/rote.bzl)'s `sources` attribute. The index supplies binary declarations, exports and the ABI stub, records `sourceStatus=no-sources`, and reports reference queries as unsupported.
- `declaration` accepts a binary symbol with an optional `|kind` suffix. It returns a JSON array with signatures and, when produced, doc comments and source spans. `prefix` matches the last segment or the full exported path.
- `references` returns occurrences inside one release under its producer classpath. The query refuses units with unresolved compiler targets. Each row names the source unit and target origin, by artifact digest or platform marker, and the source position. `closure-references` accepts ordered pairs of binary and index JARs. This prototype binds a chain when every unit's producer classpath exactly matches the remaining suffix of that chain. It refuses a missing or reordered dependency, or a graph that needs per-instance binding. Branching closures and cross-version witness binding require the full JVM binder.
- `navigate` resolves a cursor on a recorded reference token in the first release and returns its `target`, the defining artifact SHA-256 in `origin`, the `definition` row with a source span, and `usages` across the supplied release chain. The file path is relative to the matching sources JAR. Lines and columns use javac's 1-based `LineMap` coordinates and exclude the end of the token. Definition spans identify the declaration start and may have a null end. Usages match the compiler-resolved symbol, kind and origin, including each referring artifact in `unit`. A missing or ambiguous occurrence, platform target, incomplete chain, or unavailable source facts produce an error. An edit requires a new source snapshot and matching index before using its coordinates.
- `own` compiles Java source files with annotation processing disabled and writes the experiment 11 own-declaration TSV to stdout. The dependency classpath consists of ABI stubs extracted from the supplied indexes in argument order. `stub` exports one stub for another compiler invocation.

## Embedding the reader in an IDE

Depend on the public Bazel Java library `//jvm:reader`. It runs on Java 21 and newer with Gson on the runtime classpath. Open the primary JAR and its matching `-rote-index.jar` Maven attachment. Reuse the immutable in-memory snapshot across queries.

```java
import rote.jvm.ReleaseIndex;

var release = ReleaseIndex.open(binaryJar, installedIndex, acceptedIndexSha256);
var declarations = release.query(ReleaseIndex.Operation.DECLARATION, "org.example.Api");
var names = release.query(ReleaseIndex.Operation.PREFIX, "Api");
var sites = release.query(ReleaseIndex.Operation.REFERENCES, "org.example.Api#run()");
// For a consumer compiled against precisely this release:
var consumer = ReleaseIndex.open(appBinaryJar, appIndexJar, acceptedAppIndexSha256);
var navigation = ReleaseIndex.navigate(java.util.List.of(consumer, release), "demo/App.java", 12, 23);
```

Supply `Path` values and the lowercase SHA-256 from the client's accepted publication or trusted inventory. The two-argument `open(binaryJar, installedIndex)` checks the binary binding and trusts the configured repository to supply the index bytes. File, digest, format and unsupported-reference errors propagate as `IOException`. Successful queries return caller-owned Gson JSON arrays. Check freshness and withdrawal under the client's admission policy before using a cached snapshot.

Attachments with matched Java sources include project-relative SHA-256 values in `sourceDigests` and a `referenceOrder` of `target`. All editors can binary-search the same occurrence array after opening the attachment. The reader scans older arrays without the ordering marker.

## Scope and data

Experiment 00's ClassFacts reads class files and Kotlin metadata for declarations and exports, selecting the multi-release entries visible to Java 21. Its RoteIndex javac plugin and RoteDoclet provide Java source facts. Experiment 11's StubJar builds the embedded ABI, and OwnDecls records consumer declarations.

A Java source set must recompile to the same complete class set and bytecode under the supplied classpath to supply source facts. The comparison normalizes the class-file header version, debug tables, stack maps, source filenames and optional method parameter metadata. A class produced for an older JVM can match when the Java 21 compilation yields the same instructions and symbolic references. Different code generation or a different selected multi-release implementation can yield a mismatch. Module descriptors supply binary package exports directly; declaration and reference source coverage is for ordinary types. The campaign is trusted to associate the authentic sources and binary, including source comments that compilation erases. A mismatch yields binary declarations with `sourceStatus=bytecode-mismatch`, and a reference query reports that references were not produced. Mixed or Kotlin source sets retain binary declarations and exports and report `unsupported-source-set` for source facts. Versioned Java source overlays and dependencies introduced through manifest Class-Path fall outside this recipe. Unsupported Java compilation options and unavailable dependencies can cause production to fail.

The `rote-jvm-whole-v1` ZIP contains three members:

| Entry | Content |
| --- | --- |
| `META-INF/rote/artifact.sha256` | Lowercase SHA-256 of the original binary followed by LF. Verified against the caller's binary before reading facts. |
| `META-INF/rote/facts.json` | Recipe revision and target release, binary and sources hashes (null when sources are absent), ordered classpath hashes, declaration and export maps, and source status. Produced source reference rows carry file, line, column, length, target, kind and origin. |
| `META-INF/rote/abi.jar` | The abi-v1 compilation interface generated from the same binary. |

The whole-object reader accepts archives up to 128 MiB compressed or expanded, 48 MiB per member and 32,768 entries. Bundle hashes are reproducible for identical inputs and tool versions. A repository hint locates a bundle. Matching its artifact field detects accidental substitution between releases. The pilot trusts the configured repository to supply the index bytes. Authenticated publication, withdrawal, full trust-policy verification, Bebop wire conformance, and demand-paged transfer belong to the larger specification and experiments.
