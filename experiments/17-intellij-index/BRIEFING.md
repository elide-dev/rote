# Experiment 17 · Portable semantic references in IDEA

**Status** — Local prototype, unscored.

Can stock Java Find Usages consume the JVM release artifact shared by other clients, retain exact overload semantics after edits, and avoid writing a second set of postings? See the [experiment guide](README.md) for the fixture and full-workspace Graal probe. Commit b3c0bae records the earlier identifier-index experiment.

The Rote-only profile opens the checkout with project scanning disabled and reports coverage and latency for published reference positions.
