# Kythe, JDT LS and Rote on the same two Java consumers (2026-11-17, UNSCORED)

Single runs on a shared machine. Rote and JDT LS figures are from
`results/20261117T022210Z-9dd1884f` (Rote tier 1). Kythe figures are from
`results/kythe-20261117-gjf` and `results/kythe-20261117-jib`
([KYTHE.md](KYTHE.md)). Time to ready is cold, at the broadband profile.
"Kythe" is the precomputed mode: each dependency's entries are produced ahead
of time, once per release. Ratios are not computed over commonly answered
queries, so none of this is a gate figure. jib-core's Kythe run overlapped
another worker that was using up to 12 cores. IntelliJ is in
[INTELLIJ.md](INTELLIJ.md).

| | Rote | JDT LS | Kythe |
| --- | ---: | ---: | ---: |
| **google-java-format** | | | |
| Time to ready, cold | 1.71 s | 7.27 s | 27.6 s (64.5 s without precomputed entries) |
| Time to ready, warm | 1.56 s | 6.55 s | not measured |
| Queries answered, of 25 | 25 | 18 | 17 |
| Client CPU | 1.45 s (0.17 s for dependencies) | 33.8 s | 42.6 s |
| Bytes fetched | 0.61 MiB | 5.74 MiB | 33.2 MiB |
| **jib-core** | | | |
| Time to ready, cold | 2.05 s | 9.32 s | 80.5 s (253.9 s without precomputed entries) |
| Time to ready, warm | 1.83 s | 7.54 s | not measured |
| Queries answered, of 25 | 25 | 18 | 20 |
| Client CPU | 1.59 s (0.21 s for dependencies) | 38.2 s | 101.6 s |
| Bytes fetched | 1.44 MiB | 19.93 MiB | 121.5 MiB |
| **Both** | | | |
| Wrong answers | 0 | 0 | 0 (it never claims an answer is complete) |
| Exported-name prefix lookup | yes | types only | no equivalent |
| Kotlin | yes | no | no |
| Work before the first query | own code only | indexes every dependency jar | builds serving tables for the whole closure (1.0 and 3.5 GiB) |
| Dependency versions differ from the producer's | bound by witness, or reported unbound | not applicable: it indexes the consumer's own jars | references go missing with no signal (4,061 guava sites become 0; 15,011 anchors in jib-core) |
