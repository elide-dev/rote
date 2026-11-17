# Open questions from the experiment groundwork (2026-11-15)

Collected from experiments 00–09 when each got its first implementation. Each
experiment's README has the detail. Budgets in draft contracts are not listed:
they can be changed freely until a contract is frozen.

## Results so far

| Exp | Contract | First verdict |
| --- | --- | --- |
| 00 useful coverage | **frozen, scored** | narrow/redesign. Correct, but 29% unit coverage and 16% avoided work. |
| 01 codecs | draft | strict Bebop smaller (0.94×) and faster to validate than canonical Cap'n Proto |
| 02 storage layout | draft | byte-aware cuts. Declaration-range alignment does not earn its cost. |
| 03 selection | draft | retain baseline (lazy views, no normalizer) under the warm-CPU cost model |
| 04 invalidation | draft | retain conservative unit-level. Store too small to tell strategies apart. |
| 05 trust and freshness | draft | narrow/redesign: no candidate meets 0.99 freshness during log or witness outages |
| 06 query execution | draft | SIMD helps warm, large leaves only. Cold queries are decompression and SHA-256. |
| 07 search | draft | names and paths are strong. Doc-text queries reach MRR 0.47 against a 0.50 target. |
| 08 evolution | draft | 0 wrong answers across 3 clients × 7 snapshots. Every expansion lacks a named consumer. |
| 09 pilot | draft | narrow/redesign. Serving is correct and cheap, but coverage carries over from 00. |

## Decisions that change the plan

1. **00 evaluation-v2 narrowing.** Choose which to try first: partial answers
   (reused scope plus local fallback), a declaration/export context projection
   (declarations repeat across 190 redundant keys, exports across 249), or
   producer-published build-script outputs. 09 can re-run any of them
   unchanged.
2. **01 runtime pairing.** Every timing ratio is truffledata on the JVM against
   Cap'n Proto in native Rust. Should scoring require a same-runtime pair, or
   SVM numbers?
3. **01 Cap'n Proto validation.** Canonical Cap'n Proto accepts non-zero
   padding, so validation is timed as a re-encode and compare. Score it that
   way, or build a schema-aware single-pass validator first?
4. **03 cost model.** Normalization pays back after about 2,200 queries for
   warm-CPU reference queries, but after about 28 for a fresh client measured
   in bytes. Which model decides?
5. **04 store size.** At 800 units a clean rebuild costs 0.24 s, so the
   strategies can't be separated. Should budgets target a larger store?
6. **05 offline clients and checkpoints.** Do offline clients count toward
   availability? Should a current checkpoint stay required for continued use
   (LIFE-8)? It sets how long a client can stay offline. Withdrawal window:
   24 h or 6 h? Witness policy: 2 of 3 or 3 of 3?
7. **06 hashing boundary.** Should SHA-256 count per query or be cached at
   admission? Which backend is the reference? Hardware SHA made cold queries
   2.8× faster. Should decompression be inside the cold boundary?
8. **07 embeddings.** Should a small pinned local embedding model be allowed,
   downloaded in `build`? Should results collapse across versions? About 3.4
   of the top 10 are the same item in another version.
9. **08 consumers.** Name consumers for decl@2, the resolver bindings, the
   rehash and the second toolchain. Without them the draft rule rejects each
   expansion. Also: support windows and the mandatory client set (DEC-7).
10. **09 tree encoding.** Declaration-tree objects still use placeholder JSON.
    Define a Bebop schema for them before freezing the profile?

## Spec gaps and ambiguities

- **Dictionaries (ENC-11):** neither codec enforces dictionary rules. Unused
  entries and out-of-range indexes pass both. Order depends on the codec.
  (01)
- **Object cap:** count-only cuts can't keep leaves under 256 KiB. Real
  signatures reach 135 KiB. (02)
- **Merging layers:** no rule for merging a complete layer with a partial
  one, and none on whether a normalized root must list every in-scope
  instance. (03)
- **Withdrawal cascade:** should withdrawing a package also withdraw dependent
  units? Today their references become unresolved and they stay served. (04)
- **Completeness:** can a references answer be complete while some
  references are unresolved? Related: when a unit's references were never
  produced, both 00's `answer()` and 06's engine return an empty "complete"
  answer. 09 refuses these. 00 and 06 should too. (04, 09)
- **Discovery records:** one record lists several roots but embeds one status
  and one bundle, and every status renewal forces a re-issue, which roughly
  doubles renewal cost. (05)
- **Key retirement:** after a key is retired, records with no log position
  (embedded statuses, bundle admission/result records) can't be verified by
  new clients. 05 added inclusion proofs for bundle records. (05)
- **Client state loss:** a client that loses its state accepts a
  pre-withdrawal record again and treats the withdrawn root as fresh. (05)
- **Purge scope:** it can be read two ways. Both give the same result on 00's
  data. (05)
- **FRESH-2:** "compatible variant" doesn't say compatible for which client.
  (08)
- **Withdrawn status:** it's unclear whether withdrawn status records stay
  listed. (08)
- **Rehash (EVOLVE-6):** a rehash strands sha256 links inside linked layers,
  so a client that drops sha256 loses declarations. (08)
- **INTEROP-3:** cited by the 08 briefing, but absent from the current spec.
  (08)

## Upstream (truffledata, not modified)

- The fixture loader silently merges repeated map keys.
- The profile identity string has a stray trailing comma.

## Status after experiments 10–15 (2026-11-16)

Headline (15, unscored): the Rote client opened 0 dependency files in every
run. Cold time to ready vs baseline:

- **JVM:** 2.2 s against JDT LS's 10.8 s, with every query answered (JDT LS
  answered 0.56).
- **Rust:** 2.9 s against rust-analyzer's 7.2 s, but 0.47 of queries
  answered (rust-analyzer 0.89).
- **TS:** 1.4 s against tsserver's 1.9 s, with 0.80 answered (tsserver 0.92).

Next steps, in order:

1. **Rerun 15 on the current binder.** 15 pinned 11 at `7be9959`, before
   rounds 2 and 3. Rebuild 14's usage shards against the current binder,
   then rerun 15. TS references now bind at 0.995 and Rust at 0.65.
2. **Fix false completeness.** One references query in each of Rust and TS
   was claimed complete with one occurrence missing. Publish per-target edge
   counts per release so the client can detect a missing edge.
3. **Restate the cold-latency gate.** It should be one round trip plus a local
   budget. A 20 ms gate cannot be met at 20 ms RTT (12, 13, 15).
4. **Rust condition coverage.** Store items once with `cfg(feature)`
   predicates read from source, rather than per-feature profiles. About 1.1M
   Rust references are unbound because their feature or build-script class
   was never produced.
5. **Spec changes.** The plan's §6 lists them: split fact identity into an
   intrinsic identity and a binding context (FLOW-3/4), and add
   per-release, per-condition interface artifacts. Kotlin interface tables
   need JVM binary names.

## Kotlin on the JVM (2026-11-16)

From the Kotlin round of 00 (JVM), 11 and 11/interface (unscored):

- **Kotlin references are producible and bind soundly.** kotlinc (K2) with a
  FIR checker plugin indexes Kotlin dependency sources, named like ClassFacts
  names declarations. 11 binds Kotlin references at 0.995 with 0 different;
  Kotlin consumers indexing own code over ABI stubs bind 11,489 of 11,491 with
  0 wrong and 0 dependency files opened. 15's Kotlin run is pending the
  Maven/Elide corpus.
- **A release does not publish how it was compiled.** KMP `-jvm` sources jars
  lack the source-set graph (reconstructed from directory names); no release
  publishes its compiler flags (opt-ins, language features, explicit API) or
  compiler plugins. kotlinc reports errors in 126 of 180 producer variants.
  Should a producer record publish the compiler arguments, as Rust facts record
  features and cfgs?
- **KMP root coordinates are not JVM units.** Maven resolves a KMP coordinate to
  a klib-metadata jar with no class files (Gradle follows module metadata to the
  `-jvm` artifact). Such units have no JVM references and their consumers have
  no JVM compilation. Neither Maven nor Elide picks the `-jvm` variant;
  the Java worker's linkage-v1 facts (below, item 5) now forward roots to it.
- **Kotlin needs a wider witness than Java.** Extension functions from imported
  packages, implicit receivers and Java synthetic properties make any
  same-named declaration in a changed jar relevant. The conservative name
  witness alone left 12% of Kotlin references unbound when consumers resolved
  other kotlin-stdlib versions; kotlinc pairwise tables (about 6 CPU-s each)
  recovered all but 814. Per-file import sets in the shard would narrow it.
- **Kotlin built-ins are toolchain facts.** `kotlin.String`, `List` members
  come from the compiler's built-ins, so their targets are `toolchain|builtin:`
  and depend on the Kotlin compiler version, not on kotlin-stdlib's.
- **Interface artifacts for Kotlin must keep `*.kotlin_builtins`** (and
  `*.kotlin_module`): without them kotlinc treats every built-in type as
  inaccessible, though references still resolve.
- **Interface tables carry two names for one Kotlin item**: the Kotlin-level
  key and the JVM binary names Java code uses (`jvm_names`). Class literals are
  items of their class. Should the spec name both forms?

## Demand scaling (16, 2026-11-16, JVM)

- **Release objects should be demand-addressed.** Re-cutting 11's shards into
  verified pages keyed by class, member, name, site and target, with 11's
  binder over lookups, binds identically (322,288 sites, 0 different) and
  makes consumer cost follow use: cold p95 0.5–20 ms instead of 33–6,700 ms,
  peak RSS 60–120 MiB instead of 1.5–2.6 GiB. Should the spec define the
  published release object as page-addressed by these keys rather than one
  blob per release?
- **Witnesses still touch every changed jar.** The name-family and Kotlin
  witnesses look up names in each closure jar that differs from the
  producer's. Bounded per lookup, but proportional to closure drift.
- **kotlinc needs a lazy classpath.** Over directories it opens 10–32% of stub
  classes; over jars it maps everything. A verified fetch-on-open classpath
  (shared with javac's on-demand stub pages) would close the last
  size-proportional own-code cost.

## JVM hardening (2026-11-16, Java worker's branch)

Gradle was removed from the experiments by decision (Sam, 2026-11-16). JVM
consumers now resolve with Maven or Elide 1.6.3 (00's corpus revision 3; see
00/jvm's README). Questions this raised:

1. **Revision 1's Gradle locks were not cold-reproducible.** Three
   `gradle-jvm21` configurations needed POM and module checksums that a lock
   taken on a warm cache never recorded. Revision 3's Maven and Elide locks
   were taken from empty caches and verified by a second cold build. Should
   every lock get a cold-build check before it is committed?
2. **Elide isolation.**
   - Elide reads the account's `~/.m2` and `~/.elide` whatever `HOME` says.
     The harness denies both with `sandbox-exec`.
   - Elide serves some coordinates from jars bundled with its own Kotlin
     toolchain. The harness copies those only when their bytes match Central's.
   - Should Elide gain an upstream flag to ignore user caches (or honour an
     `ELIDE_HOME` / `user.home` override)?
3. **Elide's lockfile is opaque.** `.dev/elide.lock.v2.bin` has no published
   format, so 13's lock-only establishment reads `elide-lock.json`, which the
   harness writes. Could Elide publish the format, or export the lock as JSON?
   `elide project export` exports only the manifest today.
4. **Declarations depend on optional classpath entries.**
   - The doclet names a member by its parameter types, and javadoc can name a
     type only when it is on the classpath. So a doc comment joins only when
     optional parameter types are present.
   - With the whole classpath as each Elide unit's closure, this made 611
     declarations bound-but-different. Unit closures are now read from the
     POMs Elide resolved.
   - Should the declaration condition record the optional dependencies
     present? Or should producers publish declarations from a fixed, documented
     classpath that consumers accept as such?
5. **Code-free releases.**
   - Kotlin Multiplatform roots resolve to jars without classes under Maven
     and Elide.
   - The producer now publishes linkage facts read from the POM and `.module`
     JSON (linkage-v1), and consumers follow them by table lookup.
   - The result is a closure that Maven itself would not compile against. Is
     that the intended semantics, or should linkage feed indexing only?
6. **IntelliJ baseline.** Every route to JetBrains shared indexes needs
   JetBrains terms accepted; even the open-source builds ship the JetBrains
   Open-Source Build Terms. Options: accept the terms for a benchmark
   machine, build from source without shared indexes, or keep JDT LS. See 15's
   README.

## First run on the merged JVM code (2026-11-17, UNSCORED)

Clean 00/jvm rebuild on corpus revision 3, then 11 (JVM) and 12's JVM store.
00's analysis, 11/interface's run and 16's build were still running at the time
box; 13, 14, 15 and 16's run were not started.
11: results/20261117T005423Z-c6b646b7.

- **Kotlin binding regressed on Maven/Elide closures.** Kotlin references bind
  at 0.770 (0.995 on the Gradle corpus), with 0 different: 97,497 sites are
  held back by the Kotlin name witness and 53,078 by file taint. Revision 3's
  consumers resolve other kotlin-stdlib / kotlinx versions than the producers'
  POM closures. Are kotlinc pairwise tables being demanded for these sites (only
  50 of 191 demanded tables were consulted), or does the witness blame several
  jars at once, so no single table applies? Per-file import sets would narrow it.
- **Java bound-but-different is back: 1,185 references, 643 declarations.**
  Examples are jackson-datatype-jsr310 (local `unresolved|PERIOD` where the
  producer resolved the field) and springdoc-openapi-starter-common
  declarations. Same shape as the optional-classpath question (JVM hardening,
  item 4); the unit closures from POM edges did not remove all of it.
- **Linkage reaches consumer-own components.** A pairwise table was blamed on
  `ktor-client-okhttp-jvm`, the consumer's own `-jvm` artifact reached by
  linkage from its KMP root; it has no producer facts. The build now skips such
  tables. Should linkage forward a consumer's own root at all?
- **Stale build trees break downstream.** 11's (and 14's and 16's snapshot)
  `build/jvm/clients` kept Gradle-era client files; `run` read them. Builds
  should remove client files for configurations no longer in the corpus.

### Follow-up: 11 JVM soundness on corpus revision 3 (2026-11-17, UNSCORED)

11: results/20261117T011619Z-f06551ef. Bound-but-different is 0 again (was
1,185 references and 643 declarations). Both causes were classpath differences
between a release's producer POM closure and the consumer's unit closure: a
producer jar the consumer lacks (`jackson-datatype-jsr310` without
`jackson-databind`) and a consumer jar the producer lacked (optional
`spring-web` for `springdoc-openapi-starter-common`). The binder now leaves
those facts unbound (11's README). Open:

- **Why does a consumer's `jackson-datatype-jsr310` closure lack
  `jackson-databind`?** A compile dependency of jsr310 missing from its unit
  closure in jib-core, springdoc and swagger-parser looks like a 00 closure bug
  (mediation or exclusion applied to the wrong node), not a real classpath.
- **Root artifact in its own dependencies' closures.** In the
  ktor-client-okhttp and springdoc configurations, dependency units' closures
  contain the configuration's own artifact (kind `private`). This alone holds
  back 72,548 of the Kotlin name-witness rejections (46%). Is local truth for
  those units computed with the root on the classpath, and should it be?
- **Producer classpath jars without tables.** Producer closures name jars that
  are not produced releases (`httpcore:4.4.13`, the producers' kotlin-stdlib
  versions). Without their class and member lists the binder cannot decide
  javadoc joins or the Kotlin name witness: 42,676 Kotlin rejections, and part
  of the 28,228 exports and 15,695 declarations now unbound (split not counted). Should the producer publish a
  class/member list for every classpath jar it compiled against?

### Follow-up: closure fixes and producer classpath tables (2026-11-17, UNSCORED)

11: results/20261117T014815Z-26dc2c1c. Both closure defects were 00's Elide
POM reader: parent `<dependencies>` were not inherited (jsr310 lacked
jackson-core/databind), and jars without a POM in Elide's repository
(kotlinx-coroutines-core-jvm, jakarta.annotation-api) got the whole classpath,
root included, as their closure. Fixed, with the producer now publishing class
and member tables for its 22 classpath jars that are not produced releases.
Bound-but-different stays 0; declarations and exports bind fully; Kotlin
reference coverage 0.770 to 0.946, Java 0.986 to 0.996, mixed 0.950 to 0.953.
Open:

- **00's v2 analysis rerun (results/20261117T020107Z-9dd1884f):** 0
  correctness failures under claimed rules (was 7), declaration/prefix query coverage
  1.000, references 0.715. The per-type check refused no unit.
- **Remaining reference unbinding is mostly file taint (128,654) and real
  classpath differences** (60,526 unresolved on the producer's classpath,
  57,068 producer jar absent on the consumer, mostly mixed units). Is per-file
  taint too coarse (per-class reachability instead)?
- **Who publishes a table for a jar that is only on a consumer
  closure?** Tables cover producer classpaths only; a consumer closure jar
  that no producer saw and that is not itself produced still has no table.

### Demand link step in 14 and 15 (2026-11-17, UNSCORED)

16's demand binder is now 14's and 15's default JVM link step (14's
`[client] jvm_link`, `ROTE_JVM_LINK=whole` for comparison). It now carries 11's
f06551e rules (removed jars, file taint, `doc_check`), each decided from pages.
14's exhaustive check matches 11's `bind_all` on all 14.26 M bound sites of 35
configurations. 14's 8,299 queries give the same answers both ways
(14: results/20261117T022949Z-9dd1884f demand, 20261117T022825Z-9dd1884f whole).
15 (results/20261117T022210Z-9dd1884f): 8 Java and 4 Kotlin consumers, every query
answered, 0 wrong, 0 dependency files opened. Client peak RSS went from 312–1,022 MiB
to 90–161 MiB (whole → demand, 4 configurations). Java TTR is 4.8× JDT LS's at
broadband (the 5× gate fails).
Open:

- ~~**14 reports 681 wrong occurrences (93 queries), mostly moshi-kotlin.**~~
  Resolved (14: results/20261117T024543Z-43da4c8e, UNSCORED): 14's truth was
  wrong. All 681 sites hold exactly the query target in the answering unit's
  local facts; the units were Kotlin-only libraries (okio-jvm, ktor-*,
  kotlinx-*, okhttp, clikt) that 00's scope rule drops because it tests
  `classes_indexed` (Java index) only. A second 14 bug, a tuple-vs-string
  comparison, hid them from the "outside 00 scope, in local facts" column.
  14's truth now counts Kotlin-indexed units: 0 wrong, 8,524 queries, bound
  fraction 0.997. No binder change.
- **Pairwise tables are re-read per blamed site on the demand path** (541 fetches
  against 6 in 14), which inflates query bytes (p95 18.6 → 31.9 KiB). Cache per
  session, or publish them as pages.
- **12's JVM workload capture runs 00's whole v2 analysis** (over 10 min, about
  25 GiB) and blocks 12 → 13 → 15 rebuilds after any 00 change. Capture from
  00's published facts instead? 13's JVM run is pending it.
- **15's own-code step dominates large consumers** (hibernate-core: 140 s javac
  per client run). It is not dependency work, but it sets TTR. hibernate-core was
  not run.
- **Cold per-query p95 budgets fail in 15** (Java 141 ms tier 3, Kotlin 59 ms at
  broadband). Demand pages add a manifest → directory → leaf chain per release
  touched.

### Kotlin-only units outside 00's JVM references scope (2026-11-17)

- **00's `dependents_scope` (rotejvm/analyze.py) keeps only units with
  `classes_indexed > 0`**, javac's Java index. Pure-Kotlin libraries
  (okio-jvm, ktor-*, kotlinx-*) have Kotlin references facts but are never in
  a references scope, so 00's references answers, its coverage, and 12's
  captured workload all leave them out. 14 fixed its own restatement of the rule.
  Should 00 count `kotlin_files_indexed` too? That needs 00's v2 analysis
  and 12's capture rerun (over 10 min, about 25 GiB), then 13 and 15.

## Decisions taken (2026-11-17, spec 0.15)

The settled questions above are recorded in the spec ("Decisions and evidence
needed", each entry marked decided, deferred or open) and listed in
[README.md](README.md) under "Decisions". In short:

- **"Decisions that change the plan":** 1 is superseded by 10–16. 2, 4, 5, 7,
  8, 9 and 10 are decided. 3 waits for encoding freeze. 6 is deferred until
  the trust path is built.
- **Spec gaps:** all closed in 0.13–0.15, except merging a complete layer with
  a partial one (a proposed addition) and client state loss (an accepted
  risk).
- **JVM questions:** linkage changes the closure and marks forwarded
  instances; it never forwards a consumer's own root. A jar only a consumer
  closure contains gets its table from an ordinary indexing request. 00's
  Kotlin-only scope fix and a cheaper capture for 12 are to be done first on
  the JVM freeze path.
- **Sam's decisions (spec 0.16):** registry-attested admission is adopted and
  accepted by default; IntelliJ with shared indexes and Kythe become JVM
  baselines in 15; the draft gates are 4× for time to ready and 1.4× for store
  size; the Elide asks are filed (elide#1902, elide#1903). Redistribution
  policy awaits legal review, and the licence is pending.
