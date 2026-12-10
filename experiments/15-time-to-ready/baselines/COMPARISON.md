# Rote, IntelliJ, JDT LS, Kythe and NetBeans on the same two Java consumers (2026-11-17 and 2026-12-07, UNSCORED)

Rote and JDT LS figures are from `results/20261117T022210Z-9dd1884f` (Rote
tier 1). IntelliJ figures are from `results/intellij/` ([INTELLIJ.md](INTELLIJ.md),
IntelliJ IDEA 2026.3, shared indexes on). Kythe figures are from
`results/kythe-20261117-gjf` and `results/kythe-20261117-jib`
([KYTHE.md](KYTHE.md), Kythe v0.0.76, precomputed mode). NetBeans figures are
from `results/20261207T081501Z-c5698ea1` ([NETBEANS.md](NETBEANS.md), Apache
NetBeans 32's Java LSP server, Maven project, cold session, first repetition),
as is the javac-range row for every side.

| | Rote | IntelliJ (JetBrains shared indexes on) | JDT LS | Kythe | NetBeans LSP |
| --- | ---: | ---: | ---: | ---: | ---: |
| **google-java-format** | | | | | |
| Time to ready, cold | **1.71 s** | 11.85 s | 7.27 s | 27.6 s (64.5 s without precomputed entries) | 18.01 s |
| Time to ready, warm | **1.56 s** | 6.66 s | 6.55 s | not measured | 16.50 s |
| Queries answered, of 25 | 25 | 25 (24 warm) | 18 | 17 | 22 |
| Client CPU | **1.45 s** (0.17 s for dependencies) | 119.8 s | 33.8 s | 42.6 s | 68.2 s |
| Bytes fetched | **0.61 MiB** | 5.74 MiB | 5.74 MiB | 33.2 MiB | 5.74 MiB |
| **jib-core** | | | | | |
| Time to ready, cold | **2.05 s** | 12.58 s | 9.32 s | 80.5 s (253.9 s without precomputed entries) | 19.37 s |
| Time to ready, warm | **1.83 s** | 6.93 s | 7.54 s | not measured | 17.59 s |
| Queries answered, of 25 | 25 | 25 | 18 | 20 | 21 |
| Client CPU | **1.59 s** (0.21 s for dependencies) | 104.2 s | 38.2 s | 101.6 s | 67.8 s |
| Bytes fetched | **1.44 MiB** | 19.93 MiB | 19.93 MiB | 121.5 MiB | 19.93 MiB |
| **Both** | | | | | |
| Wrong answers | 0 | none reported | 0 | 0 (it never claims an answer is complete) | 0 |
| Declaration ranges equal to javac's (agree / differ, both consumers) | **20 / 0** | not measured | 8 / 12 | no ranges | **20 / 0** |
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
- **Declaration ranges:** from 2026-12-04 every declaration a side reports is scored
  against javac's `SourcePositions` of the declaration (+1 equal, −1 different;
  [NETBEANS.md](NETBEANS.md), "Declaration ranges against javac"). Over the
  whole JVM corpus: Rote +74 (74 / 0), NetBeans +74 (74 / 0), JDT LS −20
  (26 / 46: its ranges start at the preceding Javadoc). NetBeans, which runs
  javac itself, and Rote are level as the most javac-compatible language
  servers, agreeing with javac on every Java declaration; JDT LS does not.
- **NetBeans** figures are from a later run of the tree (2026-12-07) than the
  Rote and JDT LS figures; its times to ready are over the queries it and Rote
  both answer. On the whole JVM corpus it answers slightly more than JDT LS at
  about twice the time to ready and CPU ([NETBEANS.md](NETBEANS.md)).
