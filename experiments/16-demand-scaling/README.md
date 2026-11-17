# 16 — Demand scaling: implementation

Implements [BRIEFING.md](BRIEFING.md). Contract:
[`config/evaluation-v1.toml`](config/evaluation-v1.toml) (draft, so every
report says **UNSCORED**). JVM (Java and Kotlin) only.

```sh
(cd experiments/16-demand-scaling && mise trust && mise install)   # once: elide (kotlinc)
mise exec -- make -C experiments run ONLY=16-demand-scaling       # build, check, run
make build   # 11's JVM producer side at the pin (build/l11), then the demand store
make check   # unit tests; demand binder = 11's binder on sampled sites of every config
make run     # whole vs demand clients, size ladder, fraction used, kotlinc directory classpath
```

Requirements: uv and Python 3.14 (stdlib only); `git` (to extract 11 at the
pin); 11's pinned JDK through mise for its pairwise tables (as 14);
`elide` 1.6.3 (this directory's `mise.toml`, the repository's version) for
`elide kotlinc`; 11/interface's `build/` (stub caches, recorded kotlinc
arguments, open-audit shim). No network. A cold `build` takes about 20 min
(11's JVM producer side about 7, the re-cut about 13: producer cost was not
optimised), `check` about 5, `run` about 10.

## The problem

11's binder, and 14's and 15's clients built on it, fetch each release's
whole intrinsic shard (zstd JSON with its interface tables, declarations,
exports and every reference site), parse it, and build the class-to-jar
table over every jar of a unit's closure before binding one site. kotlin-stdlib's
shard is 1.2 MiB compressed with 102,744 sites; Guava's 1.8 MiB with 163,211.
A consumer pays for the whole release whatever it uses: in 15's first run
the JVM client's peak RSS was 1.0 GiB for jib-core. kotlinc maps whole stub jars.

## Demand-addressed release objects ([`rote16/store.py`](rote16/store.py))

Each 11 shard is re-cut, content unchanged, into pages addressed by what a
consumer asks: class (`c`), subtype (`s`), member name (`m`), member key (`k`),
simple name (`w`, Kotlin witness), declaration (`d`), export (`e`), export
name (`n`, prefix), site (`r`) and target (`o`, usage sites). Pages are 12's
entry lists, cut at 32 KiB, zstd 19, each verified by its Merkle proof under a
release root (12's tree). A lookup reads the manifest, one directory page and
one leaf (a range may take one more leaf).

## Demand binder ([`rote16/client.py`](rote16/client.py))

11's own `Binder.bind_target`, unchanged, over lazy views: `["members"].get(name)`
and class membership are page lookups; the class-to-jar table is "the first
jar in classpath order whose `c` section has the class"; supertypes come from
`c` with 11's first-jar-wins rule and subtypes from `s`, so the name-family
witness's `related()` is exact; the Kotlin name witness and Kotlin package
members (11's `jvm_kotlin`) are `w` and `k` lookups; pairwise tables are
fetched only when a site blames one jar.

**Check** ([`rote16/check.py`](rote16/check.py)): on every one of the 24 JVM
configurations, 322,288 sampled sites (every site of small units) bind to the
same values with the same cause as 11's own whole-shard `bind_all`, including
pairwise-table rebinding; 12,278 declarations fetched by key equal the shard's.
Unit tests check the section keys, lookups, the fixed page count per lookup,
and that a tampered page is rejected.

## Results (run `results/20261116T225108Z-43fe325b`, UNSCORED, gradle-* data before the Maven/Elide migration)

Whole = the 11/14/15 client path (whole shards, fetched, decompressed, parsed;
11's tables over the closure). Demand = pages named by lookups, verified. Same
queries, same Python process model; every query cold (no cache, `F_NOCACHE`
reads); one process per scenario (peak RSS). Answers of the two clients were
identical in every scenario.

**Corpus workload** (cold p95 ms and per-query bytes, whole → demand):

| Configuration | declaration | prefix | references (closure-wide) | own-code resolution | process CPU s | peak RSS MiB |
| --- | --- | --- | --- | --- | --- | --- |
| ktor-client-okhttp (Kotlin) | 32.6 → 1.5 ms; 168 → 5.0 KiB | 33.6 → 0.7 | 6,726 → 5.2 ms; 23.6 MiB → 130 KiB | 711 → 12.5 ms; 3.5 MiB → 460 KiB | 18.5 → 0.06 | 2,555 → 72 |
| jib-core (Java, Guava) | 38.7 → 2.2 | 125 → 8.8 | 1,420 → 14.5; 4.9 MiB → 81 KiB | 3,846 → 17.3; 8.4 MiB → 475 KiB | 8.3 → 0.08 | 2,560 → 119 |
| okhttp (Kotlin) | 104 → 0.6 | 105 → 0.5 | 641 → 20.1; 3.8 MiB → 140 KiB | 105 → 8.3 | 3.8 → 0.06 | 1,626 → 78 |
| retrofit (Java) | 102 → 1.1 | 103 → 1.9 | 777 → 5.9; 4.9 MiB → 159 KiB | 121 → 4.8 | 4.0 → 0.04 | 1,471 → 60 |

A declaration lookup is 3 pages (manifest, directory, leaf), a prefix 5 (two
sections); a closure-wide reference query 32–69 pages over every unit whose
closure holds the target.

**Dependency size ladder** (single-release queries, cold; whole → demand):

| Release | Shard KiB | decl p95 ms | decl KiB | bind 10 sites ms | peak RSS MiB |
| --- | ---: | --- | --- | --- | --- |
| failureaccess 1.0.1 | 1.7 | 0.1 → 0.2 | 1.7 → 2.2 | 0.3 → 0.2 | 27 → 27 |
| ktor-http-cio 3.6.1 | 42 | 2.6 → 0.4 | 42 → 4.5 | 225 → 12 | 320 → 52 |
| okio-jvm 3.6.0 | 194 | 12.7 → 0.8 | 194 → 5.6 | 110 → 8.3 | 251 → 48 |
| jackson-core 2.21.1 | 576 | 46.6 → 2.6 | 576 → 7.2 | 40 → 1.0 | 118 → 38 |
| kotlin-stdlib 2.2.21 | 1,214 | 114 → 4.6 | 1,214 → 7.9 | 104 → 1.4 | 236 → 45 |
| jackson-databind 2.22.1 | 1,761 | 131 → 8.8 | 1,761 → 7.3 | 152 → 6.6 | 339 → 68 |
| guava 33.6.0-jre | 1,773 | 167 → 7.6 | 1,773 → 9.7 | 157 → 1.7 | 311 → 59 |

Whole cost grows with the release (binding a site also loads the unit's
closure: mordant-jvm-jna's 8 KiB shard costs 187 ms and 287 MiB because its
closure holds kotlin-stdlib). Demand bytes per declaration stay at 2–10 KiB
and latency in single milliseconds across a 1,000× size range; binding a site
costs a few pages per closure jar the witness consults.

**Fraction used** (bind k sites of one release in one cold query; whole → demand):

| Release | k | ms | MiB fetched | pages | peak RSS MiB |
| --- | ---: | --- | --- | ---: | --- |
| kotlin-stdlib 2.2.21 | 1 | 99 → 4.6 | 1.20 → 0.01 | 4 | 234 → 44 |
| | 100 | 104 → 14 | 1.20 → 0.23 | 89 | 234 → 52 |
| | 10,000 | 157 → 71 | 1.20 → 0.91 | 361 | 240 → 87 |
| | 102,744 (all) | 357 → 348 | 1.20 → 0.91 | 361 | 295 → 170 |
| guava 33.6.0-jre | 1 | 146 → 9.2 | 1.77 → 0.01 | 8 | 308 → 58 |
| | 100 | 147 → 19 | 1.77 → 0.29 | 123 | 308 → 68 |
| | 10,000 | 227 → 97 | 1.77 → 1.79 | 675 | 313 → 127 |
| | 163,211 (all) | 500 → 525 | 1.77 → 1.79 | 675 | 398 → 267 |

Demand cost grows with k and meets the whole cost only when the consumer
binds the whole release. Bytes saturate earlier than CPU: sampled sites spread
over every page of the `r` section by about 1,000 sites (1%), so a client that
binds more than that should fetch the section's pages in one batch.

An earlier pass decoded each page's key list on every lookup and was 15×
slower than whole at k = all; caching decoded keys per page fixed it.

**kotlinc and stub jars** ([`rote16/lazyclasspath.py`](rote16/lazyclasspath.py)).
`elide kotlinc` (Kotlin 2.5.0-Beta2, the repository's elide pin) re-ran each
Kotlin consumer's own-code compilation, with 11/interface's recorded arguments
and files and the plugin removed, once over the verified stub jars and once
over the same stubs as directories, under 11/interface's open-audit shim.
Both runs gave the same diagnostics (codegen fails identically in both: the
inliner needs method bodies the stubs strip; analysis completes).

| Configuration | stub classes opened / available | compressed KiB opened / in jars |
| --- | --- | --- |
| clikt | 407 / 2,035 (20%) | 446 / 1,586 |
| ktor-client-okhttp | 749 / 4,269 (18%) | 751 / 3,414 |
| moshi-kotlin | 314 / 3,134 (10%) | 350 / 2,013 |
| okhttp | 364 / 1,127 (32%) | 400 / 911 |

Over a directory classpath kotlinc opens only the class files its analysis
(and the attempted inlining) needs, by path. A page-backed virtual directory
(files fetched on first open, verified) would therefore fetch 10–32% of the
stub classes. Over jars it maps every jar whole. The fetch-on-open mechanism
itself (a FUSE/NFS mount or a kotlinc file-system hook) is not implemented
here; the Java worker is implementing on-demand stub pages for javac, which
this would reuse.

## Wired into 14 and 15; 11 pin 9dd1884 (2026-11-17, UNSCORED)

- **Pin.** 11 moved to `9dd1884` (its classpath soundness fix f06551e and producer
  classpath tables 13e5cab). The 11 producer outputs are those 14 built at the same pin
  (copied into `build/l11`, recorded in its build summary), not rebuilt twice.
- **Ported to the demand binder** (11's rules, decided from pages): table-only releases
  (classpath tables, "release not produced"); the `removed` jar rule and its per-file
  `removed_files`, decided from one `r` range per file; 11's `tainted_files` rule
  (a `self|src:` target in a file with any unbound site), also per file; and
  declarations/exports through 11's `decl_cond` (the manifest now lists every
  declaration condition) and `doc_check` with class lists as lookups and overload
  siblings as one `d` range.
- **Store.** 267 objects (243 releases + 24 classpath tables) re-cut in 398 s wall
  on 8 processes (was single-process).
- **`make check`:** 846,625 sampled sites in all 35 Maven/Elide configurations bind
  to the same values and causes as 11's whole-shard `bind_all`; 31,340 declarations
  by key equal the shards; 110,626 declarations and 107,953 exports bind (or unbind,
  with the same cause) as 11's `bind_unit`. 0 differences.
- **14 (exhaustive).** With `ROTE_JVM_LINK=demand`, 14's equivalence check binds every
  stored edge of every unit of the 35 configurations through this binder: 14,257,982
  sites bound and 248,937 unbound, 0 units differing from 11's `bind_all`, the same
  counts as 14's whole-shard split binder.
- 14 and 15 now use this binder for their JVM link step by default (14's
  `[client] jvm_link`); see their READMEs for the runs. The size-ladder and corpus
  scenarios of `make run` were not re-run at this pin.

## What this means

- **Every consumer-side JVM path can be made demand-proportional** without
  changing a binding: declarations, prefixes, closure-wide usage sites, own-code
  target resolution and site binding all cost a fixed number of pages per
  release touched. Cold p95 drops from 33–6,700 ms to 0.5–20 ms, bytes per query
  by 20–180×, and peak RSS from 1.5–2.6 GiB to 60–120 MiB on these
  configurations.
- **Remaining size-dependent work:** a manifest per closure release (1–2
  KiB each); the name-family and Kotlin witnesses, which look up names in every
  *changed* jar; subtype walks across the closure for members found in a
  changed jar; and kotlinc's whole-jar reads until a lazy classpath exists.
- **Not done here:** 14's and 15's clients still use 11's whole shards; the
  demand binder is a drop-in for their link step (same `bind_target`). Producer
  cost was not optimised: the re-cut stores references once per `--release`
  variant, so objects are 8× 11's shards (224 MiB for 110 releases).
- 12's paged layout already gives 00's facts item-addressed declaration and
  prefix pages; 00's own analysis, which decompresses whole objects per cold
  query (1,951 ms prefix p95 with Kotlin references), is the path this replaces.

## Layout

```
config/evaluation-v1.toml   draft contract: hypothesis, store, workload, proposed gates
rote16/l11.py               11 at the pin: snapshot and JVM producer build (as 14)
rote16/store.py             demand-addressed release objects (registry side), page server
rote16/client.py            session (fetch, verify, cache), lazy shard views, demand binder
rote16/check.py             demand binder = 11's binder on sampled sites; declarations by key
rote16/run.py report.py     whole vs demand scenarios (fresh process each), report.md
rote16/lazyclasspath.py     elide kotlinc over stub jars vs stub directories, open audit
tests/                      unit tests (hand-computed)
build/ results/             ignored
```
