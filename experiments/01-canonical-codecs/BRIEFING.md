# 01 — Strict Bebop versus canonical Cap'n Proto

**Status: briefing only.** No implementation or results. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

Does strict Bebop provide enough semantic fit, size, and end-to-end performance
to repay a project-owned canonical codec? Compare it fairly with canonical
Cap'n Proto plus explicit Rote semantic mappings before encoding-profile freeze.

## Inputs and comparisons

Define one abstract value domain and a small executable schema subset drawn from
the pilot: headers, declarations, references, dictionaries, and column leaves.
Use identical logical values and operations in both encodings. Cap'n Proto must
use its canonical form; ordinary serialization is not a valid comparator.
Map presence, maps/sets, NaNs, signed zeros, and unsupported values explicitly.
Include tiny objects, large leaves, long strings, sparse fields, and nested values.

## Correctness and measurements

Require round-trip and canonical acceptance checks, positive/negative vectors,
decode-then-project agreement, and differential fuzzing against executable
references. Cover map-key collisions, duplicate sets, unknown tags, malformed
UTF-8, width transitions, truncation, offset arithmetic, and zero-width values.
Keep resource refusal separate from malformed bytes.

Measure host mapping, encoding/canonicalization, validation, direct access,
allocation, peak memory, raw and equivalently compressed size, and complete query
cost. Report supported runtimes separately, including SVM when evaluating the
truffledata production implementation; JVM correctness remains required. Record
implementation and maintenance effort honestly rather than inferring it from
throughput. A small optional proof exercise may measure effort and exact covered
properties; it must not turn into a prerequisite for every codec comparison.

## Acceptance and handoff

Predeclare equivalent semantics and pilot budgets. Publish vectors, raw samples,
unsupported mappings, assurance inventory, and a retain/change recommendation.
Never let a faster but semantically weaker decoder win. An unavailable required
codec comparator leaves the encoding-freeze decision open.

Dependencies: 00 supplies representative workloads; synthetic codec fixtures can
start independently. References: ENC-1–ENC-22, ASSURE-1–ASSURE-6, PROOF-1–PROOF-12.
