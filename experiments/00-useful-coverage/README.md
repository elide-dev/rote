# 00 — Useful coverage: implementation

Implements [BRIEFING.md](BRIEFING.md) for three ecosystems. This README covers
**Rust/Cargo** on crates.io, the original one (v1 frozen and scored, v2 draft).
**Java/Kotlin** on Maven Central is in [`jvm/`](jvm/README.md), and
**TypeScript/JavaScript** on npm is in [`ts/`](ts/README.md). Both have draft
contracts that start from the Rust v1 thresholds. `make` targets here run all
three. Set `ECOSYSTEMS=` to run Rust alone. Everything this experiment reads or writes stays in this directory.
That includes Cargo's own state: `CARGO_HOME` is `build/cargo-home`.

```sh
mise exec -- make -C experiments run ONLY=00-useful-coverage   # build, check, run
make build    # verify pinned toolchain, fetch + verify corpus, prefetch closures
make check    # unit tests against hand-computed expectations
make run      # cold extraction of every configuration, facts, analysis
```

Requirements: the pinned toolchain `nightly-2026-10-09` with the `rust-analyzer`
component (`rustup toolchain install nightly-2026-10-09 --component
rust-analyzer`), uv, Python 3.14. `build` needs network access to
`index.crates.io` and `static.crates.io` only. `run` is offline (`--offline`).
A full run takes about 5 minutes of extraction, 5 minutes of fact derivation
(projected facts included) and 2.5 minutes of analysis (v1 and v2) on an 18-core
M5 Max. It needs about 2 GB in `build/`.

## What is compared

| | Local baseline (per project configuration) | Exact-context reuse |
| --- | --- | --- |
| Declaration + docs | rustdoc JSON of every dependency crate | facts for the same unit key, produced by another project |
| Exported-name prefix | the same rustdoc JSON, names reachable from crate roots | same |
| References | the same rustdoc invocation replayed with `--generate-link-to-definition` | same |

The **store** is simulated as leave-one-project-out. A project's queries can
reuse only facts that *other* projects in the corpus produced. All of a project's
own configurations are excluded.

## Exact context (`invocation-closure-v1`)

`build` and `run` route every `rustc`/`rustdoc` call through
[`rote00/wrapper.py`](rote00/wrapper.py). The wrapper records its arguments,
environment, a path-normalized digest of generated `OUT_DIR` content, and its
resource usage. A unit's key ([`rote00/keys.py`](rote00/keys.py)) is the digest of
the following, with machine paths replaced by placeholders:

- registry package identity (name, version, `Cargo.lock` checksum);
- crate name, crate types and edition;
- target triple;
- every `--cfg`;
- semantic `-C`/`-Z` flags;
- Cargo-set environment;
- env vars the compiler recorded as read via `env!`/`option_env!` (dep-info `# env-dep:`);
- generated-code digest;
- toolchain;
- the keys of every `--extern` artifact, recursively.

Unknown arguments are kept, so they can only split contexts, never merge them.
Arguments are dropped only when they control diagnostics, output placement or
encoding (`-Z embed-metadata`), lint levels, or Cargo's own hashes.

**Admission:** a registry package whose `Cargo.lock` checksum matches the
downloaded crate (Cargo enforces this under `--locked`). Consumer crates are
private. They are never looked up and are excluded from both sides of the cost
accounting.

## Facts and correctness

[`rote00/facts.py`](rote00/facts.py) turns each unit's outputs into canonical
facts with no machine paths, rustdoc ids or Cargo hashes:
- public declarations with docs, spans, and canonical signatures;
- exported names reachable from the crate root, including re-exports and globs;
- source-link occurrences with typed targets.

The analysis checks three things:
1. **Key soundness:** every pair of units with equal keys, across all projects,
   must produce byte-identical facts.
2. **Reuse correctness:** every reused unit's facts must equal the evaluated
   project's own extraction.
3. **Answer correctness:** every sampled query that reuse answers fully must
   match the local answer.

Any mismatch fails `required_answer_mismatches`. A mismatch is reported as a
measurement result, not as a harness error.

## Accounting

CPU seconds, from per-invocation `rusage`. Build-script execution comes from
Cargo's `--timings` report, in wall seconds.

- **Baseline:** every non-private `rustc` unit, plus build-script execution,
  plus each dependency's rustdoc work (JSON for declarations and prefix,
  link-to-definition HTML for references).
- **With reuse:**
  - *Context establishment:* compiling and running every build script, plus the
    build-dependencies they need. Their outputs are key inputs, so the client
    must reproduce them.
  - *Fallback:* rustdoc for each uncovered unit, plus the `rustc` metadata
    builds in its extern closure.

## Unscored development runs

Four unscored runs on 2026-11-13, while the contract was still a draft, gave the
same coverage numbers. Correctness held: no conflicts between equal keys, no
mismatches between reused and local facts, and no answer mismatches among 14,400
sampled queries. Coverage and avoided work would have failed:

- median unit coverage 29% (threshold 50%);
- query coverage 14.5% for declarations, 0% for prefixes, 1.3% for references;
- avoided extraction 16.8% (threshold 40%).

Most splits between keys of the same package come from the target triple and
from transitive `--extern` keys. 433 crate identities produced 745 exact keys.
The 0% prefix coverage comes from how coverage is counted. A prefix query's scope
is every direct dependency, and the query counts as covered only when all of them
are reused. No run reaches that, even though on average about 8% of each scope is
covered. Exact-context reuse with no partial answers turns any missing direct
dependency into a full local fallback.

`evaluation-v1` was frozen afterwards with its thresholds unchanged. A narrowed
profile (for example host-target keys only, or partial prefix answers merged with
local fallback) belongs in a separate `evaluation-v2`.

## evaluation-v2 (draft, unscored)

[`config/evaluation-v2.toml`](config/evaluation-v2.toml) tests three narrowings
from v1's decision, separately and combined, on the same corpus, store and
queries. It copies every v1 threshold verbatim. `make run` writes the v1 scored
report as before, plus `v2-report.md` and `v2-summary.json` next to it. Each
row is a combination of three switches:

| Candidate | Partial answers | Interface projection | Published build-script outputs |
| --- | :---: | :---: | :---: |
| `exact` (v1 method, v2 accounting) | | | |
| `partial` | ✓ | | |
| `projection` | | ✓ | |
| `build-scripts` | | | ✓ |
| `combined` | ✓ | ✓ | ✓ |

- **Partial answers** ([`rote00/v2.py`](rote00/v2.py)): a query's scope is
  served from reused facts for covered units and from local extraction of the
  rest. Every sampled query's merged answer is compared with the fully local
  answer. Query coverage becomes the mean served share of each query's scope
  work (`1 - local_work_share`).
- **Interface projection** ([`rote00/projection.py`](rote00/projection.py),
  `interface-projection-v1`): declaration and export facts are keyed on the
  exact key with the target triple replaced by the target cfgs the package's
  library sources name, plus pointer width and endianness, and with each
  extern's key replaced by its projected key. The facts stage derives
  projected facts from the same rustdoc JSON, naming external items by
  projected key. References stay on exact keys. Every projected-key collision
  across the corpus must carry identical projected parts.
- **Published build-script outputs** ([`rote00/buildscripts.py`](rote00/buildscripts.py),
  `build-script-run-v1`): a build-script run is keyed by the exact key of the
  compiled script, package, platform, host, features, profile and its `links`
  runs. A covered run is fetched (its cfgs, environment and OUT_DIR content)
  instead of compiled and run. Coverage is leave-one-project-out. The client
  still plans the build, computes keys, verifies fetched OUT_DIR content, and
  runs every uncovered, private or unkeyable script.

v2 accounting adds two client charges to context establishment for every
candidate: planning (CPU of `cargo doc --unit-graph`, recorded at extraction)
and key computation (measured during analysis).

### First v2 run (2026-11-15, unscored, dirty tree on `8af56ee`)

Cold extraction. No candidate meets the v1 thresholds:

| Check (threshold) | exact | partial | projection | build-scripts | combined |
| --- | ---: | ---: | ---: | ---: | ---: |
| unit coverage (≥ 0.5) | 0.290 | 0.290 | 0.290 | 0.290 | 0.290 |
| prefix query coverage (≥ 0.25) | 0.000 | 0.011 | 0.000 | 0.000 | 0.013 |
| references query coverage (≥ 0.25) | 0.013 | 0.032 | 0.013 | 0.013 | 0.032 |
| avoided extraction (≥ 0.4) | 0.155 | 0.155 | 0.149 | 0.250 | 0.242 |
| context establishment (≤ 0.5) | 0.519 | 0.519 | 0.526 | **0.334** | **0.340** |
| answer mismatches + key conflicts (0) | 0 | 0 | 0 | 1 | 1 |

- **Partial answers** are correct (0 mismatches over every sampled query) but
  serve little: the median prefix or references query still needs 99–100% of
  its scope work locally, because the uncovered scope units share almost the
  whole rmeta closure.
- **Projection** is sound on this corpus: 745 exact keys map to 669 projected
  keys with 0 conflicts. Its gain is limited to Linux configurations reusing
  macOS facts (tokei/linux 5 → 13 covered units). Most crates name a target
  cfg somewhere, and that splits their dependents recursively. 3 units were
  refused because a projected key was ambiguous within one closure.
- **Build-script outputs** are the only candidate that moves a threshold:
  context establishment drops from 0.52 to 0.33 (94 of 283 registry
  build-script runs covered leave-one-project-out). It also records a
  correctness failure: `lock_api 0.4.12` has one build-script key but two
  OUT_DIR digests across two bat configurations. Its autocfg probes write
  compiler output into OUT_DIR, which is not reproducible.

## Completeness fix (v1 and v2)

An answer whose scope includes a unit with no facts for the operation (for
references: references never produced) is now refused as incomplete. Before,
it was answered as an empty complete answer. A refused answer never counts as
covered. On corpus-v1 every documented unit has references, so no v1 number
moves.

## Format changes (additive only)

Existing fields keep their meaning; readers of v1 formats can ignore the new
ones. The v2 analysis reports a candidate as unmeasured when its inputs are
absent (for example a facts directory without projected facts).

- Invocation records (`build/runs/*/*/invocations/*.json`): `out_dir_bytes`,
  the raw size of OUT_DIR.
- `build/runs/*/*/run.json`: `target_cfgs` (`rustc --print cfg` per triple for
  the configuration's target and the host) and `unit_graph` (timing of
  `cargo doc --unit-graph`, same fields as `rustdoc`). Cargo's stderr from that
  command now goes to `unit-graph.log` instead of being discarded.
- `build/facts/*/*/units.json`: top-level `projection_scheme`. Every unit row:
  `extern_names` (parallel to `externs`), `out_dir_bytes`, `projected_key`.
  Documented unit rows: `projected_scheme`, `projected_self_key`,
  `projected_facts`, `projected_part_digests`, `projected_zst_bytes`.
- `build/facts/*/*/<key>.iface.json.zst`: projected declaration and export
  parts.
- `results/<run>/summary.json`: per-run `refused_answers`.

## Findings recorded while building the harness

These are part of the result. Each one changed the harness instead of being
hidden:

- `rust-analyzer scip` indexes workspace members only, never dependency source,
  so it cannot be a closure-wide references baseline. Compiler-resolved
  links from rustdoc replace it.
- `objc2` reads `MACOSX_DEPLOYMENT_TARGET` through `option_env!`. Ambient
  environment can change a dependency's meaning, so keys include every env read
  that the compiler records. Producers would have to publish that set for lookups.
- Rustdoc JSON spans and rendered source paths contain absolute paths, and
  generated files sit in a Cargo-hashed `OUT_DIR`. Facts are therefore normalized
  per unit (`$OUT_DIR/...`); without that, equal contexts would not share facts.
- Cross-compiling to `x86_64-unknown-linux-gnu` fails on this host for bat, eza
  and fd-find, because C build scripts need a cross C toolchain. These contexts
  are recorded as failed, not dropped.

## Layout

```
config/evaluation-v1.toml   versioned contract, frozen 2026-11-14 ⇒ scored report
config/evaluation-v2.toml   draft candidates contract ⇒ unscored v2-report.md
corpus/projects-v1.toml     8 crates.io CLI tools × configurations, pinned checksums
rote00/                     harness (stdlib-only Python)
tests/                      `make check`
build/                      ignored: cargo-home, downloads, runs, facts
results/<utc>-<commit>/     ignored: summary.json + report.md (v1), v2-summary.json +
                            v2-report.md (v2) for each analysis
```

Commit reviewed evidence separately under `evidence/<run-id>/` once the
contract is frozen and a scored run is accepted for the record.
