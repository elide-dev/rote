# 15 — Headline run: time to ready

Implements [BRIEFING.md](BRIEFING.md), experiment 15 of
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md) (sections 4 and 5;
risks 0 and 6). The contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml)
is a **draft**, so every report says **UNSCORED**.

The [Graal IDE navigation plan](GRAAL-IDE-PLAN.md) extends this benchmark to
Go to Definition and Find Usages across projects in an edited workspace.

```sh
(cd experiments/15-time-to-ready && mise trust && mise install)   # once
mise exec -- make -C experiments run ONLY=15-time-to-ready      # build, check, run
make build   # snapshots, query set + truth, kits, baseline inventories, JDT LS, NetBeans (network: see below)
make check   # unit tests + data checks + audit self-test
make run     # offline: Rote client and baselines per configuration; results/<utc>-<commit>/
make run ONLY=ts CONFIGS=checkout/repo   # one configuration
make run ONLY=jvm SKIP=extras             # JVM without the NetBeans baseline
```

Requirements:
- `mise.toml` pins Corretto 25.0.4.8.1, Node 24.22.1 and uv; Python 3.14,
  stdlib only (`uv.lock`).
- Rust: the rustup toolchain `nightly-2026-10-09` (00's pin) with `rust-src`
  and `rust-analyzer`; `check` verifies the rust-analyzer commit.
- TypeScript 5.9.3 / 6.0.3 from 00's `ts/tools` (npm-installed by 00).
- Eclipse JDT LS 1.63.0-202610191322, downloaded by `build` from
  `download.eclipse.org` and verified against the sha256 in the config.
- Apache NetBeans 32 (build `32-fc5046fd…`): a local install (`[tools]
  netbeans_home`, or `ROTE15_NETBEANS_HOME`), else downloaded by `build` from
  `downloads.apache.org` (sha512 in the config); `check` verifies the build id
  of its Java LSP module.
- macOS `sandbox-exec`, `/usr/bin/cc` (11/interface's open logger).
- Upstream builds: 00's harness of each ecosystem (`build` and `run`), 12, 13
  and 14 (`make build ONLY=<eco>`), and for the JVM also 16's demand store
  (`make -C experiments/16-demand-scaling build`), since 14's `[client]
  jvm_link = "demand"` links dependencies through it: without it every
  dependency unit is "release not produced" and Rote answers own queries
  only. `build` refuses to start without them.

Network, in `build` only: `download.eclipse.org` (JDT LS),
`downloads.apache.org` (NetBeans, only without a local install) and
`codeload.github.com` (11/interface's TypeScript consumer sources, pinned
sha256, fetched by its own build). `run` is offline. Every tool runs with an
allowlisted environment (`PATH`, `USER`, `LOGNAME`, `SHELL`, `TMPDIR`, `TERM`,
`LANG`, `LC_*`, `RUSTUP_HOME`; `HOME` under `build/`); no credentials are
read or recorded. Everything is niced (10) and sequential.

## Inputs (read-only)

- **00**: corpora, consumer local facts (ground truth), Cargo registry and
  index caches, Maven and Elide repositories and resolutions, installed `node_modules`, run
  records (`../00-useful-coverage/{build,jvm/build,ts/build}`).
- **11's binder** at `7be9959667e5`, the pin 14 built its usage shards from:
  `../14-usage-sites/build/l11` (code and producer outputs). `build` refuses
  any other pin. 11's own tree is not read: another worker is extending it.
  So 11's round-2 producer coverage gains (committed in `296d580`) are **not**
  in this run.
- **11/interface** at HEAD `b65a8604cf14` (its tree is unchanged since
  `cd0d1e1`): extracted with `git archive` into `build/l11i`, one path
  constant patched, its producer side (stub jars, declaration bundles, stub
  crates) re-run there.
- **12**: paged store and captured workload; **13**: tables, client files,
  closure manifests, release manifests; **14**: outbound store and
  closure-wide references truth.

## Configurations and query set

One configuration per project, the project's default one (a representative
subset of 00's 18 / 24 / 30): Rust `host` of the 8 CLI tools; JVM
`elide-jvm21` of the 9 Java projects of 00's corpus v3 (the first run: `gradle-jvm21` of 4; Gradle was removed by decision on 2026-11-16) (Kotlin consumers
are unmeasured there); TypeScript `repo` of the 8 TypeScript projects.

Per configuration ([`select.py`](rote15/select.py), [`kits.py`](rote15/kits.py)),
00's sampled queries in 12's captured order (seed 20261113):

| Kind | Count | Ground truth |
| --- | ---: | --- |
| declaration (+ docs) | 10 | the item in the consumer's local facts, in 11's comparison form |
| exported-name prefix | 5 | names under the prefix in the direct dependencies' local exports; queries whose local answer is empty are skipped |
| closure-wide references | 5 | 14's truth (local facts, 00's scope rule); empty truths skipped |
| own-code references | 5 | the dependency targets the consumer's own code uses most, every own position naming them (11/interface's ground-truth side over the real dependencies) |

Rust `bat` and `tokei` have no prefix query (12 excluded them: a scope unit
has no producer facts).

## The Rote client ([`client.py`](rote15/client.py), [`rote.py`](rote15/rote.py))

One process per configuration and tier, started from a fresh copy of the
consumer's own tree (the "clone") with its lockfile:

| Stage | From | Work | Charged bytes, round trips |
| --- | --- | --- | --- |
| establish | 13 | lock-only context: lockfile + own manifests + published tables; no planner runs | the published tables (whole, an upper bound), 1 |
| manifest | 13 | tier 1: closure manifest by lock key, every embedded release manifest verified against its root; tier 3: every instance's release manifest in one batch, verified and joined on the client | manifest or batch, 1 |
| link | 11 + 14 | 11's binder over the client inputs and interface tables (declarations and exports bound, references deferred), then every closure release's outbound manifest and filter (14) | 11's shard without its fact parts (zstd 19), outbound manifests, filters, TS merge table, 1 |
| own | 11/interface | own code indexed against interface artifacts only: javac over ABI stub jars, the compiler over declaration bundles, `rust-analyzer scip` over stub crates; each artifact sha256-verified | artifacts, 1 |
| queries | 12, 13, 14 | declaration/prefix from the binder's bound facts; references through 14's filters, pages and per-edge binding; own references from the own index | pages + proofs; 1 (+1 for a route witness or pairwise table) |

- **Answers.** A declaration is answered when the binder binds that item. A
  prefix query is answered when every scope unit's exports are complete under
  the prefix. That means 11's binder lists no unbound export under the prefix,
  and the unit is not in Rust sandwich mode. A references query is answered
  when no candidate edge is left unbound. Unanswered queries count as not
  ready, with the binder's cause. Each answered query is compared with ground
  truth: `equal` or `wrong`.
- **Transfer of declaration/prefix answers.** These are charged as 12's pages
  through the 13 manifest for the same captured query. 11's facts are not
  re-cut into 12's pages; 13 lists that as unmeasured.
- **Client inputs.** The binder is fed 11's client inputs (planner-derived).
  13's lock-only establishment is computed and timed, but its output is not
  wired into the binder (other format). 13 measured the two to agree in
  15/18, 22/24 and 19/30 configurations.
- **Rust own-code kit.** It carries the producer's published profile choice
  per release (looked up at build, because it sits in 00's producer tree) and
  the consumer's own `OUT_DIR` contents, re-rooted. 15 runs no consumer build
  script, and that cost is not charged.
- **Audit (enforced and counted).** The whole client process runs under
  `sandbox-exec` with `file-read*` denied on every dependency location: 00's
  three build trees, 11's and 11/interface's build trees, every ground-truth
  file of 13, 14 and 15, and 11/interface's truth and producer work trees.
  11/interface's DYLD open logger records every open and stat of the client
  and of the own-code tool it launches. Any path under a dependency root
  fails the gate. A log without the shim's line is refused. `make check`
  proves both halves: a sandboxed client that reads a Cargo.lock under 00's
  build tree is refused (EPERM) and counted.

**Time to ready (Rote)** = the client process's measured wall time (median of
2 repetitions), plus, cold, every stage's round trips × RTT + bytes /
bandwidth. Warm = no network; the local work is re-measured, not reduced.
Every query is answered in one pass at the end, so this TTR bounds the TTR of
any subset.

## Baselines ([`baselines.py`](rote15/baselines.py), [`sessions.py`](rote15/sessions.py))

| Ecosystem | Analyzer (pinned) | Session |
| --- | --- | --- |
| Rust | rust-analyzer 1.101.0-nightly (a30aa9064), 00's toolchain, over LSP | fresh copy of the crate; `CARGO_HOME` with 00's index and `.crate` cache (copy-on-write clones) and an empty `registry/src` (cold: `cargo metadata` unpacks every crate) or the cold session's (warm); fresh target dir; build scripts and proc macros through rust-analyzer's own `cargo check`; dependency symbols searched (`workspace.symbol.search.scope = workspace_and_dependencies`, `all_symbols`); cache priming and check-on-save off; `cargo.sysrootQueryMetadata = none` (std's own dependencies are not in the offline registry) |
| JVM | Eclipse JDT LS 1.63.0 over LSP | an Eclipse project (`.project`/`.classpath`) whose classpath is 00's resolved closure, each jar with its sources jar attached; JDT LS's Gradle and Maven import off; fresh workspace each session. The resolution is 00's recorded cost for the configuration (wall in TTR, CPU in CPU): Elide's for the `elide-jvm21` configurations (the first run: Gradle's) |
| JVM, further | Apache NetBeans 32's Java LSP server (`--start-java-language-server`, headless, features-on-demand off) over LSP on a loopback socket | a Maven project whose `pom.xml` lists every component of 00's resolved closure as a direct dependency at its exact version, own sources under `src/main/java`, offline `settings.xml` pointing at the Maven-layout repository that holds the closure (00's Elide repository); fresh `userdir`/`cachedir` each session; NetBeans resolves the project with its embedded Maven in-session, so no resolution cost is charged from 00. Reported beside JDT LS (not a gate figure); [baselines/NETBEANS.md](baselines/NETBEANS.md) |
| TS | tsserver 5.9.3 / 6.0.3 (00's) | a `tsconfig.json` with the configuration's compiler options over the own files, 00's installed `node_modules`; ATA off |

**IntelliJ IDEA headless is unmeasured.** It has no headless query interface
for this set without writing a plugin. It is also a ~1 GiB download per
version, under IDE license terms that would need accepting. JDT LS stands in.
See "IntelliJ IDEA with shared indexes" below for the 2026-11-16 assessment.
00's local class-file + javac costs and Rust's rustdoc full extraction are
reported for reference (`reference_00` in `summary.json`).

**Cold** adds the modeled downloads to the session:
- Rust: the lock's `.crate` files plus Cargo's cached index entries, a proxy
  for sparse-index responses that overstates them (uncompressed). One round
  trip per Cargo.lock dependency depth, plus 1 for the downloads.
- JVM: jars, sources jars and POMs (first run: plus Gradle module files). One round trip per
  resolved-graph depth, plus 1.
- TS: the lockfile's tarballs, 1 round trip.

Plus the local work the download implies: Rust unpacking inside the session;
00's npm unpack CPU for TypeScript, charged cold and warm.

**Warm**: caches populated, no network.

**Answer checks are lenient to the baselines.** The tool's answer must
contain the ground truth; extra results are allowed; positions are compared
by file and line, not column.
- **declaration**: a symbol of that name at the declaration's file and line,
  plus a non-empty hover or quickinfo (doc lookup; docs text not compared).
- **prefix**: every expected name among the symbol-search results.
- **references**: go to definition at the first ground-truth site, then find
  references there. Every truth site must be in the result.
- **own**: the same, anchored at the consumer's own use.

**Time to ready (baseline), fair to lazy indexers (plan risk 6).**
- Queries are attempted from process start. Unanswered ones are re-attempted
  every 0.5 s.
- A query is credited at the time of its first correct answer, at most one
  poll late.
- The session ends when all are answered, or when a pass made while the
  server was idle (no progress, no server-initiated message for 3 s;
  `window/logMessage` excluded) answers nothing new.
- TTR(set) = time to the last answer in the set.
- CPU is the server's and its children's (`RUSAGE_CHILDREN`), read at exit
  right after the last pass.

**Headline comparison on Q_both**, the queries both sides answer correctly.
Queries only one side answers are counted separately; the Rote TTR is its
whole pipeline.

## Correctness (`make check`)

- **Unit tests** ([`tests/test_units.py`](tests/test_units.py)), hand-computed:
  - the network model;
  - percentiles;
  - anchor columns (0- and 1-based ground-truth columns);
  - `jdt://` URI parsing;
  - Cargo.lock depth with a cycle;
  - prefix hits;
  - every verdict of the comparison, including a TypeScript redirected
    duplicate install;
  - the sandbox profile;
  - the Rote and baseline TTR arithmetic;
  - the polling driver's termination.
- **Data checks.**
  - Every query carries ground truth.
  - Every reference truth names a unit the baselines can place on disk.
  - No kit names a dependency location. Building this check found a Rust
    kit carrying 00's registry `src_path`s and `CARGO_HOME`/`OUT_DIR`
    values; these were removed or re-rooted.
- **Audit self-test.** A sandboxed client that opens a Cargo.lock under 00's
  build tree is refused (`PermissionError`) and counted (1 dependency open).
- **Pins.** The rust-analyzer commit, the TypeScript versions, the JDT LS
  sha256 and the NetBeans build id are checked.

## First run (2026-11-16, UNSCORED, dirty tree on `b65a8604`; `results/20261116T062349Z-b65a8604`)

The run took 713 s for 20 configurations × (Rote tiers 1 and 3 + baseline
cold and warm) × 2 repetitions, on an 18-core M5 Max. The machine was
shared: load average 10.6 at the start and 4.9 at the end, and another worker
was running `cargo doc` for experiment 11 throughout. Timings are single
measurements per repetition; the two repetitions agree on every Rote verdict.

**Time to ready.** Medians over configurations; TTR in seconds. Rote = tier 1;
tier 3 is within 0.07 s of it everywhere. The baseline is measured on Q_both.

| | Rote answered (decl / prefix / refs / own) | Rote TTR cold bb / far, warm | Rote CPU (dependency + own) | Rote MiB | Baseline answered (decl / prefix / refs / own) | Baseline TTR cold bb / far, warm | Baseline CPU | Baseline MiB |
| --- | --- | --- | --- | ---: | --- | --- | ---: | ---: |
| Rust (8, rust-analyzer) | 0.47 (0.39 / 0.00 / 0.53 / 0.95) | 2.87 / 3.32, 2.62 | 4.2 (0.5 + 3.8) | 1.31 | 0.89 (0.90 / 1.00 / 0.78 / 0.93) | 7.22 / 9.57, 4.48 | 24.4 | 15.3 |
| JVM (4, JDT LS) | 1.00 (1.00 / 1.00 / 1.00 / 1.00) | 2.21 / 2.70, 1.92 | 2.3 (0.5 + 1.9) | 2.27 | 0.56 (0.65 / 0.30 / 0.25 / 0.95) | 10.80 / 11.99, 9.43 | 41.1 | 7.6 |
| TS (8, tsserver) | 0.80 (0.81 / 0.45 / 0.90 / 1.00) | 1.37 / 1.82, 1.13 | 1.7 (0.4 + 1.3) | 1.45 | 0.92 (1.00 / 1.00 / 0.88 / 0.70) | 1.89 / 2.23, 1.58 | 2.4 | 3.2 |

bb = broadband (20 ms, 100 Mbit/s); far = 80 ms, 50 Mbit/s.

Baseline CPU, per ecosystem:
- JVM: includes 00's Gradle resolution, 8–9 CPU-s, and its 2.7–3.9 s wall.
- TypeScript: includes 00's npm unpack.
- Rust: the bytes are the crates rust-analyzer's Cargo actually unpacked
  (38–192 per configuration), plus their cached index entries.

**Ratios** (baseline / Rote, per configuration, median with range):

| | Q_both / Rote-only / baseline-only / neither | TTR cold bb | TTR cold far | TTR warm | Dependency CPU | Rote bytes / baseline bytes | First dependency answer |
| --- | --- | --- | --- | ---: | --- | --- | --- |
| Rust | 83 / 7 / 87 / 13 of 190 | 2.0× (1.6–5.7) | 2.4× | 1.5× | 37× (min 6.5) | 0.08 (max 0.14) | 9.7× |
| JVM | 56 / 44 / 0 / 0 of 100 | 5.0× (4.0–8.7) | 4.4× | 5.3× | 91× (min 47) | 0.31 (max 0.40) | 17× |
| TS | 143 / 16 / 40 / 1 of 200 | 1.2× (0.4–2.8) | 1.1× | 1.2× | 2.4× (min 0.0) | 0.51 (max 1.58) | 3.0× |

How the dependency CPU ratio is computed:
- Baseline dependency CPU is estimated as its total CPU minus the Rote
  client's own-code CPU. That subtraction is generous to the baseline.
- Rote dependency CPU is the whole client CPU outside own-code indexing:
  Python startup, establishment, manifest, binder, outbound manifests and
  queries.

00's full local extraction of the same closures, for reference (median
dependency CPU): Rust rustdoc 48.7 s, JVM ClassFacts + doclet + references
36.8 s, TS compiler API 1.3 s.

**Gates** (plan, written before the first run):

| Gate | Rust | JVM | TS |
| --- | --- | --- | --- |
| dependency files opened or probed by the client (0) | **0** pass | **0** pass | **0** pass |
| wrong answers (0) | **2** fail (see below) | **0** pass | **2** fail (see below) |
| declaration + prefix answered (≥ 0.99) | 0.28 fail | **1.00** pass | 0.69 fail |
| references answered (≥ 0.90 Rust, ≥ 0.95) | 0.53 fail | **1.00** pass | 0.90 fail |
| dependency CPU ≥ 10× lower | **37×** pass | **91×** pass | (not gated) |
| TTR wall ≥ 5× lower, broadband | 2.0× fail | **5.0×** pass (min 4.0) | (not gated) |
| TS: first dependency answer ≥ 3× | | | 2.98× fail |
| TS: bytes below `node_modules` type inputs | | | **0.33** pass |
| cold p95 ≤ 20 ms, cached manifest, broadband | 25 ms fail | 40 ms fail | 26 ms fail |
| cold p95 ≤ 50 ms, tier 3, broadband | 73 ms fail | 80 ms fail | 62 ms fail |
| bytes ≤ 25% of the baseline's download | **0.14** pass | 0.40 fail | 1.58 fail |

The wrong-answer gate counts every answer the client claims complete that
differs from ground truth:
- **Rust:** 2 = 1 configuration × 2 repetitions (`just`, a `rustix` source
  target).
- **TS:** 2 = 1 configuration × 2 repetitions (`cache`, `@types/node`
  `"fs/promises".copyFile`).

**Rote dependency-file audit:**
- Rust: 0 dependency files opened or probed across 64 runs, with 179k opens
  logged.
- JVM: 0 across 16 runs, 8.1k opens.
- TS: 0 across 32 runs, 16k opens.

**Findings.**

1. **The hard gate holds end to end.**
   - Every Rote run completed with the dependency sources unreadable, and
     opened or probed none of them. That includes lock-only establishment,
     manifests, binder, usage shards, and javac / tsc / rust-analyzer over
     interface artifacts.
   - It is a modified client configuration over stock tools (risk 0): stub
     jars on javac's classpath, declaration bundles behind a CompilerHost,
     a `rust-project.json` over stub crates.
2. **JVM is where the plan's claim holds.**
   - Every query is answered correctly, in about 2.2 s cold.
   - JDT LS needs 9–12 s and 41 CPU-s (Gradle resolution plus jar indexing)
     to answer the 56% it can.
   - Ratios: TTR 5.0× (passes at the median, min 4.0×), dependency CPU 91×.
   - Bytes are 0.31 of the download, because stub jars are 1.8 MiB of the
     2.3 MiB. They miss the 25% gate.
3. **Rust is fast but not ready.**
   - The Rote pipeline costs 2.0–4.6 s and fetches 8% of what Cargo
     downloads, with 37× less dependency CPU.
   - But it answers only 47% of the set: 0 of 30 prefix queries and 53% of
     the references. The causes are 11's condition-class limits:
     - no `default`/`all` pair for the target;
     - non-monotone features;
     - other inputs differ;
     - changed dependency interfaces.

     11's round-2 producer gains are not in this pin.
   - rust-analyzer is lazy and fast on these closures: 3.5–15 s cold
     including `cargo metadata`, build scripts and proc macros, 2–12 s warm.
     It answers 89%.
   - So the TTR ratio on Q_both is 2.0×, against the plan's 5×. The plan's
     premise of 47 CPU-s of dependency work is rustdoc's and rustc's, not
     rust-analyzer's.
4. **TypeScript is a wash, as the plan predicted.**
   - tsserver loads these programs in 1–3 s; TTR is 1.2×, and the Rote
     client is slower on 2 of 8 (checkout, ioredis) and level on octokit.
   - The gain is in what is read: 0.33 of the `node_modules` type inputs,
     and no registry file. ioredis's tarballs (0.5 MiB) are smaller than
     Rote's link inputs plus bundles.
   - Rote answers fewer queries:
     - prefix 0.45, because of `@types/node` ambient exports of globals;
     - imports the producer left unresolved (peer dependencies).
5. **Latency is round trips, again.**
   - Every stage is one round trip; local work is about 1–4.5 s.
   - Own-code indexing dominates it: Rust rust-analyzer scip over stubs and
     std, about 2 s; javac about 1.3 s.
   - Per-query cold p95 is RTT plus a few ms, so the 20 / 50 ms gates fail at
     20 ms RTT for the reason 13 gave.
6. **Completeness claims for references need a per-site signal.**
   - Both wrong answers are references queries the client claimed complete
     (no unbound candidate edge) while ground truth has one more occurrence.
     The producer stored that occurrence under another key (14's "edge
     stored under another key" class), so the client never saw a candidate
     to call unbound.
   - The answered occurrences were all correct. Claiming completeness is
     not.
   - A manifest-level count of edges per (release, target slot), or 11's
     binder marking key-ambiguous sites, would close it.

**Fairness caveats (plan risk 6).**
- **Baseline checks are lenient.** File and line only; supersets accepted;
  docs text not compared.
- **Single anchor for references.** Baseline references start from one
  anchor, the first truth site. Targets that group several symbols are not
  one find-references for an IDE:
  - TS merged interface + var declarations, and namespace-import module
    targets;
  - JVM local variables inside class files.

  Most baseline reference misses are this.
- **Kotlin-level declarations.** JDT LS cannot answer them (retrofit's 10
  declarations are Kotlin metadata). Member-name prefixes are not
  answerable either: `workspace/symbol` returns types for binaries.
- **Lazy indexers win on time.** rust-analyzer and tsserver answer before
  indexing finishes, credited at most one 0.5 s poll late. The JVM baseline
  is charged Gradle resolution from 00's record; JDT LS itself ran on a
  pre-built Eclipse classpath.
- **Baselines answer what Rote cannot.** They answer 87 (Rust) and 40 (TS)
  queries Rote cannot. Rote answers 44 (JVM), 16 (TS) and 7 (Rust) that the
  baseline cannot.
- **Modified client.** The Rote side is stock tools over stub artifacts plus
  experiment code. CPU includes the Python harness (startup about 0.06 s).

**Unmeasured.**
- IntelliJ IDEA headless, with or without shared indexes: no headless query
  interface without a plugin, a ~1 GiB download and license terms.
- Real network transfer: modeled only. Sparse-index bytes are a proxy
  (Cargo's uncompressed cache entries).
- Manifest tier 2: bounded by tiers 1 and 3, which differ by under 0.1 s.
- 11's facts re-cut into 12's pages: declaration and prefix bytes are 12's
  pages for the same item.
- 13's lock-only output fed to the binder: the binder uses 11's client
  inputs.
- The plan's enlarged TS set (monorepos) and Kotlin consumers.
- Consumer build scripts: 00's `OUT_DIR` contents are reused, not run.
- npm extraction for the baseline: charged as 00's recorded unpack CPU, not
  re-measured.
- More than 2 repetitions, and an idle machine.
- The language servers' "morning launch" (cold OS cache) and the start after
  a dependency bump; their restart over kept state is measured since
  2026-12-04 ([baselines/NETBEANS.md](baselines/NETBEANS.md), "Which startup
  is measured").

## NetBeans baseline run (2026-12-04, UNSCORED; `results/20261204T012042Z-ed5373f0`)

JVM only (`make run ONLY=jvm`), the first run with Apache NetBeans 32's Java
LSP server as a further baseline beside JDT LS, on 00's corpus v3 (9 Java
configurations measured for both language servers; the 4 Kotlin consumers are
unmeasured for both). Medians over configurations; "on Q_both" = over the
queries both sides answer.

| Side | Answered (all / decl / prefix / refs / own) | TTR cold broadband / far / lan | TTR warm | CPU s | TTR cold vs Rote tier 1 |
| --- | --- | --- | ---: | ---: | --- |
| Rote tier 1 | 1.00 / 1.00 / 1.00 / 1.00 / 1.00 | 2.33 / 2.68 / 2.19 | 2.18 | 2.13 | – |
| JDT LS (on Q_both) | 0.60 / 0.77 / 0.33 / 0.38 / 0.78 | 10.20 / 11.90 / 8.48 | 8.25 | 34.28 | 4.0× (0.2–6.9) |
| NetBeans LSP (on Q_both) | 0.63 / 0.76 / 0.33 / 0.64 / 0.67 | 19.39 / 21.49 / 17.76 | 18.01 | 69.18 | 7.7× (0.4–13.6) |

NetBeans answers slightly more queries than JDT LS (more dependency
references, fewer own references: retrofit's own references come back
empty) at about twice JDT LS's time to ready and CPU. Per configuration,
the unanswered queries and the conditions: [baselines/NETBEANS.md](baselines/NETBEANS.md).

### Restart sessions (2026-12-04, UNSCORED; `results/20261204T065639Z-f1d2d38b`)

The cold and warm sessions above are what the [Startup](https://wiki.apidesign.org/wiki/Startup)
essay calls the post-install initial launch: the server rebuilds its caches
and scans every dependency jar each time. Rote's premise (the dependency
indexes are precomputed) corresponds to the essay's *restart*, so the run was
repeated with a third session per configuration for JDT LS and NetBeans: the
warm session's project and server state (`userdir`, `cachedir`, JDT LS's
workspace data) kept, the server started again. Medians over the same 9
configurations; cold and warm reproduced the first run within 0.5 s.

| Side | TTR warm | TTR restart | CPU cold / restart | restart vs Rote warm tier (min–max) |
| --- | ---: | ---: | --- | --- |
| Rote tier 1 | 2.14 | (warm tier) | 2.08 | – |
| JDT LS (on Q_both) | 8.19 | 5.42 | 34.23 / 24.28 | 2.4× (0.1–3.5) |
| NetBeans LSP (on Q_both) | 17.60 | 9.35 | 67.53 / 46.30 | 4.2× (0.2–9.6) |

Restart halves NetBeans's time to ready and CPU and takes a third off JDT
LS's; the ranking does not change. What each server does with its kept state,
per configuration: [baselines/NETBEANS.md](baselines/NETBEANS.md), "Restart run".

## Kotlin consumers (code added 2026-11-16; not yet run)

The JVM corpus now includes the four Kotlin consumers' default configurations
(config `[corpus] jvm`). Their kits carry the own Kotlin and Java files, and the
own-code ground truth is 11/interface's kotlinc truth
([`kits.py`](rote15/kits.py) `jvm_kotlin_kit`). The Rote client indexes own code
with the pinned kotlinc and 00's `RoteKotlinIndex` over the verified stub jars,
sandboxed and audited like javac ([`client.py`](rote15/client.py)
`own_jvm_kotlin`); 11/interface's Kotlin fixture tree is an additional denied
root. Reports aggregate them as `jvm-kotlin`, apart from the Java consumers.
**Baseline: unmeasured** — JDT LS has no Kotlin front end and cannot open `.kt`
files; a Kotlin language server (JetBrains `kotlin-lsp`, fwcd's
kotlin-language-server) is not pinned. Both 11 pins now point at the merge of the Kotlin work with the Maven/Elide
migration; the Kotlin consumers run on their `elide-jvm21` configurations.

**Not run (superseded: see "JVM run with the demand link step").** A rebuild of 12, 13 and 14 against the rerun 00 store was
interrupted by a machine reboot, and the corpus is moving from Gradle to
Maven/Elide resolution (no new Gradle runs), so 15's JVM run (Java and Kotlin)
is pending that migration. 11/interface's own measurement of the same Kotlin
own-code route (9 configurations): 11,489 of 11,491 dependency references
bound, 0 wrong, 0 dependency files opened; client CPU median 3.45 s
(okhttp 11.2 s, a 164-file KMP module) against 6.37 s for kotlinc on the real
jars plus the jar-indexing proxy.

## JVM run with the demand link step, Java and Kotlin (2026-11-17, UNSCORED)

`results/20261117T022210Z-9dd1884f` (demand link, JVM only). Dirty tree on `9dd1884`
(this change); 11 pin `9dd1884`, 11/interface pin `14f0b8a` (its code is unchanged
since). Shared machine: 00/jvm's `analyze` ran throughout (load average 3.7–6.9).

**What ran.** The full JVM run was stopped at hibernate-core: its own-code javac
took 140 s per client run, and with JDT LS that configuration did not fit the time
box. The directory holds 12 of the 13 configured consumers, from three runs of the same code.
Four Java configurations come from that run (google-java-format, jib-core,
retrofit, swagger-parser). The four Kotlin consumers come from
`results/20261117T023118Z-9dd1884f` and four more Java configurations
(s3-transfer-manager, spring-boot, springdoc, grpc-netty) from
`results/20261117T023506Z-68c11812`, the commit that recorded this run. Their raw
records were copied in and the report re-rendered with `rote15 report`.
**Not run:** hibernate-core.

**Inputs not rebuilt:** 12's JVM workload and store are from 16:53/17:00 (the clean
00 rebuild, before 00's Elide closure fixes). Rebuilding them runs 00's v2 analysis
inside 12's capture (well over 10 min, 25 GiB) and was stopped. 13's JVM tables and
manifests were rebuilt on them. For the 10 Elide configurations whose closures changed,
some declaration/prefix queries have no transfer charge ("scope object not in this
manifest"). Answers do not depend on 12 or 13.

| Group (configs) | Side | Answered all / decl / prefix / refs / own | Wrong | TTR cold broadband / far | TTR warm | dependency CPU s | bytes MiB | peak RSS MiB (median) | dependency files opened |
| --- | --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Java (8) | Rote tier 1 | 1.00 / 1.00 / 1.00 / 1.00 / 1.00 | 0 | 1.65 / 2.02 | 1.48 | 0.18 | 0.97 | 140 (max 225) | 0 |
| Java (8) | Rote tier 3 | 1.00 / 1.00 / 1.00 / 1.00 / 1.00 | 0 | 1.58 / 1.95 | 1.41 | 0.18 | 0.95 | – | 0 |
| Java (8) | JDT LS (TTR on Q_both) | 0.62 / 0.80 / 0.33 / 0.35 / 0.85 | – | 8.44 / 9.74 | 7.00 | – (34.6 total) | 12.87 | – | – |
| Kotlin (4) | Rote tier 1 | 1.00 / 1.00 / 1.00 / 1.00 / 1.00 | 0 | 2.38 / 2.98 | 1.99 | 0.16 | 2.67 | 93 (max 110) | 0 |
| Kotlin (4) | Rote tier 3 | 1.00 / 1.00 / 1.00 / 1.00 / 1.00 | 0 | 2.35 / 2.97 | 1.96 | 0.16 | 2.65 | – | 0 |
| Kotlin (4) | baseline | unmeasured (no Kotlin language server pinned) | | | | | | | |

Java ratios, JDT LS / Rote tier 1, per configuration: TTR cold broadband 4.8×
(1.9–8.1; the 5× gate fails at the median), far 4.7×, warm 4.5×; dependency CPU
182× (min 86); bytes 0.07 of JDT LS's (max 0.14). Q_both is 125 of 200 queries.
Rote also answers the other 75, and JDT LS answers none that Rote misses. Cold p95 per
query (broadband) fails its budgets in both groups (Java 141 ms tier 3 / 87 ms
cached manifest; Kotlin 59 / 32). Peak RSS
is the client process (Python), not the own-code compiler.

**Whole shard vs demand link (client, tier 1, median of 4 runs; whole =
`ROTE_JVM_LINK=whole`, `results/20261117T023214Z-9dd1884f`, baselines skipped).**
Answers were identical (25/25, 0 wrong, in each configuration both ways).

| Configuration | peak RSS MiB | link stage s | link bytes KiB | query bytes KiB | client CPU s | TTR cold broadband s |
| --- | --- | --- | --- | --- | --- | --- |
| jib-core (Java) | 1,022 → 161 | 1.715 → 0.007 | 625 → 68 | 218 → 414 | 2.24 → 0.43 | 3.63 → 2.05 |
| retrofit (Java) | 380 → 90 | 0.368 → 0.006 | 255 → 12 | 149 → 233 | 0.61 → 0.22 | 1.20 → 0.99 |
| ktor-client-okhttp (Kotlin) | 737 → 100 | 1.126 → 0.006 | 550 → 33 | 80 → 328 | 1.37 → 0.21 | 3.63 → 2.52 |
| okhttp (Kotlin) | 312 → 110 | 0.164 → 0.006 | 184 → 8 | 141 → 127 | 0.61 → 0.44 | 5.90 → 5.89 |

Whole charges the link inputs (11's shard without facts) up front. Demand fetches
nothing at link time (manifests only, at first use) and charges each query the verified
pages it reads, including pairwise tables (re-read per blamed site; see 14). Total
bytes drop by 39–58%. okhttp's TTR is its own-code kotlinc (164-file KMP module).

**Code changes in this run.** The JVM declaration/prefix path takes 11's
`doc_check` (f06551e) in both modes. In demand mode it uses 16's `part_value` and
`exports_under`, with 12's page transfer kept as `w12_bytes`. The client process no
longer nests `sandbox-exec`: 11/interface's compiler sandbox, which denies the
account's `~/.m2` and `~/.elide`, failed inside 15's sandbox, so 15's deny list now
holds those two directories and the inner sandbox is off. The JVM link switch is
passed through to the client (`ROTE_JVM_LINK`).

## IntelliJ IDEA with shared indexes (assessment, 2026-11-16): stopped at terms

The plan names IntelliJ IDEA with JetBrains shared indexes as the JVM prior art
(producer-published indexes). The assessment read public pages and the
`intellij-community` sources only. It downloaded no IDE, accepted nothing and
created no account. Verdict: **not implemented, because every route to shared
indexes requires accepting JetBrains terms.** What a run would require:

1. **An IDE build with the shared-index downloader.**
   - The downloader (`intellij.indexing.shared.core`) is referenced but not
     present in the open-source repository.
   - Builds that contain it are JetBrains-distributed. Since 2025.3 that is the
     unified IntelliJ IDEA, under the JetBrains User Agreement, accepted in a
     first-run dialog or asserted when headless.
   - Source: [single distribution](https://www.jetbrains.com/help/idea/intellij-idea-single-distribution.html).
2. **Consent to download the indexes.**
   - JDK and Maven indexes come from JetBrains' index CDN after consent: the UI
     prompt, or `-Dshared.indexes.download.auto.consent=true` as JetBrains' own
     test starter sets it
     ([IDETestContext.kt](https://github.com/JetBrains/intellij-community/blob/master/tools/intellij.tools.ide.starter/src/com/intellij/ide/starter/ide/IDETestContext.kt)).
   - Asserting that consent is accepting it.
3. **Possibly a license.** Project and Maven shared indexes ("Shared Project
   Indexes", plugin 14437) are a paid add-on after a trial.
4. **The open-source build is not term-free either.** Builds from GitHub
   Releases (`idea/2026.2.5`) carry the "JetBrains Open-Source Build Terms v1.3"
   ([euaCommunity.html](https://github.com/JetBrains/intellij-community/blob/master/platform/platform-resources/src/euaCommunity.html)).
   - The terms add data-processing terms to Apache 2.0.
   - Headless mode never shows the dialog, but the terms state they govern use.
   - Building from source avoids the binary distribution's terms. It takes a
     multi-GB Bazel build that downloads the JetBrains Runtime from
     `cache-redirector.jetbrains.com`.
   - It still needs a custom `ApplicationStarter` plugin to answer the query
     set, and it would run **without** shared indexes, so it would not be the
     prior art the plan asks for.

What Sam can decide:
- (a) Accept the JetBrains User Agreement and the shared-index consent for a
  benchmark machine, then build a headless starter plugin (declaration,
  class-name prefix, `ReferencesSearch`).
- (b) Build `intellij-community` from source and measure IntelliJ's own jar
  indexing without shared indexes, a stronger baseline than JDT LS but not the
  prior art.
- (c) Keep JDT LS and report IntelliJ as unmeasured.

This run takes (c).

## Layout

```
config/evaluation-v1.toml   draft contract: corpus subset, query counts, network model, gates, budgets, tool pins
rote15/snap.py              11/interface snapshot (git archive at HEAD) and 14's 11 snapshot check
rote15/select.py            query set + ground truth (00's local facts in 11's comparison form, 14's truth)
rote15/kits.py              client kits (fresh clones, lockfile inputs) and own-code ground truth
rote15/build.py             `make build`; link-input bytes per release
rote15/client.py            the Rote client (one sandboxed, audited process per run)
rote15/rote.py              launches it under sandbox-exec + open logger, audits, compares with truth
rote15/lsp.py sessions.py   LSP / tsserver clients and the time-to-ready driver
rote15/baselines.py         rust-analyzer, JDT LS, tsserver sessions; download inventories; 00 references
rote15/netbeans.py          NetBeans Java LSP server session (further JVM baseline): launch, Maven project, queries
rote15/run.py report.py     `make run`; aggregation, TTR model, gates, report.md
rote15/check.py             `make check` data checks and the audit self-test
tests/                      unit tests with hand-computed expectations
build/                      ignored: l11i snapshot, query sets, kits, truth, inventories, tools, work
results/<utc>-<commit>/     ignored: environment.json, summary.json, report.md, raw/<eco>/<config>.json.zst
```
