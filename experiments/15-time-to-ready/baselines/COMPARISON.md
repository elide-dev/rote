# Rote, IntelliJ, JDT LS, Kythe and NetBeans on the same two Java consumers (2026-11-17 and 2026-12-04, UNSCORED)

Rote and JDT LS figures are from `results/20261117T022210Z-9dd1884f` (Rote
tier 1). IntelliJ figures are from `results/intellij/` ([INTELLIJ.md](INTELLIJ.md),
IntelliJ IDEA 2026.3, shared indexes on). Kythe figures are from
`results/kythe-20261117-gjf` and `results/kythe-20261117-jib`
([KYTHE.md](KYTHE.md), Kythe v0.0.76, precomputed mode). NetBeans figures are
from `results/20261204T012042Z-ed5373f0` ([NETBEANS.md](NETBEANS.md), Apache
NetBeans 32's Java LSP server, Maven project, cold session, first repetition).

| | Rote | IntelliJ (JetBrains shared indexes on) | JDT LS | Kythe | NetBeans LSP |
| --- | ---: | ---: | ---: | ---: | ---: |
| **google-java-format** | | | | | |
| Time to ready, cold | **1.71 s** | 11.85 s | 7.27 s | 27.6 s (64.5 s without precomputed entries) | 17.60 s |
| Time to ready, warm | **1.56 s** | 6.66 s | 6.55 s | not measured | 18.01 s |
| Time to ready, restart | (warm tier) | not measured | 4.41 s | not measured | 9.28 s |
| Queries answered, of 25 | 25 | 25 (24 warm) | 18 | 17 | 21 |
| Client CPU | **1.45 s** (0.17 s for dependencies) | 119.8 s | 33.8 s | 42.6 s | 69.2 s |
| Bytes fetched | **0.61 MiB** | 5.74 MiB | 5.74 MiB | 33.2 MiB | 5.74 MiB |
| **jib-core** | | | | | |
| Time to ready, cold | **2.05 s** | 12.58 s | 9.32 s | 80.5 s (253.9 s without precomputed entries) | 19.39 s |
| Time to ready, warm | **1.83 s** | 6.93 s | 7.54 s | not measured | 17.47 s |
| Time to ready, restart | (warm tier) | not measured | 5.29 s | not measured | 9.35 s |
| Queries answered, of 25 | 25 | 25 | 18 | 20 | 21 |
| Client CPU | **1.59 s** (0.21 s for dependencies) | 104.2 s | 38.2 s | 101.6 s | 66.9 s |
| Bytes fetched | **1.44 MiB** | 19.93 MiB | 19.93 MiB | 121.5 MiB | 19.93 MiB |
| **Both** | | | | | |
| Wrong answers | 0 | none reported | 0 | 0 (it never claims an answer is complete) | 0 |
| Exported-name prefix lookup | yes | yes | types only | no equivalent | types only |
| Kotlin | yes | yes | no | no | no |
| Work before the first query | **own code only** | indexes every dependency jar | indexes every dependency jar | builds serving tables for the whole closure (1.0 and 3.5 GiB) | scans the JDK and every dependency jar |
| Dependency versions differ from the producer's | bound by witness, or reported unbound | not applicable: it indexes the consumer's own jars | not applicable: it indexes the consumer's own jars | references go missing with no signal | not applicable: it indexes the consumer's own jars |

Single runs on a shared machine, unscored, on two Java consumers. Time to ready
is cold, at the broadband profile. Bold marks a clear winner.

- **Not gate figures:** the ratios are not computed over commonly answered
  queries.
- **Kythe** is run with each dependency's entries produced ahead of time, once
  per release. jib-core's Kythe run overlapped another job using up to 12
  cores.
- **IntelliJ:** "shared indexes on" bought only the index bundled for the IDE's
  own runtime. Nothing was downloadable for the project's JDK, and the
  Maven-library index server refused access, so it still indexed every
  dependency jar.
- **JDT LS** may be under-scored by a tab-column bug in the shared baseline
  helper, which is not yet fixed.
- The IntelliJ and Kythe baselines are drafts and are not yet wired into
  experiment 15's report.
- **NetBeans** figures are from a later run of the tree (2026-12-04) than the
  Rote and JDT LS figures; its times to ready are over the queries it and Rote
  both answer. On the whole JVM corpus it answers slightly more than JDT LS at
  about twice the time to ready and CPU ([NETBEANS.md](NETBEANS.md)).
- **Restart** rows (JDT LS and NetBeans, from `results/20261204T065639Z-f1d2d38b`)
  are the server started again over the previous session's kept state, the
  [Startup](https://wiki.apidesign.org/wiki/Startup) essay's "restart" case and
  the one comparable with Rote's warm tier, whose figure is the warm row
  ([NETBEANS.md](NETBEANS.md), "Which startup is measured").
