# Experiment 00 — useful coverage report

**Scored run** against `evaluation-v1` (frozen).

- Commit `d0981b74e81f20046ba8ee2d41a0454a043c11ee`; config sha256 `cbdece6ffe311cc7`, corpus sha256 `2873d213e307af9a`
- Host: Apple M5 Max, 18 CPUs, macOS-26.6.2-arm64-arm-64bit-Mach-O; Python 3.14.6
- Toolchain: `nightly-2026-10-09` — rustc 1.101.0-nightly (a30aa9064 2026-10-08)
- Runs: 18 measured, 3 failed of 21 project configurations; leave-one-project-out store

## Verdict against the evaluation contract

| Check | Value | Threshold | Result |
| --- | --- | --- | --- |
| `min_unit_coverage` | 0.290 | >= 0.5 | **fail** |
| `min_query_coverage_declaration` | 0.141 | >= 0.5 | **fail** |
| `min_query_coverage_prefix` | 0.000 | >= 0.25 | **fail** |
| `min_query_coverage_references` | 0.013 | >= 0.25 | **fail** |
| `min_avoided_extraction_share` | 0.172 | >= 0.4 | **fail** |
| `max_context_establishment_share` | 0.481 | <= 0.5 | pass |
| `max_warm_query_p95_ms` | 0.913 | <= 5.0 | pass |
| `max_cold_query_p95_ms` | 77.854 | <= 250.0 | pass |
| `max_fetched_bytes_per_run_mib` | 1.396 | <= 64.0 | pass |
| `max_failed_run_share` | 0.143 | <= 0.25 | pass |
| `required_answer_mismatches` | 0 | <= 0 | pass |

## Correctness

- Equal-key fact conflicts across the corpus: **0**
- Reused-unit fact mismatches (store vs local extraction): **0**
- Query answer mismatches among fully reused answers: **0** of 14400 sampled queries
- Env vars read via `env!` but not keyed: **0**

## Coverage and avoided work per configuration

Unit coverage counts dependency documentation units whose exact key was produced by another project. Query coverage counts queries answered with no local fallback. Avoided work is CPU seconds against the local baseline after charging context establishment (build scripts and their build-dependencies).

| Run | Dep units | Covered | Decl q | Prefix q | Refs q | Avoided (decl) | Avoided (refs) | Context est. | Baseline CPU s | Fetched KiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| ripgrep-15.2.0/host | 33 | 30% | 6% | 0% | 0% | 7% | 11% | 52% | 20.7 | 235 |
| ripgrep-15.2.0/linux | 33 | 18% | 2% | 0% | 0% | 5% | 5% | 47% | 20.3 | 163 |
| ripgrep-15.2.0/host-pcre2 | 36 | 28% | 5% | 0% | 1% | 7% | 10% | 56% | 24.1 | 235 |
| fd-find-10.5.2/host | 55 | 60% | 76% | 0% | 1% | 26% | 33% | 37% | 33.5 | 1086 |
| fd-find-10.5.2/linux | failed (exit 101) | | | | | | | | | |
| fd-find-10.5.2/host-base | 54 | 61% | 77% | 0% | 0% | 28% | 36% | 28% | 29.3 | 1086 |
| bat-0.26.1/host | 145 | 14% | 18% | 0% | 2% | 14% | 14% | 54% | 114.6 | 471 |
| bat-0.26.1/linux | failed (exit 101) | | | | | | | | | |
| bat-0.26.1/host-minimal | 99 | 20% | 6% | 0% | 0% | 10% | 11% | 63% | 81.6 | 359 |
| hyperfine-2.0.0/host | 53 | 38% | 2% | 0% | 3% | 22% | 19% | 49% | 50.7 | 193 |
| hyperfine-2.0.0/linux | 56 | 38% | 21% | 0% | 0% | 19% | 18% | 45% | 53.6 | 445 |
| tokei-15.0.0/host | 83 | 18% | 4% | 0% | 0% | 14% | 13% | 57% | 75.6 | 203 |
| tokei-15.0.0/linux | 83 | 6% | 0% | 0% | 0% | 7% | 6% | 59% | 82.3 | 28 |
| tokei-15.0.0/host-all | 90 | 20% | 5% | 0% | 2% | 15% | 15% | 54% | 85.8 | 274 |
| just-1.59.0/host | 91 | 42% | 28% | 0% | 6% | 20% | 21% | 37% | 71.6 | 903 |
| just-1.59.0/linux | 90 | 41% | 32% | 0% | 7% | 20% | 20% | 29% | 67.2 | 1077 |
| eza-0.23.5/host | 90 | 20% | 14% | 0% | 2% | 15% | 15% | 40% | 73.4 | 279 |
| eza-0.23.5/linux | failed (exit 101) | | | | | | | | | |
| eza-0.23.5/host-nogit | 87 | 21% | 14% | 0% | 2% | 20% | 19% | 32% | 63.2 | 279 |
| du-dust-1.2.7/host | 65 | 63% | 69% | 0% | 9% | 25% | 31% | 48% | 62.2 | 1430 |
| du-dust-1.2.7/linux | 56 | 57% | 38% | 0% | 4% | 22% | 24% | 49% | 56.8 | 946 |

Medians: unit coverage 29%, mean prefix scope coverage 8%, mean references scope coverage 6%.

## Context fragmentation

- 433 dependency package/crate identities; 226 occur under more than one exact key (max 7).
- 745 exact keys produced 744 distinct fact sets; 1 keys produced facts byte-identical to another key of the same package (the context distinction did not change these facts).
- Redundant keys per fact part: declarations 190, exports 249, references 2, unresolved_exports 308. Note that references name exact dependency keys, so they split whenever any dependency's context differs.
- Key inputs that differed between keys of the same package (pair counts):
  - `externs,target`: 152
  - `target`: 88
  - `externs`: 67
  - `cfgs,externs,target`: 38
  - `cfgs,externs`: 28
  - `cfgs`: 20
  - `cfgs,target`: 15
  - `cfgs,env_deps`: 8
  - `cfgs,env_deps,target`: 8
  - `env_deps,externs,target`: 8
  - `cfgs,env_deps,externs`: 8
  - `cfgs,env_deps,externs,target`: 8

## Reference target exactness

Occurrences across all distinct units, by how precisely their target is named.

- exact local (src range): 836687 (35.7%)
- exact item: 813123 (34.7%)
- toolchain (exact for the pinned toolchain): 645959 (27.6%)
- html_root_url link (version, not context): 46625 (2.0%)

## Query latency (local fact store)

Warm: facts already decoded in memory. Cold: decompress and parse each needed unit's facts from disk per query. No network transfer is modeled.

| Operation | Warm p50 ms | Warm p95 ms | Cold p50 ms | Cold p95 ms | Cold max ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| declaration | 0.000 | 0.001 | 14.0 | 48.4 | 510.4 |
| prefix | 0.089 | 0.913 | 43.4 | 77.9 | 625.1 |
| references | 0.203 | 0.649 | 13.4 | 38.9 | 560.2 |

## Limitations

- Corpus is 8 published Rust CLI tools (corpus-v1) and their locked closures; it is not a sample of the ecosystem and contains no private or workspace-path dependencies.
- The store is simulated leave-one-project-out from the same corpus; public production cost, signing, transfer over a network and refresh are not measured here.
- Context keys are computed from invocations recorded during the baseline build. A real client must reproduce Cargo's invocation planning; that cost is approximated by charging build-script compilation and execution plus their build-dependencies.
- Build-script execution time comes from Cargo's timing report (wall seconds) and is added to CPU totals.
- The references baseline is rustdoc --generate-link-to-definition: compiler-resolved but incomplete (e.g. some method calls and items reached only through re-exports of transitive crates are not linked). Its cost includes HTML rendering.
- rust-analyzer SCIP was evaluated as a references baseline and rejected: it indexes workspace members only, never dependency source.
- Query sets are sampled from the evaluated run's own facts with a fixed seed; prefix queries are scoped to direct dependencies, references to units whose dependency closure contains the target's defining unit.
