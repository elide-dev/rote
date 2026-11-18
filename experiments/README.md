# Rote experiments

These experiments test the costly assumptions behind Rote 0.11. **Each
implemented experiment's README and BRIEFING status line give its state.
`00-useful-coverage` has a frozen contract and a scored result in `evidence/`.
Experiments 01–16 have draft contracts and unscored runs. No experiment has
accepted results.** Decisions and spec gaps raised so far are collected in
[OPEN-QUESTIONS.md](OPEN-QUESTIONS.md). The shared runner's own tests use
temporary fixtures.

Start with `00-useful-coverage`, build the smallest core needed for
`09-end-to-end-pilot`, and implement other comparisons when their capabilities
are in scope. Numbering is stable execution order, not a promise that all ten
must be implemented before a pilot.

## First wave (00–16): learnings and spec feedback

Summary of the runs dated up to 2026-11-17. **Every number below is UNSCORED** unless marked:
only 00's Rust v1 run has a frozen contract and a scored result. Most runs are
single measurements on a shared machine. Where runs disagree, the newest is
quoted and the older one named. Detail is in each experiment's README and in
[OPEN-QUESTIONS.md](OPEN-QUESTIONS.md).

**Premise.** A consumer indexes only its own code. Every dependency fact comes
from metadata a registry or author produced for that release (producer
backfill). Any dependency re-indexing on the client counts as failure.
Reuse between consumers with identical contexts, which 00 v1 tested, was the
wrong model: scored, it gave 29% unit coverage and 16% avoided work.

### Where each ecosystem stands

| | State | Newest figures | Limit |
| --- | --- | --- | --- |
| **JVM (Java + Kotlin)**, Maven and Elide (Gradle removed by decision) | Works end to end | [15](15-time-to-ready/README.md): 8 Java and 4 Kotlin consumers, every query answered, 0 wrong, 0 dependency files opened. Java cold time to ready 4.8× faster than JDT LS at broadband (range 1.9–8.1; it passes the draft 4× gate, which was 5× until 2026-11-17; the first run on 4 Gradle-era configurations gave 5.0×), dependency CPU 182× lower, bytes 0.07 of JDT LS's. [11](11-link-binding/README.md): references bound 0.983 (Java 0.996, Kotlin 0.946, mixed 0.953), declarations and exports fully bound, 0 bound-but-different. [14](14-usage-sites/README.md): 8,524 usage queries, 0 wrong, bound fraction 0.997. | File taint and real classpath differences (249,068 unbound sites). No Kotlin baseline. Own-code compile sets TTR for large consumers. |
| **Rust** | Sound, low coverage | [11](11-link-binding/README.md) round 3: references bound 0.651, declaration units 0.693, 0 bound-but-different. [15](15-time-to-ready/README.md) first run (11 pinned before rounds 2–3): 0.47 of queries answered (rust-analyzer 0.89), TTR 2.0×, dependency CPU 37× lower. | Feature and cfg condition coverage: 1.1M of 1.4M unbound references sit in condition classes no producer profile built. Also build-script outputs, macro provenance, type-dependent edges. |
| **TypeScript/JavaScript** | Sound, references bind, small gain | [11](11-link-binding/README.md) round 3: references 0.995, declaration units 0.830, 0 bound-but-different. [15](15-time-to-ready/README.md) first run (same old pin): 0.80 answered (tsserver 0.92), TTR 1.2×. | Peer dependencies, augmentations in the consumer's program (37.9k missed occurrences in [14](14-usage-sites/README.md)), `@types/node` and lib globals. tsserver is already fast, so the gain is bytes, not CPU. JS consumers unmeasured. |

### Cross-cutting lessons

- **Exact-context keys fragment.** Under an exact key, Rust admits 751 of
  4,873 producer comparisons although 2,927 have equal declarations
  ([00](00-useful-coverage/README.md)). Leave-one-out unit coverage is 0.290
  (Rust), 0.208 (JVM) and 0.000 (TS).
- **Split intrinsic facts from binding context.** Per identity, facts are
  mostly invariant: JVM items 96.4% and edges 99.2%; Rust items 24.5% raw but
  93.2% once presence is a predicate; TS 81.8% and 98.3%
  ([10](10-context-factoring/README.md)). A different dependency release
  almost never changes a fact. Binding then has to be a checked link step
  with an explicit *unbound* state: 11 reached 0 bound-but-different in all
  three ecosystems.
- **Declarations depend on the classpath.** Javadoc joins and optional
  parameter types made 611 declarations bound-but-different, and later 1,185
  references and 643 declarations on the Maven/Elide corpus. A per-type
  classpath check that leaves such facts unbound brought both to 0, and 00's
  JVM v2 analysis from 7 correctness failures to 0.
- **Producers should publish tables for every classpath jar.** Class and
  member lists for the 22 producer classpath jars that are not produced
  releases (9.9 CPU s, 0.9 MB), together with the two Elide closure fixes,
  raised Kotlin reference coverage from 0.770 to 0.946 and bound every
  declaration and export
  ([11](11-link-binding/README.md)).
- **Code-free releases need linkage facts.** Maven and Elide resolve a Kotlin
  Multiplatform root to a jar without classes. Linkage facts read from the
  POM and `.module` file forward the root to its `-jvm` artifact; all 10
  Kotlin configurations then index
  ([11/interface](11-link-binding/interface/README.md)).
- **An interface artifact per release is enough for own-code indexing.**
  Consumers compiling over producer stubs bound 226,884 of 226,907 Java and
  11,970 of 11,972 Kotlin dependency references, 0 wrong, 0 dependency files
  opened. Kotlin needs JVM binary names, class-literal items and
  `*.kotlin_builtins` kept in the stubs.
- **Demand-addressed pages make consumer cost track use.** Same bindings
  (14.26M sites, 0 different), cold p95 0.5–20 ms instead of 33–6,700 ms,
  client peak RSS 90–161 MiB instead of 312–1,022 MiB in 15
  ([16](16-demand-scaling/README.md), [12](12-shard-layout/README.md)). Page
  count, not bytes, sets cold cost. Paged stores are 1.41–1.66× the whole
  objects (the budget fails: 1.4 since 2026-11-17, 1.25 before).
- **Completeness claims need per-target counts.** 15's first run claimed one
  references answer complete with an occurrence missing in each of Rust and
  TS. 00 and 06 return an empty "complete" answer when references were never
  produced.
- **The cold-latency gate is misstated.** 12 meets it locally (p95 0.2–7.3
  ms), but 20 ms cannot be met at 20 ms RTT: 13 measured 20.8–30.1 ms with a
  cached manifest, and 15's JVM run 87 ms (Java) and 32 ms (Kotlin). It
  should be a round-trip count plus a local budget.
- **Lock-only context establishment is nearly free.** At most 0.0043 of
  baseline CPU, 0 dependency files opened, 432 of 432 tampering attempts
  rejected; exact in 15/18 Rust, 22/24 JVM and 19/30 TS configurations
  ([13](13-closure-vector/README.md); the JVM figures predate corpus
  revision 3).
- **Truth and scope bugs hide in the harness.** 14 reported 681 wrong
  occurrences that were all correct: 00's scope rule tests the Java index
  only and drops Kotlin-only units (okio, ktor, kotlinx). 14 is fixed; 00 and
  12's captured workload are not. Two more were in 00's Elide closures (parent
  POM dependencies not inherited; jars without a POM given the whole
  classpath, root included).
  Gradle-era lockfiles were not cold-reproducible.

### Negative or unmeasured

- **IntelliJ with shared indexes** (the JVM prior art): not run yet. Sam
  decided on 2026-11-17 to accept the JetBrains terms and add it as a
  baseline, with Kythe as a second comparison. Both now exist as unscored
  drafts in 15, with a first Kotlin baseline from IntelliJ; see
  [the comparison](15-time-to-ready/baselines/COMPARISON.md). JDT LS is still
  the only baseline in 15's report.
- **05 trust and freshness:** no candidate meets 0.99 freshness during log or
  witness outages. Offline and witness policy are undecided.
- **Rust and TS headline runs are stale:** 15 has not been rerun for them on
  the current binder or with the demand link step.
- **JVM gaps:** hibernate-core not run (140 s own-code javac per client run);
  13 not rebuilt on corpus revision 3; 12's JVM workload predates the closure
  fixes; 16's size ladder ran on Gradle-era data.
- **01–09 retain-baseline or narrow results:** 02 (declaration-range alignment
  does not earn its cost), 03 (lazy views, no normalizer), 04 (store too small
  to separate strategies), 06 (SIMD helps warm, large leaves only), 07
  (doc-text MRR 0.47 against 0.50), 08 (0 wrong answers, but no expansion has
  a named consumer), 09 (correct and cheap serving; coverage carries over
  from 00). 01 favours strict Bebop (0.94× size), measured across runtimes.
- **Not measured anywhere:** producer signing, publication and discovery;
  Kotlin compiler plugins; Rust proc-macro expansion; repeated timings.

### Proposed spec feedback for the next version

Spec 0.13 adopts items 1–13 as requirements and records items 14–21 as
proposed additions ("Proposed additions" in the spec). Specs 0.15 and 0.16
record the decisions below. Spec 0.14 adds the JVM
language profile (JVM-1 to JVM-15), written from the JVM runs of 00, 11 and
13–16, and corrects item 10: the false-complete answers came from edges stored
under another key, which a per-target count does not reveal. The IDs below are
0.12's.

IDs are from [spec/index.bs](../spec/index.bs). "New" means no requirement
covers it today. [PLAN-consumer-impact.md](PLAN-consumer-impact.md) §6 lists
the same changes by spec section.

**Strongly supported by evidence**

| # | Change | Evidence | Spec |
| ---: | --- | --- | --- |
| 1 | Split fact identity into an intrinsic identity and a binding context. Fact identity must not commit to exact dependency identities; the "sufficient projection" clause is too weak. Resolve the ActionKey issue by excluding the consumer context. | 00 (scored): 29% coverage. 00 Rust: exact key admits 751 of 4,873. 10: JVM 96.4% / 99.2% invariant. | FLOW-3, FLOW-4, issue `action-key-context`, REUSE-3 |
| 2 | Add a link step and an *unbound* result state to the query contract. A fact that cannot be proven to bind is reported unbound, never guessed. | 11: 0 bound-but-different in Rust, JVM and TS; JVM references 0.983 bound. | FLOW-6, SEL-11, MODEL-3; new |
| 3 | New data-model kinds: symbolic edge, condition predicate, witness, interface table, binding (pairwise) table, keyed on witnessed items, not whole interfaces. | 10: 237 Rust versions give 212 whole-interface digests. 11: pairwise tables lift Rust declaration units 0.599 → 0.693 and TS 0.67 → 0.83. | MODEL-1, FLOW-1; new |
| 4 | Store a conditional item once with its predicate (cfg, feature, target, resolution condition), not once per context profile. | 10: Rust items 24.5% → 93.2% invariant, TS 81.8% → 98.3%. 11: 1.1M Rust references in unproduced condition classes. | FLOW-1, PUB-4; new |
| 5 | Require a per-release, per-condition interface artifact that a stock compiler can read. For Kotlin it names both the Kotlin key and JVM binary names, has class-literal items and keeps `*.kotlin_builtins`. | 11/interface: 0 wrong, 0 files opened; stubs 0.51 MiB against 3.50; 1,437 Java→okhttp references had no item before `jvm_names`. | MODEL-1, publisher-shipped index data; new |
| 6 | A producer publishes a class and member table for every jar on the classpath it compiled against, produced release or not. | 11: Kotlin 0.770 → 0.946; declarations 915,413 → 931,108 of 931,108 (same run as the two closure fixes). | Public indexing pipeline; new |
| 7 | A declaration's condition records the classpath entries it depended on, checked per type at bind time. | 611, then 1,185 + 643 bound-but-different → 0; 00 JVM v2 7 → 0 failures. | FLOW-1, FLOW-3 |
| 8 | Linkage facts for code-free releases (KMP roots), followed by table lookup. | 3 Maven KMP roots were not JVM units; all 10 Kotlin configurations index with linkage-v1. | FLOW-4; new |
| 9 | Define the published release object as demand-addressed, independently verified pages keyed by class, member, name, site and target. Fold the directory into the closure manifest to cut round trips. | 12: 5–35× faster cold p95, 90–98% fewer bytes. 16: RSS 1.5–2.6 GiB → 60–120 MiB, 0 of 14.26M sites differ. | STORE-3, STORE-4, STORE-10, STORE-11, STORE-14, sparse-read verification, DEC-3 |
| 10 | Publish per-target edge counts per release, and forbid a "complete" answer when a contributing unit's facts were never produced or are unbound. | 15 first run: 1 false-complete answer in each of Rust and TS, from an occurrence stored under another key. 04, 09: empty "complete" answers in 00 and 06. | SEL-11; new |
| 11 | State cold latency as a number of sequential round trips plus a local budget, not a wall-clock figure. | 12: local p95 ≤ 7.3 ms. 13: 20.8–30.1 ms at 20 ms RTT. 15: Java 87–141 ms. | PERF-4, LAUNCH-2, freeze evidence; plan §4 gates |
| 12 | Lock-only context establishment with a closure manifest treated as an untrusted, verifiable derivation. | 13: ≤ 0.0043 of baseline CPU; 432 of 432 tamperings rejected. | FLOW-4, FLOW-5, trust model; new |
| 13 | Close the gaps found in 01–09: enforce dictionary rules (neither codec does); count-only cuts cannot keep leaves under 256 KiB (signatures reach 135 KiB); rehash strands sha256 links; "compatible variant" for which client; INTEROP-3 is cited but absent; discovery records force a re-issue per status renewal. | 01, 02, 05, 08. See [OPEN-QUESTIONS.md](OPEN-QUESTIONS.md), "Spec gaps and ambiguities". | ENC-11, range and size invariants, EVOLVE-6, FRESH-2, INTEROP, status records |

**Suggested, needs more evidence**

| # | Change | Evidence so far | Spec |
| ---: | --- | --- | --- |
| 14 | A producer record publishes how the release was compiled: compiler arguments, plugins, Kotlin source-set graph. | kotlinc reports errors in 126 of 180 producer variants; flags are reconstructed. | FLOW-3; new |
| 15 | Toolchain facts as their own target class (Kotlin built-ins depend on the compiler version, not kotlin-stdlib's). | Kotlin round of 00 and 11; no count. | MODEL-1; new |
| 16 | Per-file import sets in shards to narrow the Kotlin witness; finer taint than per file. | Name witness alone left 12% of Kotlin references unbound; file taint holds back 128,654 sites. | new |
| 17 | Rust: publish build-script outputs and generated-code facts, merged multi-profile extraction, macro provenance. | 13: 192 of 267 build-script units equal, 68 missing, 7 differ only in OUT_DIR. 11: 81k references lost to macro provenance. | Public indexing, backfill; new |
| 18 | TS: peer-slot profiles, exact ambient modules, a global merge table, and a rule for consumer-side augmentation. | 11: references 0.893 → 0.995. 14: 37.9k occurrences still missed to augmentation. | FLOW-1; new |
| 19 | Outbound usage-site shards with membership filters for closure-wide references. | 14: 0 filter false negatives, FP ≤ 0.75%; xor8 size budget missed (2.1–3.5 B/key). | Search projections, PERF-2; new |
| 20 | Revisit page size and dictionaries: the store-size budget fails, and demand objects are 8× 11's shards. | 12: 1.41–1.66× against 1.4 (1.25 until 2026-11-17); dictionary saves 6–7%. | STORE-8, compression |
| 21 | Rules for merging a complete layer with a partial one, withdrawal cascade to dependent units, and client state loss after withdrawal. | 03, 04, 05; no failing run, only undefined behaviour. | SEL-2, CHANGE-4, LIFE |

**Decisions (2026-11-17, spec 0.15)**

Decided, on the evidence or on priorities already set. Each can be reopened
until the contract or profile that depends on it is frozen.

1. **Linkage semantics (DEC-12):** a linkage fact changes the closure, and
   forwarded instances are marked, since the lock does not pin them. Linkage
   never forwards a consumer's own root.
2. **A jar that only a consumer closure contains:** it is a release like any
   other. Its table comes from an ordinary indexing request or campaign, or
   from the realm when it is private. Until then the witness is undecidable
   and the fact stays unbound.
3. **00's Kotlin-only scope fix:** do it, as the first step of the JVM freeze
   path (LINK-4 now requires the scope). Capture 12's workload from 00's
   published facts, so that rebuilding 12 → 13 → 15 no longer needs 00's whole
   v2 analysis.
4. **Freeze order:** JVM first, on corpus revision 3, once the seams of the
   JVM run are closed; Rust and TS after. The freeze itself and its thresholds
   stay with Sam.
5. **Hash, statement, dictionaries:** SHA-256 with 32-byte digests and both
   checks per compressed page (DEC-2); the in-toto statement layout (DEC-1);
   page-local dictionaries, with the page cap a measured constant (DEC-3).
6. **Pilot scope:** one schema revision and no compatibility variant (DEC-7);
   no search (DEC-11); no publisher path, no continuity-bound matching (DEC-8).
7. **Carried over from 01–09:**
   - 00 evaluation-v2 narrowing: superseded by 10–16.
   - 01: timings stay unscored until a same-runtime pair exists. That is
     needed at encoding freeze, not for the pilot.
   - 03: keep lazy views. 03's byte model predates demand-addressed pages;
     rerun it on a paged store before revisiting.
   - 04: keep unit-level invalidation. Build a larger store only when a finer
     strategy has a named consumer.
   - 06: fetching, hashing and decompressing every page a query reads count
     inside the cold boundary. Report hardware and software SHA-256.
   - 07: no embeddings; collapse hits across versions for display.
   - 08: no expansion has a named consumer, so none is adopted.
   - 09: declaration-tree objects get a Bebop schema before profile freeze.

Deferred until the trust path is built, since the pilot does not need them:
operator signing (DEC-4), witnesses (DEC-5), freshness and offline policy
(DEC-6, 05's four questions), on-demand disclosure (DEC-9), and 01's Cap'n
Proto validation method (at encoding freeze).

**Sam's decisions (2026-11-17, spec 0.16)**

1. **Registry-attested admission (DEC-8): adopted**, and the default policy
   accepts it. The operator signs admissions through Sigstore. A unit is a
   shadow artifact of its release, and its admission refers to the upstream's
   own attestations (in-toto) where they exist.
2. **Licence (DEC-13): decided.** Apache-2.0 or MIT for the repository, spec
   included, with a patent statement from Elide for conforming
   implementations. The statement needs counsel's review, and the licence
   files are not added yet. Public access to the evidence is still open.
3. **Redistribution policy (DEC-10): stays open**, pending legal review. It
   blocks only the first public deployment.
4. **Baselines: add IntelliJ IDEA with shared indexes and a comparison with
   Kythe** to [15](15-time-to-ready/README.md). The JetBrains terms are
   accepted for this. Both are implemented as unscored drafts
   ([comparison](15-time-to-ready/baselines/COMPARISON.md)).
5. **Draft gates:** time to ready at least 4× (was 5×; the Java median of 4.8×
   passes), and store size at most 1.4× (was 1.25×; the JVM's 1.66× still
   misses).
6. **Elide upstream asks: filed** as
   [elide#1902](https://github.com/elide-dev/elide/issues/1902) (ignore user
   caches) and [elide#1903](https://github.com/elide-dev/elide/issues/1903)
   (lockfile format or export).

## Run from the repository root

Use the repository's mise environment and pinned uv/Python tooling, plus GNU Make
(3.81 or newer). Experiment implementations may use any language. The dispatcher
uses `mise exec` inside each experiment, so root and experiment-local toolchain
configuration apply. Install and trust the intended configurations before running;
the runner does not select compiler versions for you.

```sh
mise run experiments-list       # list briefings and implementation status
mise run experiments-validate   # validate structure and test the shared runner
mise run experiments-build      # build implemented experiments
mise run experiments-check      # build, then correctness-check implementations
mise run experiments            # build, check, run each implementation in order

mise exec -- make -C experiments run ONLY=01-canonical-codecs
mise exec -- make -C experiments run ONLY="00-useful-coverage 09-end-to-end-pilot"
mise exec -- make -C experiments run REQUIRE_IMPLEMENTED=1
mise exec -- make -C experiments clean
```

`make -C experiments` also works directly when mise tools are already on PATH.
`ONLY` takes exact directory names. Unknown names and malformed directories fail.
The suite runs sequentially in numeric order and stops at the first failure;
`run` performs **build → check → run** for each implemented experiment. `check`
performs build → check. A failing build or check prevents that experiment's run
and all later experiments. Suite execution does not infer dependency graphs:
each experiment must check that its required inputs and prerequisite evidence exist.

A directory without a Makefile is reported as **SKIP: briefing only**. An entirely
unimplemented suite exits successfully for scaffolding use but explicitly states
that nothing ran; this is not evidence of conformance or performance.
`REQUIRE_IMPLEMENTED=1` rejects missing implementations in the selected set before
running any of it. CI validates briefings and tests the runner; it does not run
benchmarks or treat skipped experiments as measurements.

## Experiment index

| Directory | Question |
| --- | --- |
| [00-useful-coverage](00-useful-coverage/BRIEFING.md) | Does exact-context reuse avoid enough real work? |
| [01-canonical-codecs](01-canonical-codecs/BRIEFING.md) | Does strict Bebop earn its custom implementation cost against canonical Cap'n Proto? |
| [02-storage-layout](02-storage-layout/BRIEFING.md) | Which deterministic layout meets lookup and update budgets with the least machinery? |
| [03-selection-and-normalization](03-selection-and-normalization/BRIEFING.md) | When does materializing a normalized root repay its cost? |
| [04-incremental-invalidation](04-incremental-invalidation/BRIEFING.md) | Can updates and withdrawals converge with a clean rebuild? |
| [05-trust-and-freshness](05-trust-and-freshness/BRIEFING.md) | Can the acceptance and refresh control plane meet operational budgets? |
| [06-query-execution](06-query-execution/BRIEFING.md) | When do SIMD or aligned buffers improve complete queries? |
| [07-search-projections](07-search-projections/BRIEFING.md) | Which search modalities deliver useful results at acceptable maintenance cost? |
| [08-evolution-and-compatibility](08-evolution-and-compatibility/BRIEFING.md) | How small can the supported version/context/capability matrix remain? |
| [09-end-to-end-pilot](09-end-to-end-pilot/BRIEFING.md) | Does the complete bounded product earn a proceed decision? |
| [10-context-factoring](10-context-factoring/BRIEFING.md) | How much of each release's facts is invariant across contexts, and why does the rest vary? |
| [11-link-binding](11-link-binding/BRIEFING.md) | Can producer facts bind soundly to any consumer resolution, and can consumers index only their own code? |
| [12-shard-layout](12-shard-layout/BRIEFING.md) | Do item-addressed, independently verified pages fix the cold query path? |
| [13-closure-vector](13-closure-vector/BRIEFING.md) | Can a lockfile map to a mostly pre-assembled closure manifest with near-zero client setup? |
| [14-usage-sites](14-usage-sites/BRIEFING.md) | Can closure-wide usage sites be answered from producer shards alone? |
| [15-time-to-ready](15-time-to-ready/BRIEFING.md) | How much faster is a consumer ready than with rust-analyzer, JDT LS or tsserver? |
| [16-demand-scaling](16-demand-scaling/BRIEFING.md) | Does consumer cost scale with what it uses, not with dependency size? |
| [17-intellij-index](17-intellij-index/README.md) | Can IDEA use precomputed Rote identifier postings for unchanged Java files during ordinary indexing and Find Usages? |

Experiments 10–15 implement [PLAN-consumer-impact.md](PLAN-consumer-impact.md):
consumers index only their own code, and every dependency fact comes from
producer metadata. Experiment 16 extends it with demand-addressed
release objects.

## Contract for a future implementation

Keep the briefing and add a `Makefile` with these phony targets:

| Target | Contract |
| --- | --- |
| `build` | Reproducibly build the implementation and necessary local fixtures; fail on missing dependencies. |
| `check` | Run correctness checks against independent expected results or references; nonzero on disagreement. |
| `run` | Execute the explicitly configured workload and write raw results plus a report; fail on execution or integrity errors. |
| `clean` | Remove only regenerable outputs owned by this experiment. |

Invoke the language's normal build system from those targets. Pin additional
toolchains in root mise config when shared, or a local `mise.toml` and lockfile
when experiment-specific. Keep compiler/library versions and input manifests
reproducible. Do not add a stub Makefile that claims success without performing
the work. Implementation files without a Makefile fail scaffold validation.

Put generated files under the experiment's ignored `build/` and raw captures under
its ignored `results/`. Commit selected, reviewed evidence separately (for example
`evidence/<run-id>/`) when a decision is ready; never overwrite earlier evidence.
`clean` must preserve briefings, source, input manifests, and committed evidence.
No external publication, cloud writes, corpus upload, or live trust-infrastructure
mutation is implied by running the suite. Default fixtures and services should
be local; document any required network access and preexisting corpus downloads.

## Evidence shared by every experiment

Before a scored run, record the hypothesis, exact comparison, workload, budgets,
acceptance thresholds, and interpretation of a negative result. Use a versioned
configuration; revise it explicitly rather than changing criteria after results.
Each run must record:

- Source commit, toolchain and library versions, OS/hardware/runtime, enabled CPU
  features, profile/schema/recipe identities, input digests, seed, and commands.
- Exact operation semantics and coverage, workload sizes, repetitions, cache
  conditions, limits, timing boundaries, and concurrent/background work.
- Correctness verdicts and reference outputs independently of performance.
- Raw samples, distributions and tails, allocation/peak memory, storage and
  transfer bytes, initialization/conversion/validation costs, and failures where
  relevant. Report unimplemented comparisons as unmeasured.
- A concise decision: **proceed, retain baseline, narrow, redesign, or stop**, with
  limitations and the supported claim. No numerical result is implied today.

A valid measurement can reject a hypothesis; record that negative result without
calling it a broken benchmark. A scored pilot that misses its predeclared launch
criteria must not be labeled accepted. Synthetic fixtures exercise correctness
and extremes; useful ecosystem coverage requires real projects and actual build
contexts. Performance comparisons must preserve requested semantics and account
for missing coverage and fallback work.

## Specification

Read the [launch profile](https://elide-dev.github.io/rote/#bounded-launch-profile),
[experiment program](https://elide-dev.github.io/rote/#experiment-program), and
[local specification source](../spec/index.bs). The spec is normative; briefings
explain how to gather evidence and can propose changes without silently adopting
them. Existing public admission, authorization, and lifecycle rules still apply.
