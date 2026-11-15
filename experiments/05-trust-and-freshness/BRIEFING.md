# 05 — Trust acceptance, freshness, and operational failure

**Status: implemented ([README](README.md)); evaluation contract `evaluation-v1`
is a draft, so runs are unscored.** No accepted results. Follow the shared
[execution and evidence contract](../README.md).

## Question and decision

Can the complete admission/acceptance and renewal path meet the pilot's latency,
availability, and withdrawal budgets? Determine concrete operating parameters
before production rather than measuring object-fetch speed alone.

## Inputs and comparisons

Use local test keys, fixture authority/status records, a local log and witness
simulation, a controllable clock, and persisted client rollback state. Model the
actual public trust requirements before claiming public-profile evidence. A
narrower trust experiment must identify the omitted guarantees and cannot be
reported as equivalent. Do not mutate real signing, witness, or log services.

## Cases and measurements

Exercise cold acceptance, cached acceptance, checkpoint/status renewals, clock
uncertainty, offline grace, missing log or witness responses, lost persistent
state, process restart, key rotation, compromise, rollback, and split views under
the declared witness assumptions. Include newer withdrawal versus an older still
signed positive record, expiry of a withdrawal, and shared-content purge scope.

Measure all fetches, verification work, signing/renewal volume, log growth,
witness load, refresh traffic, recovery time, and withdrawal-observation delay.
Report intended catalog size and extrapolation assumptions; distinguish simulated
cost from measurements of an implemented local service. Availability under weaker
checks is not an equivalent success result.

## Acceptance and handoff

Predeclare timing/resource budgets and failure semantics. Require correct refusal,
stale labeling, anti-rollback behavior, and known-withdrawal precedence. Recommend
validity/refresh parameters or a redesign. Any proposed reduction in public trust
guarantees requires an explicit later profile decision, not a test-only bypass.

Dependencies: independent of codec tuning; integrate the measured acceptance path
into 09. References: BOOT-1–BOOT-7, LIFE-1–LIFE-19, FRESH-1–FRESH-7, DEC-4–DEC-6.
