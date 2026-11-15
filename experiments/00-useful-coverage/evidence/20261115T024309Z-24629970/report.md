# Experiment 00 — useful coverage report

**Scored run** against `evaluation-v1` (frozen).

- Commit `24629970742abedf92481b0b4ffd792063d22b99`; config sha256 `cbdece6ffe311cc7`, corpus sha256 `2873d213e307af9a`
- Host: Apple M5 Max, 18 CPUs, macOS-26.6.2-arm64-arm-64bit-Mach-O; Python 3.14.6
- Toolchain: `nightly-2026-10-09` — rustc 1.101.0-nightly (a30aa9064 2026-10-08)
- Runs: 18 measured, 3 failed of 21 project configurations; leave-one-project-out store

## Verdict against the evaluation contract

| Check | Value | Threshold | Result |
| --- | --- | --- | --- |
| `min_unit_coverage` | 0.290 | >= 0.5 | **fail** |
| `min_query_coverage_declaration` | 0.150 | >= 0.5 | **fail** |
| `min_query_coverage_prefix` | 0.000 | >= 0.25 | **fail** |
| `min_query_coverage_references` | 0.013 | >= 0.25 | **fail** |
| `min_avoided_extraction_share` | 0.160 | >= 0.4 | **fail** |
| `max_context_establishment_share` | 0.512 | <= 0.5 | **fail** |
| `max_warm_query_p95_ms` | 0.888 | <= 5.0 | pass |
| `max_cold_query_p95_ms` | 71.502 | <= 250.0 | pass |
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
| ripgrep-15.2.0/host | 33 | 30% | 8% | 0% | 0% | 8% | 11% | 54% | 22.2 | 235 |
| ripgrep-15.2.0/linux | 33 | 18% | 2% | 0% | 0% | 5% | 5% | 49% | 21.2 | 163 |
| ripgrep-15.2.0/host-pcre2 | 36 | 28% | 6% | 0% | 1% | 7% | 10% | 57% | 23.5 | 235 |
| fd-find-10.5.2/host | 55 | 60% | 74% | 0% | 0% | 24% | 31% | 38% | 32.2 | 1086 |
| fd-find-10.5.2/linux | failed (exit 101) | | | | | | | | | |
| fd-find-10.5.2/host-base | 54 | 61% | 78% | 0% | 1% | 31% | 37% | 26% | 27.6 | 1086 |
| bat-0.26.1/host | 145 | 14% | 17% | 0% | 2% | 11% | 11% | 57% | 109.4 | 471 |
| bat-0.26.1/linux | failed (exit 101) | | | | | | | | | |
| bat-0.26.1/host-minimal | 99 | 20% | 8% | 0% | 0% | 13% | 14% | 60% | 80.4 | 359 |
| hyperfine-2.0.0/host | 53 | 38% | 4% | 0% | 3% | 20% | 18% | 48% | 50.9 | 193 |
| hyperfine-2.0.0/linux | 56 | 38% | 25% | 0% | 0% | 15% | 16% | 51% | 55.5 | 445 |
| tokei-15.0.0/host | 83 | 18% | 4% | 0% | 0% | 16% | 14% | 57% | 70.0 | 203 |
| tokei-15.0.0/linux | 83 | 6% | 0% | 0% | 0% | 6% | 6% | 61% | 68.9 | 28 |
| tokei-15.0.0/host-all | 90 | 20% | 7% | 0% | 2% | 16% | 15% | 55% | 73.2 | 274 |
| just-1.59.0/host | 91 | 42% | 22% | 0% | 10% | 20% | 21% | 38% | 60.6 | 903 |
| just-1.59.0/linux | 90 | 41% | 31% | 0% | 4% | 21% | 21% | 30% | 57.6 | 1077 |
| eza-0.23.5/host | 90 | 20% | 14% | 0% | 2% | 19% | 17% | 40% | 64.2 | 279 |
| eza-0.23.5/linux | failed (exit 101) | | | | | | | | | |
| eza-0.23.5/host-nogit | 87 | 21% | 16% | 0% | 2% | 16% | 15% | 32% | 53.0 | 279 |
| du-dust-1.2.7/host | 65 | 63% | 67% | 0% | 12% | 22% | 27% | 52% | 54.9 | 1430 |
| du-dust-1.2.7/linux | 56 | 57% | 36% | 0% | 6% | 18% | 20% | 54% | 52.1 | 946 |

Medians: unit coverage 29%, mean prefix scope coverage 8%, mean references scope coverage 5%.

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
  - `env_deps,externs,target`: 8
  - `cfgs,env_deps,externs`: 8
  - `cfgs,env_deps,externs,target`: 8
  - `cfgs,env_deps`: 8
  - `cfgs,env_deps,target`: 8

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
| declaration | 0.000 | 0.000 | 13.4 | 46.9 | 483.9 |
| prefix | 0.087 | 0.888 | 41.9 | 71.5 | 576.5 |
| references | 0.179 | 0.594 | 11.0 | 36.9 | 459.0 |

## Limitations

- Corpus is 8 published Rust CLI tools (corpus-v1) and their locked closures; it is not a sample of the ecosystem and contains no private or workspace-path dependencies.
- The store is simulated leave-one-project-out from the same corpus; public production cost, signing, transfer over a network and refresh are not measured here.
- Context keys are computed from invocations recorded during the baseline build. A real client must reproduce Cargo's invocation planning; that cost is approximated by charging build-script compilation and execution plus their build-dependencies.
- Build-script execution time comes from Cargo's timing report (wall seconds) and is added to CPU totals.
- The references baseline is rustdoc --generate-link-to-definition: compiler-resolved but incomplete (e.g. some method calls and items reached only through re-exports of transitive crates are not linked). Its cost includes HTML rendering.
- rust-analyzer SCIP was evaluated as a references baseline and rejected: it indexes workspace members only, never dependency source.
- Query sets are sampled from the evaluated run's own facts with a fixed seed; prefix queries are scoped to direct dependencies, references to units whose dependency closure contains the target's defining unit.
