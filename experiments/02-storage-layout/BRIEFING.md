# 02 — Bounded storage layout and edit amplification

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

Does aligning all facets to declaration ranges earn its metadata and update cost?
Choose the simplest deterministic layout meeting the pilot's lookup, size, and
edit budgets. Keep alternative layout identities distinct.

## Inputs and comparisons

Use the same ordered canonical facts and query traces for the aligned-range
candidate and simple independently partitioned facets. Include a straightforward
bounded deterministic partitioner as the reference. Change one dimension at a
time: key/count versus specified byte-aware cuts, leaf-local versus bounded
shared dictionaries, and outlining thresholds. Do not compare differing coverage.

## Cases and measurements

Test tiny/large units, sparse documentation, dense occurrences, long keys, large
payloads, skewed dictionaries, and many explicit empty ranges. Exercise inserts,
deletes, renames, documentation-only edits, edits near forced maximum-count cuts,
and key sets without natural hash boundaries. Compare clean and incremental roots
within each profile; roots across different profiles need not match.

Measure total bytes including dictionaries/routing, object counts, required
requests, bootstrap size, cold lookup latency, validation, peak memory, rewritten
objects/bytes, and transfer amplification. Verify authenticated interval coverage,
exact subject joins, row bounds, and complete-negative answers against a simple
logical oracle. A byte cap cannot be satisfied by silently dropping a row.

## Acceptance and handoff

Set size and latency budgets from 00 before scoring. Publish the chosen boundary,
dictionary, and grouping rules with deterministic fixtures. Retain alignment only
if its measured benefit justifies its cost; report adversarial losses rather than
claiming worst-case local updates from count clamps. Experimental layouts must
not reuse an existing profile identity with changed bytes.

Dependencies: representative facts from 00; concrete codec measurements from 01
where byte-size claims are made. References: STORE-1–STORE-11, ROUTE-1–ROUTE-6,
MERKLE-1–MERKLE-7, DEC-3.
