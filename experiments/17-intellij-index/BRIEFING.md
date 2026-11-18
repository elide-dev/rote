# Experiment 17 · IntelliJ identifier index

**Status** — Local prototype, unscored.

Can a Rote projection serve a built-in IntelliJ index on a cold project open? Use the pinned IDEA distribution from experiment 15. Produce identifier postings from a project snapshot, then start an independent consumer with empty IDE caches. Check whether IDEA accepts covered files for that index, whether the built-in Java usage search selects the right overload, and whether editing the source changes the results. Keep producer work and consumer work separate. See the [experiment guide](README.md) for the commands and measured coverage.
