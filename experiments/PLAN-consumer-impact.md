# Plan: demonstrating consumer impact with zero dependency re-indexing

Status: proposal, 2026-11-15. Nothing here is implemented. Numbers cited as
"measured" come from experiment 00's producer-backfill runs; every threshold
is a proposal to be frozen before scoring.

## 1. The constraint and why 00 misses it

**Hard gate:** a consumer indexes only its own code. If any dependency unit is
parsed, compiled or extracted on the client, the run fails, however fast it is.

00 showed producer facts are correct (0 applicable-but-different in all three
ecosystems) but rarely applicable:

| Ecosystem | Unit coverage | Avoided work | Dominant cause |
| --- | --- | --- | --- |
| JVM | 1.00 | 0.44 | cold resolution 6-9 CPU s; whole-release decompression (p95 376 ms); references differ in 21/28 classpath-mismatched pairs |
| Rust | 0.41 | 0.395 | dependency versions (2,416 of 2,880), feature unification (1,929), target (694) |
| npm | 0.20 | 0.015 | `@types/node`/globals (477 units), dependency versions (233), `lib` (170) |

The shared cause is structural. A fact is keyed on a **whole resolved context**
and stored as a **per-unit monolith**, so one differing transitive version
discards an entire unit although almost none of its facts depend on that
version. The fix is to stop hashing the context into the fact's identity and
instead record, per fact, the small part of the context it actually observed.

## 2. Core idea: compile/link separation for facts

Producers emit the equivalent of **object files**: facts with *symbolic*
edges ("relocations") into dependency interfaces. Binding those edges against
a consumer's resolution is a **link step**: table lookups, no language
analysis. A consumer's lockfile maps to a **closure vector**, a mostly
pre-assembled manifest naming the shards and bindings for that resolution.

### 2.1 Fact shards (part 1)

A release's facts split into three layers with different keys:

1. **Intrinsic shards**, keyed by release content only (name, version,
   artifact digest, extractor recipe). Declarations, docs, source ranges,
   exported names, and reference *sites* with unresolved targets. Granularity
   is the module/file/class, cut by bytes (02's result), with a per-release
   directory mapping item key to page. No dependency version, feature set or
   global environment appears in the key.
2. **Conditions.** An item or edge that exists only under some configuration
   carries a predicate over a profile-defined vocabulary, not a separate copy
   per context:
   - Rust: `cfg` predicates over features, target and `cfg` flags.
   - JVM: multi-release `META-INF/versions/N` selection; a classifier picks
     a jar, which is already a distinct artifact. (Gradle variant selection
     is out of scope: Gradle was removed from the experiments by decision on
     2026-11-16; consumers resolve with Maven or Elide.)
   - TS: `typesVersions`/`exports` conditions selecting a `.d.ts` entry.
   The consumer evaluates predicates against its resolved configuration.
3. **Symbolic edges with witnesses.** A reference records its *import slot*
   (which dependency name it goes through), the symbolic target (path,
   or owner/name/descriptor), and a **witness**: the digests of the interface
   items the producer's analysis consulted to resolve it. The edge binds
   exactly in any consumer whose bound release exposes items with the same
   digests. Witness equality replaces whole-context key equality.

Each release also publishes an **interface table**: per exported item, a
digest of its signature-level content. This is what witnesses compare against.

When a witness does not match (the consumer locked a dependency version whose
interface item differs), the edge is not recomputed on the client. Instead:

- **Pairwise binding tables.** The registry computes, per (release R,
  dependency D interface class), only the edges of R whose witnesses touch
  items that differ. This is consumer-independent: it depends on R and one
  version range of D, both known to the registry. Versions of D with equal
  digests for the witnessed items collapse to one class, which should make the
  table count far smaller than the version count.
- **Explicit unbound edges.** Anything still unmatched is reported as unbound
  and counted against coverage. It is never silently guessed.

### 2.2 Per-ecosystem shape

**JVM.** Bytecode references are already symbolic (owner, name, descriptor)
and the JVM specifies their resolution against a classpath. Producer facts
store those, plus source positions from the sources jar attributed once. The
link step is a class-to-jar table for the closure in classpath order plus
supertype walks over interface tables. This directly addresses the 21/28
reference mismatches, which arose from embedding defining-jar keys at produce
time. Kotlin needs metadata-level names (inline functions, extension
receivers) in the interface table.

**Rust.** The hardest case. Three sub-problems:
- *Features/targets:* extract over the 4 existing profiles but merge to
  condition-annotated items; an item identical across profiles is stored once.
- *Dependency versions:* path and type-name references bind by path lookup.
  Type-dependent references (method calls, trait resolution, inference) carry
  wider witnesses: the trait, impl and type items consulted.
- *Build scripts and proc macros:* generated items are intrinsic facts keyed
  by the `build-script-run-v1` key; proc-macro expansions add the macro
  crate's release to the witness. Non-reproducible `OUT_DIR` outputs
  (onig_sys, lock_api) are marked non-portable and count as unbound, never
  shared. Publishing extracted facts for generated code removes the client's
  need to fetch build-script outputs. Fetching them is what brought 00's
  context establishment down from 0.50 to 0.22. The remaining 0.22 is mostly
  Cargo planning and key computation, which lock-only establishment (section 3)
  targets.

**npm/TS.** `.d.ts` facts are per-file and syntactic. References to globals
become symbolic edges into an **ambient slot** (`Buffer`, `Promise`).
`@types/node` and each TypeScript `lib.*.d.ts` are ordinary releases with
their own shards. What varies per consumer is a **global merge table**:
the result of declaration merging over (TS version, `lib` set, ambient
packages). That table is small, keyed on a handful of inputs shared by very
many consumers, and published or cached, so no consumer parses `@types/node`
or `lib`. Module augmentation is recorded as an edge from the augmenting
release and applied at link time.

### 2.3 Usage sites across libraries

Each release publishes **outbound reference shards** partitioned by target
(dependency name, then hash prefix of the symbolic target), plus a compact
filter of target hashes in its manifest. "References to `D::f` in my closure"
becomes: take the releases that reach D in the lock graph, skip those whose
filter excludes `f`, fetch one page from each remainder, keep bound edges.
Cost scales with releases that actually use the symbol, not closure size.
Registries may additionally publish inbound postings per release of D
(ecosystem-wide users); that is an optional derived index, not required for
closure queries. Cross-registry composition works because edges name slots
and symbolic targets, never a registry-specific identity.

## 3. The pre-assembled consumer vector (part 2)

**Closure manifest.** For one resolution: the instance table (release, shard
root, condition assignment), slot bindings, references to the binding tables
used, the per-closure link tables (JVM class-to-jar, TS global merge, Rust
resolved features), and a merged exported-name prefix index. It is a pure
function of public shards plus the lock, so any party can build it and any
client can verify it against signed shard roots; a manifest cache needs no
additional trust.

**Keying and reuse.** Manifests form a Merkle DAG of **subtree nodes** keyed
by (release, bound dependency subtrees, conditions). Two consumers with
different locks share every subtree that resolves identically, so a cache
serves most of a never-seen lock. Three assembly tiers:

1. Exact hit on the lock digest (CI, teammates, popular templates).
2. Subtree hits plus a small number of new nodes (a lock bump).
3. Client assembly from per-release manifests: batched small fetches and
   table joins, O(releases). Still no dependency source is read.

**What the client computes.** (a) Its configuration from the *lockfile and
manifest files only*: `Cargo.lock` + `Cargo.toml` features, `package-lock.json`
+ `tsconfig`, an Elide lockfile or a resolved Maven POM graph.
Where no lock exists (plain Maven builds) resolution runs once and is cached
by build-file digest; this is reported separately because baselines pay it
too. (b) Witness checks for edges not covered by a cached subtree. (c) Facts
for its own code, with edges bound through the same interface tables.

**Cold queries.** Pages are independently compressed (shared per-ecosystem
dictionary), at most ~64 KiB, each verified against a Merkle path rather than
a whole-release digest. A declaration lookup touches the manifest, one
directory page and one leaf. This removes the 6.5 MiB Guava decompression and
targets 06's finding that cold cost is decompression (45%) plus SHA-256 (40%):
both now scale with the page, not the release.

## 4. Headline metrics

**Time to ready (TTR):** from a fresh clone with a lockfile and an empty
local cache to the point where a fixed closure-wide query set (declaration/doc
lookup, exported-name prefix, references, drawn from 00's query sets) is
answered completely and correctly. Reported as wall time, CPU seconds and
bytes fetched, split into consumer-own-code and dependency portions.

Baselines, same machine, same projects:

| Ecosystem | Baseline | Measured as |
| --- | --- | --- |
| Rust | rust-analyzer | `cargo metadata` + build scripts/proc macros + cache priming to the same query set |
| JVM | IntelliJ IDEA headless indexing, with and without JetBrains shared indexes (not run: needs JetBrains terms accepted; 15's README); Eclipse JDT LS as an open second | import + index to first complete answers |
| TS | tsserver | project load to `navto`/references/quickinfo over dependencies |

Supporting metrics: dependency units analysed on client (**must be 0**);
bound-edge fraction; answer equality against 00's local ground truth; cold
query p95; manifest tier hit rates.

Proposed thresholds:

- Dependency units re-indexed: 0. Wrong answers: 0.
- Declaration/export coverage >= 0.99 of closure units; bound reference edges
  >= 0.95 (Rust >= 0.90 initially), remainder reported as unbound.
- Dependency-portion CPU: >= 10x lower than baseline for Rust and JVM.
- TTR wall: >= 4x lower for Rust and JVM on a typical broadband link (revised
  from 5x on 2026-11-17).
- TS: baseline is only ~1.5 CPU s per config, so CPU ratio is a weak claim.
  Gate on >= 3x lower time to first answered dependency query and on bytes
  fetched below the size of `node_modules` type inputs read by tsserver, and
  add larger closures (monorepos) to the corpus before claiming more.
- Cold query p95 <= 50 ms at tier 3, <= 20 ms with a cached manifest.
- Bytes fetched <= 25% of the dependency artifacts a baseline downloads.

## 5. Experiments, in order

Each reuses 00's corpora, harnesses and soundness comparison. The first is
analysis over data already on disk.

**10 - context factoring (no new extraction).** Decompose 00's stored
per-unit facts into items and edges. For each release seen under several
contexts, measure the fraction of items and edges byte-identical across all of
them, and attribute each varying one to a cause (cfg, dependency version,
global, target, other). *Gate:* >= 90% of items context-invariant and >= 95%
of the rest explained by a condition or a witness over a bounded item set. If
this fails for Rust references, the Rust reference claim narrows before any
build work. This also sizes witnesses and pairwise tables.

**11 - link binding.** Implement symbolic edges, interface tables, witnesses
and the binder per ecosystem. Replay 00's full producer-versus-consumer
comparison under the new applicability rule. *Gate:* 0 bound-but-different;
coverage thresholds of section 4; JVM reference pairs go from 21/28 differing
to 0 differing after binding. Measure how many (R, D-class) pairwise tables
exist per release, which bounds added registry cost over the measured
baselines (6.7 CPU s per Rust release; 2.5-3.3 CPU-years for Central).

**12 - shard layout and cold path.** Re-cut 11's facts into item-addressed
pages with per-page verification; rerun 06's cold query set. *Gate:* cold p95
thresholds; bytes per query; hardware and software SHA both reported.

**13 - closure vector.** Build subtree-keyed manifests. Lock-only context
establishment for all three ecosystems. Measure tier hit rates on a sample of
real public lockfiles (subtree sharing across unrelated projects) and tier-3
assembly cost. *Gate:* client context establishment <= 0.1 of baseline CPU
with a lockfile; tier-3 assembly <= 1 CPU s per 500 releases.

**14 - cross-library usage sites.** Outbound reference shards and filters;
closure-wide references for symbols of widely used releases (serde, Guava,
`@types/node`). *Gate:* answer equality with local ground truth; pages fetched
proportional to using releases.

**15 - headline run.** TTR against the baselines over 00's projects plus the
enlarged TS set, cold and warm cache, at two network profiles. 09's pilot
serves the store. This is the result that goes in the spec's evidence section.

## 6. Spec changes needed

- **FLOW-3 / FLOW-4** (context and instance identity): fact identity must not
  commit to exact dependency identities. Split into an intrinsic identity and
  a binding context; the "profile-defined sufficient projection" clause is the
  hook but is too weak as written.
- **Data model:** new kinds for symbolic edge, condition predicate, witness,
  interface table, binding table, closure manifest and subtree node.
- **Partitioning / compression / sparse-read verification:** item-addressed
  pages, shared dictionaries, per-page proofs.
- **Public indexing pipeline and backfill:** pairwise binding jobs and merged
  multi-profile extraction; published generated-code facts for Rust.
- **Client composition and query contract:** the link step, the unbound
  result state, lock-only context establishment.
- **Action keys:** resolves the open ActionKey/InputContextId issue in favour
  of excluding the consumer context.
- **Trust:** manifests as untrusted, verifiable derivations.

## 7. Risks and soundness questions

0. **Indexing the consumer's own code needs dependency interfaces.** This is
   the precondition for the whole gate, so it has to be settled first.
   Resolving names, methods and types in the consumer's code requires its
   dependencies' interfaces:
   - **Rust:** rustc needs dependency `rmeta` (so the dependencies are
     compiled), and rust-analyzer parses dependency sources. Both are
     dependency re-indexing.
   - **TS:** tsserver parses dependency `.d.ts` files and `@types/node`.
   - **JVM:** tools read class files, which are already interfaces, but
     IntelliJ still indexes jars.

   Producers must therefore also publish an **analyzer-consumable interface
   artifact** per release and condition class: for example a serialized
   `rmeta`-equivalent or rust-analyzer `ItemTree`/def-map data, pre-merged
   `.d.ts` symbol tables, or class-file stubs plus Kotlin metadata. The
   consumer's own-code indexer must load it instead of re-deriving it.
   Without this, "consumer indexes only its own code" is not achievable with
   stock tools. The headline run then measures a modified analyzer, which must
   be stated. Experiment 11 should include a minimal proof per ecosystem: the
   consumer's own references and declarations bound through published
   interface data, with zero dependency parsing, checked against ground truth.

1. **Rust type-dependent references.** Method and trait resolution can
   depend on impls anywhere in the dependency graph; a sound witness may be
   so wide that it rarely matches, or incomplete in a way that is hard to
   detect (a *new* impl or glob-imported name in the consumer's version
   changes resolution without changing any witnessed item). Witnesses need
   negative entries ("no item named X in scope S"). Experiment 10 sizes this;
   the fallback is exact declarations/exports/path references with
   type-dependent edges explicitly unbound.
2. **Condition explosion.** `cfg`-dependent macro expansion may not factor
   into per-item predicates; four profiles may under-sample real feature sets.
3. **TS declaration merging and augmentation.** Global merge tables assume a
   small key space; arbitrary ambient packages may break that.
4. **Pairwise table volume.** If interface classes do not collapse versions,
   registry cost multiplies.
5. **Lock diversity.** Low subtree sharing pushes everyone to tier 3; the
   plan must still pass thresholds there.
6. **Baseline fairness.** rust-analyzer and tsserver index lazily, and
   IntelliJ already has shared indexes; TTR must be defined on the same
   answered query set, and a modest TS result should be reported as such.
7. **Non-reproducible generated code** remains a correctness risk; it is
   excluded and counted, not papered over.
8. **Availability** (05): a client with no reachable store has no local
   fallback under the hard gate. Offline behaviour needs a stated policy.
