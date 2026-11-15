# 00 — Useful coverage: implementation

Implements [BRIEFING.md](BRIEFING.md) for one ecosystem: **Rust/Cargo** on
crates.io. Everything this experiment reads or writes stays in this directory.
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
A full run takes about 5 minutes of extraction plus about 2 minutes of analysis on
an 18-core M5 Max. It needs about 2 GB in `build/`.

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
corpus/projects-v1.toml     8 crates.io CLI tools × configurations, pinned checksums
rote00/                     harness (stdlib-only Python)
tests/                      `make check`
build/                      ignored: cargo-home, downloads, runs, facts
results/<utc>-<commit>/     ignored: summary.json + report.md for each analysis
```

Commit reviewed evidence separately under `evidence/<run-id>/` once the
contract is frozen and a scored run is accepted for the record.
