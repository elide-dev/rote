# 14 — Cross-library usage sites: implementation

Implements [BRIEFING.md](BRIEFING.md), experiment 14 of
[PLAN-consumer-impact.md](../PLAN-consumer-impact.md) (sections 2.3 and 5).
The contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml) is a
**draft**, so every report says **UNSCORED**.

```sh
mise exec -- make -C experiments run ONLY=14-usage-sites   # build, check, run
make build   # 11 at the pin (producer side), outbound shards + filters, truth + workload
make check   # unit tests + split binder = 11's binder, routing, filters, tampering, determinism
make run     # offline: every query cold and warm on the client; results/<utc>-<commit>/
```

Requirements: uv and Python 3.14 (stdlib only; pinned by the repository's
mise config and `uv.lock`); `git` (to extract 11's code at the pin). The first
`build` re-runs 11's producer side, which uses 11's pinned toolchains through
mise: Corretto `25.0.4.8.1` (javac, JVM pairwise tables; 11 refuses any other
version) and Node `24.22.1` with 00's npm-installed TypeScript (merge tables).
That step is skipped once `build/l11/build` holds outputs for the pin. All
tools run with an allowlisted environment (`PATH`, `USER`, `LOGNAME`, `SHELL`,
`TMPDIR`, `TERM`, `LANG`, `LC_*`; 11 sets `HOME` under `build/`). Nothing uses
the network. A full `make clean build check run` takes about 8 minutes on an
18-core M5 Max (11's producer build about 3 of them, 4 workers, niced);
afterwards `build check run` takes about 5.

Inputs, all read-only:

- **11 at commit `e066240368ea`** (`rote14/l11.py` `PIN`; `7be9959667e5` before the Kotlin round): `rote11/`, its config
  and pyproject are extracted with `git archive` into `build/l11/`. One line is
  patched (`EXPERIMENTS = HERE.parents[2]`) so the snapshot resolves 00's
  inputs; the stamp records the pin and the `rote11` tree hash. 11's working
  tree and `build/` are not read: another worker is extending 11.
- `../00-useful-coverage/{build,jvm/build,ts/build}/facts` (consumer local
  facts and unit graphs: ground truth) and, through 11's producer step, 00's
  producer stores.
- `../12-shard-layout/build/workload/<eco>.json.zst` (00's sampled queries as
  12 captured them) and 12's `layout` module (entry lists, cuts, Merkle tree).
- `../13-closure-vector/build/manifests` (closure manifest sizes).
- `../11-link-binding/interface/build/jvm/{truth,client}` and `rote11i`
  (consumer own-code indexes, JVM).

`build` fails naming the make target when 00's or 12's inputs are missing.

## Outbound reference shards and filters (registry side, [`outbound.py`](rote14/outbound.py))

One outbound shard per release (Rust and TypeScript per release, JVM per jar),
holding every stored reference edge of 11's intrinsic shard under every
producer condition, keyed by **target**, not by site:

    key   = slot NUL sha256(symbolic target)[:8] symbolic target      (12's ref key)
    value = [[site, stored edge, [[condition-set index, count, (JVM) other edges], ...]], ...]

| | Slot | Symbolic target |
| --- | --- | --- |
| Rust | the edge's import slot (`serde@~1`, `toolchain`, `url`) | the slot-form target (`serde@~1\|serde/trait.Serialize.html`) |
| JVM | `x` (another jar) or `self` | `x\|sym\|kind`: the producer's defining coordinates are witness data, because the binder binds by class name through the consumer's class-to-jar table |
| TS | the first non-toolchain component's slot (`name@*`) | components sorted; globals under `@global:<chain>` **and** under their producer target |

`variants` lists every stored variant of the site, so the client applies 11's
condition pick exactly (Rust sandwich mode must know whether two profiles share
a variant). Condition sets are interned in the release manifest (`conds`).
Pages are cut at 64 KiB (12's `cut`; a single larger entry gets its own page
and is counted), compressed alone with zstd 19, Merkle tree over the
compressed pages (12). The **outbound manifest** (12's entry-list format):
`meta` (format, release, own slot, page count, Merkle root, condition table,
filter digests) plus one directory entry per page. Its SHA-256 is the
release's outbound root (signed-root stand-in).

**Filters**, over `key_hash = first 8 bytes of SHA-256(symbolic target)`,
little endian ([`filters.py`](rote14/filters.py)):

- `ext`: xor8 (Graf and Lemire; 3 blocks, `3L = ⌊1.23 n⌋ + 32` one-byte
  slots, 10-byte header) over the keys whose slot names *another* release.
  This is the one the client uses: a usage query for `D::f` only ever looks for
  a key in `D`'s slot, and a release's references to itself are in its own
  slot.
- `all`: xor8 over every key; `bloom`: Bloom 10 bits/key, k = 7 over the `ext`
  keys. Both are for comparison only.

The closure manifest would carry each instance's outbound manifest and `ext`
filter (sizes reported against 13's closure manifests).

**Optional derived index** (`inbound`): per dependency slot (JVM: per defining
artifact `group:artifact`), symbolic target → [[release, edge count], ...]
over the whole store: ecosystem-wide users of a release's items. Only its build
cost and size are measured; no query uses it.

## The query (client side, [`query.py`](rote14/query.py), [`l11.py`](rote14/l11.py))

For a target `t` with defining unit `D` in one configuration:

1. **Candidates**: the binder's dependency units whose closure in the
   client's own lock graph (11's client inputs) contains `D`, or that are `D`
   (00's scope rule, evaluated on the client's graph), grouped by release.
2. **Keys**: Rust `name@~compat|item`; JVM `x|sym|kind` (and `self|sym|kind`
   in `D`'s own jar); TS the target with each release replaced by its slot
   `name@*`, plus `@global:<chain>` for every chain the consumer's merge
   table renders as `t`.
3. **Filter**: keys naming another release are checked against each
   candidate's `ext` filter. Keys in a release's own slot are fetched
   unfiltered in `D`'s own release and skipped elsewhere (there they bind to
   that release).
4. **Fetch**: one page per remaining (release, key), routed by the
   directory, verified by its Merkle path, decompressed, decoded. All pages of
   a query are one round trip.
5. **Bind**: each posting is bound for each candidate unit with **11's
   binder**, split into per-closure *link state* and per-edge binding. Rust
   and TypeScript use 11's classes unchanged: shards are loaded with their
   references replaced by a probe edge, and the probe captures the binder's
   per-unit context (and, for Rust, the dependency statuses at that moment,
   because 11's route witness reads them in binding order). The JVM's
   `bind_refs` is reproduced line for line as state + per-site binding
   (pairwise tables included). An edge that binds to `t` is answered; one that
   does not bind is recorded with 11's cause; nothing is guessed.

Cost model (13's): closure manifest cached; one round trip if any page is
fetched, one more if a dependent lookup ran (Rust/TS route witness over a
dependency's interface, JVM pairwise table), plus page and proof bytes over
bandwidth, plus measured local work (Python, one thread, pages read with
`F_NOCACHE`). Profiles lan 1 ms / 1 Gbit/s, broadband 20 ms / 100 Mbit/s,
far 80 ms / 50 Mbit/s. Cold: empty page cache per query. Warm: pages decoded
in the client cache.

**Audit**: while link state is built and every query answered, a Python audit
hook counts every `open` outside the published outbound store, 11's published
tables and the Python installation, and any process launch, as a violation.

## Ground truth and workload ([`truth.py`](rote14/truth.py), [`own.py`](rote14/own.py))

Ground truth is 00's references answer from each configuration's **local**
facts (the consumer's own extraction of every dependency), with 00's scope
rule: Rust rustdoc units whose rustc extern closure contains `D` (or are
`D`), JVM indexed units (Java or Kotlin index; see the 2026-11-17 truth fix
below) with `D` in `closure_keys`, TypeScript doc units whose
tsc closure plus the ambient environment's contains `D`. An occurrence is
`(unit, file, line, col, len)`. The comparison per query:

- **equal**: answered and in the truth;
- **wrong**: answered, not in the truth, and not in that unit's local facts;
- **outside 00 scope, in local facts**: answered from a unit 00's scope rule
  leaves out but whose local facts have it (0; until 2026-11-17 this check
  compared a `(unit, site)` pair with a bare site string and could never fire);
- **redirected duplicate install** (TypeScript): answered under an install of a
  release that TypeScript redirects to another install of the same release
  (local facts an empty stub; 10 and 11 set these units aside), while the
  same (release, site) is in the truth under the other install;
- **missed**: in the truth, not answered, with the binder's cause, or, when no
  fetched edge was at that site, a diagnosis from the full 11 shard (marked
  `[diagnosed]`; outside the client).

Workload ([`config/evaluation-v1.toml`](config/evaluation-v1.toml)):

- `sampled`: 00's sampled references queries as 12 captured them (Rust 3,519,
  JVM 4,800, TS 6,000);
- `popular`: per configuration, the 3 releases with the most dependent units
  plus configured well-known ones present (serde, serde_json, serde_core,
  libc, log, regex, memchr, anyhow; Guava, Jackson core/databind, okhttp, okio,
  Kotlin stdlib; `@types/node`, undici-types, tslib, `@octokit/types`,
  `@actions/core`); per release the 10 targets used by the most units, then 5
  more drawn with the seed;
- `popular-url` (Rust; added after the first run): per popular release with an
  `html_root_url`, its documentation-link targets `url|<root><page>`, ranked and
  drawn as `popular`. rustdoc renders most cross-crate references this way;
- `own-popular` (JVM): per popular release, the 10 targets the consumer's own
  code uses most (11/interface's own index).

Own code: for the 12 JVM configurations with an own index in
11/interface, the own-code answer is every position whose client target (javac
over producer stub jars) is `t`, compared with javac over the real jars.

## Correctness (`make check`)

- **Unit tests** ([`tests/test_units.py`](tests/test_units.py)), hand-computed:
  the key hash against the FIPS 180-2 `abc` vector; xor8 sizes (`L` for 0, 3
  and 1,000 keys), membership and false-positive rate; the Bloom bits of one
  key; entry keys; `key_of`/`keys_of`/`external` for each ecosystem; slotting
  of query targets; postings, condition interning and JVM co-edges of a tiny
  shard; routing, verification and rejection of a tampered page or root; 11's
  condition pick including Rust sandwich mode.
- **Split binder = 11's binder.** For every configuration (Rust 21, JVM 24,
  TS 30), 11's unchanged `Binder.bind_all()` and the split binder over the
  outbound store (every page of every closure release, every posting) give
  the same bound values at every reference site and the same unbound sites:
  0 differing units of 1,423 / 285 / 827 (1.72M / 3.61M / 0.84M bound sites).
  This checks both that outbound shards hold every stored edge with its
  conditions and that per-edge binding reproduces 11. Building it found
  two subtleties: a JVM site must be bound once, under the posting whose
  stored edge exists in the unit's `--release` variant; and 11's Rust route
  witness reads dependency statuses in binding order (1 unit in eza/linux
  differs if read after the closure is bound), so the link state keeps the
  statuses as of each unit's binding.
- **Routing and filters**: every key of every release (464,729 / 306,875 /
  47,158) routes to the page holding it; 0 false negatives for `ext`, `all`
  and Bloom.
- **Tampering**: 144 of 144 per ecosystem rejected (24 releases × flipped page,
  page at another position, flipped proof hash, dropped proof hash, flipped
  manifest, flipped filter); 0 untampered failures.
- **Determinism**: 12 rebuilt releases per ecosystem are byte-identical
  (manifests, pages, filters).

## First run

Run `results/20261116T052508Z-296d5807` (2026-11-16, UNSCORED, dirty tree on
`296d5807`; 11 pinned at `7be9959667e5`), 18-core M5 Max, shared. `make build
check run` took 5.0 min with 11's producer outputs reused (its first build
adds about 3 min, 340 CPU-s at 4 workers); `run` alone 42 s.

Two earlier runs the same night are kept in `results/` and differ as stated:
`051013Z` counted 3 TypeScript occurrences as wrong. They were diagnosed as one
`@octokit/types` site answered under a duplicate install that TypeScript
redirects (the "redirected" column was added after that run; the gate was not
changed). It also fetched `D`'s own release under every key, not only its own
slot. `051701Z` lacked the Rust `popular-url` workload.

**Gates (plan, set before the first run).**

| Gate | Rust | JVM | TS |
| --- | ---: | ---: | ---: |
| wrong occurrences (0) | **0** | **0** | **0** (+3 redirected duplicate install, see above) |
| dependency files opened / processes (0) | **0** of 1,568 opens | **0** of 334 | **0** of 854 |
| filter false negatives (0) | **0** | **0** | **0** |
| queries fetching beyond (using + filter FP) per key (0) | **0** | **0** | **0** |

Budgets (proposals, before the first run): filter FP rate ≤ 1% passes (at most
0.75%); broadband p95 ≤ 50 ms passes (at most 44.6 ms, Rust `popular-url`);
xor8 `ext` ≤ 1.5 B/key is **missed** (2.1–3.5; see Filters).

**Answers.** Equal / truth occurrences, unbound remainder by 11's cause.

| | Queries | Truth occ. | Equal | Missed (unbound) | Complete & equal queries |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rust sampled | 3,519 | 10,458 | 5,513 (0.53) | 4,945 | 1,703 |
| Rust popular (item targets) | 2,500 | 19,815 | 7,645 (0.39) | 12,170 | 1,261 |
| Rust popular-url (docs links) | 609 | 29,464 | 2,456 (0.08) | 27,008 | 38 |
| JVM sampled | 4,800 | 16,534 | 16,183 (0.98) | 351 | 4,739 |
| JVM popular | 1,003 | 73,940 | 66,358 (0.90) | 7,582 | 941 |
| JVM own-popular | 182 | 24,484 | 23,774 (0.97) | 710 | 177 |
| TS sampled | 6,000 | 60,144 | 53,754 (0.89) | 6,390 | 5,173 |
| TS popular | 1,933 | 171,097 | 124,814 (0.73) | 46,283 | 1,275 |

Largest unbound causes:
- **Rust:** condition class not produced, from non-monotone features (13.4k)
  and from other inputs (13.3k); alias/shared-span sites (3.4k); macro-invoking
  files (2.3k); type-dependent edges (1.9k); path witnesses (1.7k). These are
  11's Rust coverage limits, now seen per symbol. `popular-url` is worst
  because the crates that link to serde/serde_core/libc docs are exactly the
  feature-unified ones.
- **JVM:**
  - the Gradle android Guava jar, whose sources jar is not its own (4.3k;
    corpus revision 1, Gradle has since been removed by decision);
  - truth sites absent from the producer's facts (3.8k, diagnosed);
  - classes absent from the consumer classpath (510).
- **TS:**
  - augmentation in the consumer's program (37.9k);
  - imports the producer left unresolved (8.8k);
  - merge-table misses (3.1k plus 0.9k declarations outside the merge);
  - dependency witnesses (1.0k).

`[diagnosed]` misses (no fetched edge at that site) are edges stored under
another key, which 11 also leaves unbound: for example TypeScript `"node:stream"`
against the consumer's `"stream"`, and Rust sites whose class is not produced.
Not one diagnosed edge binds to the queried target, so the index has no gap.

**Pages against using releases.** Totals over all queries. "Using" means
releases with producer edges under the query key. "No filter" is one page per
candidate release, which is 12's scope fan-out.

| | Pages (`D`'s own / filtered) | Using | No filter | Pages per using release | Candidate releases p50 / max | Pages p50 / p95 / max |
| --- | --- | ---: | ---: | ---: | --- | --- |
| Rust | 9,118 (6,627 / 2,491) | 8,044 | 41,095 | 1.13 | 5 / 32 | 1 / 4 / 13 |
| JVM | 6,779 (5,966 / 813) | 6,542 | 26,274 | 1.04 | 3 / 20 | 1 / 2 / 5 |
| TS | 12,286 (7,923 / 4,363) | 9,439 | 185,184 | 1.30 | 22 / 54 | 1 / 3 / 44 |

Binned by using releases (1 / 2–3 / 4–9 / 10+), mean pages are:
- Rust: 1.07 / 3.21 / 5.57 / 11.5, against 5.6 / 9.5 / 13.7 / 30.8 candidates;
- JVM: 1.03 / 2.47 / 4.32;
- TS: 1.32 / 2.61 / 6.62 / 16.5, against 23–45 candidates.

Every TypeScript unit reaches `@types/node` through the ambient environment, so
there the filter cuts fetches 15×. The excess over 1.0 has three sources:
- `D`'s own release is always fetched; in Rust `popular-url` it never holds
  links to itself (609 pages);
- TypeScript queries have several keys (a global chain and its producer
  target);
- filter false positives.

**Filters** (sizes over all releases; FP rates on the queries' non-member
checks, then on 1,000 random hashes per release):

| | Ext keys / all keys | xor8 `ext` bytes (B/key) | xor8 `all` | Bloom `ext` | FP on queries: xor8 / Bloom | FP random: xor8 / Bloom |
| --- | --- | --- | ---: | ---: | --- | --- |
| Rust | 17,309 / 464,729 | 39,686 (2.29) | 589,952 | 24,917 | 0.40% / 1.51% | 0.40% / 1.07% |
| JVM | 5,403 / 306,875 | 11,360 (2.10) | 382,145 | 7,621 | 0.25% / 0.34% | 0.40% / 0.29% |
| TS | 7,446 / 47,158 | 25,703 (3.45) | 74,552 | 12,229 | 0.75% / 2.92% | 0.39% / 1.64% |

On one key xor8 is at 2^-8 = 0.39%. TypeScript queries check up to several
keys, so per release the rate is higher. The budget of 1.5 B/key (added before
the first run) is **missed**: the 42-byte minimum per filter dominates the many
releases with few external keys. Few of a release's keys name another
release (2–16%), so `ext` is 3–34× smaller than `all`.

**Latency, bytes, round trips** (cached closure manifest; 13's model):

| | Local cold ms p50 / p95 | Warm ms p95 | Bytes p50 / p95 | 2-round queries | lan / broadband / far p95 ms |
| --- | --- | ---: | --- | ---: | --- |
| Rust | 0.22 / 0.73 | 0.11 | 8.5 / 29.3 KiB | 310 of 6,628 | 2.4 / 24.9 / 88.7 |
| Rust popular-url | 0.44 / 1.53 | 0.66 | 19.1 / 45.0 KiB | 141 of 609 | 3.7 / 44.6 / 167.8 |
| JVM | 0.17 / 0.43 | 0.10 | 6.3 / 9.1 KiB | 14 of 5,985 | 1.5 / 21.3 / 82.1 |
| TS | 0.37 / 1.18 | 0.51 | 6.9 / 17.7 KiB | 124 of 7,933 | 2.4 / 22.9 / 84.4 |

As in 13, round trips decide latency. A second round is a Rust or TS route
witness (an interface lookup in a dependency, modeled as one more round
trip; its bytes are not modeled), or a JVM pairwise table (23 fetched).

**Per closure (client).**
- Link state CPU (11's binder without references, median / max): Rust 0.33 /
  0.59 s, JVM 0.05 / 1.40 s, TS 0.28 / 0.67 s. This is once per closure.
- What the closure manifest gains (outbound manifests with directories, plus
  `ext` filters, median / max): Rust 49 / 96 KiB, JVM 6.5 / 68 KiB, TS 15 /
  30 KiB. 13's whole manifest has a median of 94 / 30 / 33 KiB. Filters are
  about 10% of that gain; the directories are the rest.

**Producer side.**

| | Releases | Edges | Keys | Pages (oversize) | zstd MiB | Build CPU-s | Inbound (optional): slots, postings, KiB, CPU-s |
| --- | ---: | ---: | ---: | --- | ---: | ---: | --- |
| Rust | 431 | 1.79M | 465k | 3,136 (65) | 20.7 | 42 | 270, 17,309, 100, 0.23 |
| JVM | 110 | 1.43M | 307k | 3,543 (140) | 19.3 | 58 | 37, 5,403, 45, 0.24 |
| TS | 389 | 315k | 47k | 930 (77) | 3.1 | 13 | 113, 7,446, 38, 0.08 |

Build CPU is mostly zstd 19. The optional inbound postings (ecosystem-wide
users per dependency slot) are cheap here: under 0.25 CPU-s and under 100 KiB
per ecosystem. But this store holds only 00's backfill, not a registry.

**Own code (JVM, 11/interface).**
- 12 configurations (4 Java projects) have own indexes.
- 232 queries have own-code uses, including all 182 `own-popular` queries.
- 7,019 own occurrences: 7,019 equal, 0 wrong, 0 missed.
- Rust, TypeScript and Kotlin consumers are **unmeasured**: 11/interface keeps
  only aggregate counts for them, and deletes the per-reference indexes after
  comparing.

**Findings.**

1. **Usage sites across libraries are answerable from producer data alone
   with no wrong answer.**
   - In three ecosystems, each answered occurrence is in the consumer's local
     ground truth.
   - The client opens no dependency file.
   - Splitting 11's binder into closure link state plus per-edge binding is
     exact on every reference site of every configuration.
   - Coverage is 11's binder coverage, now seen per symbol: JVM 0.93, TS 0.77,
     Rust 0.26.
2. **Fetches track using releases, not the closure.**
   - About 1.0–1.3 pages per using release, against 4–15× more with one page
     per candidate release.
   - At the 54-release TS closures the ratio stays the same.
3. **Rust cross-crate usage is mostly documentation links.**
   - rustdoc renders a reference to a dependency with an `html_root_url` as a
     URL (`url|https://docs.rs/serde_core/1.0.228/...`), not as the item.
   - 00's sampled queries cannot express these (empty scope), so a usage query
     must include the URL form. These edges were published under the slot they
     render to.
   - Their binding is the weakest (0.08), because the linking crates are the
     feature-unified ones (11's condition-class limit).
4. **Per-release filters are small but carry overhead.**
   - Excluding self references cuts keys 6–57×.
   - xor8 holds 2^-8 per key.
   - The fixed per-filter header costs more than the keys in most releases. A
     per-closure merged filter, or no filter for releases without external
     keys, would remove it (not measured).
5. **Latency is round trips.** One round trip for 95% of queries, two when a
   witness or pairwise table is needed. Local work is at most 2.5 ms at p95 (TS popular).

**Unmeasured.**
- Own-code references for Rust, TypeScript and Kotlin consumers.
- Real network transfer: modeled only. Route-witness bytes are not modeled.
- Per-closure merged filters.
- The second-round lookups as cached interface pages.
- Queries for `url!` documentation links that 11 cannot attribute to a release.
- Tier-1/tier-3 manifest assembly with outbound manifests embedded: sizes are
  reported, but not timed through 13's manifests.
- Registry-scale inbound postings.
- Repeated timings: each query is timed once cold and once warm, on a shared
  machine.

## Demand link step (16's binder), 11 at 9dd1884 (2026-11-17, UNSCORED)

Runs `results/20261117T022949Z-9dd1884f` (demand, the new default) and
`results/20261117T022825Z-9dd1884f` (whole, `ROTE_JVM_LINK=whole`), JVM only,
Maven/Elide corpus v3, 35 configurations, 8,299 queries. Dirty tree on `9dd1884`
(this change). Shared machine: 00/jvm's `analyze` and 15's run were running.

- **Switch.** `[client] jvm_link` in the config (`demand` or `whole`; the
  environment variable `ROTE_JVM_LINK` overrides it). `demand` is
  [`l11.DemandJvmLink`](rote14/l11.py): 16's demand binder (11's `bind_target`
  unchanged) over 16's verified pages; no whole shard and no closure-wide table is
  loaded. `whole` is the split binder below, kept for comparison.
- **11 pin 9dd1884.** The split binder now carries 11's f06551e rules
  (table-only releases, `removed` jars and `removed_files`) line for line.
- **Equivalence (`make check`, exhaustive).** Both links bind every stored edge of
  every unit of the 35 configurations exactly as 11's `bind_all`: 14,257,982 sites
  bound, 248,937 unbound, 0 differing units (whole and demand alike;
  `build/check-whole.json`, `build/check-demand.json`).
- **Answers.** Identical per query in the two runs (8,299 of 8,299 equal on
  equal/wrong/missed). Truth 340,265 occurrences: 339,241 equal, 1,024 missed
  (873 "producer classpath jar absent from the consumer closure", 151 file taint),
  **681 wrong** (gate fails). 93 queries; 75 of them in moshi-kotlin's three
  configurations, the rest in other Kotlin consumers and retrofit. Both links give
  them, so they come from 11's binding or 14's truth, not from the demand path
  (resolved below: 14's truth was wrong).
- **Client, whole → demand.** Link-state CPU per configuration 0.73 s median /
  5.45 s max → 0.00 / 0.01. Query cold p95 1.12 → 3.46 ms, bytes p95 18.6 → 31.9
  KiB: the demand path charges the binding pages it fetches to the query, and it
  re-reads a pairwise table on every blamed site (541 fetches against whole's 6;
  a per-session cache is the obvious fix, not done). Dependency files opened: 0 in both
  (the audit allows 16's store and code as published data).
- **Producer.** 11's JVM producer side at the pin re-ran in 488 s wall (6 pairwise
  workers as 11 configures; 107 pairwise tables).

## Truth fix: Kotlin-only units were outside the JVM scope (2026-11-17, UNSCORED)

Run `results/20261117T024543Z-43da4c8e` (demand link, JVM only, 35
configurations). Dirty tree on `43da4c8` (this change). No binder change, so 11
was not rerun.

**Cause of the 681 wrong occurrences (93 queries).** Every one of them, 681 of
681, is a site where the answering unit's own local facts (the consumer's
extraction) hold exactly the query target at exactly that position. None is an
unsound bind. One cause, in two places in 14's comparison:

- **14's truth left out Kotlin-only dependency units (681).** 14 restates 00's
  `dependents_scope`, which keeps "indexed" units by `classes_indexed > 0`.
  That counter is javac's Java index only and predates 00's Kotlin index, so a
  unit whose classes are all Kotlin (okio-jvm 3.6.0/3.7.0/3.18.x, ktor-*-jvm,
  kotlinx-coroutines/serialization/io, okhttp 4.12.0, okhttp-jvm 5.5.1, clikt-core, mordant,
  colormath) was never in scope, though it has Kotlin references facts
  (okio-jvm 3.7.0: 0 Java classes indexed, 77 Kotlin files, 15,641
  references). Rote answered those sites from the producer shards, correctly.
  By configuration: ktor-client-okhttp 401, moshi-kotlin 207 (okio-jvm 3.7.0's
  references to itself and to kotlin-stdlib 1.8.21), okhttp 37, clikt 32,
  retrofit 4. By target release: kotlin-stdlib 500, okio-jvm 180, slf4j-api 1.
- **The "outside 00 scope, in local facts" check never fired.** `local_has`
  compared a `(unit, site)` tuple with the bare site string, so every answered
  site outside the scope counted as wrong even when the unit's local facts
  had it. With it fixed and the old truth, all 681 would have been reported in
  that column, not as wrong.

**Fix.** The JVM scope rule counts a unit as indexed when either index covered
it (`classes_indexed > 0` or `kotlin_files_indexed > 0`,
[`truth.indexed`](rote14/truth.py)); `local_has` compares the pair. Unit
tests cover both. This adds occurrences to truth (the sites real local facts
have), it does not drop any. The popular-release ranking uses the same unit
set, so pure-Kotlin releases can now be popular: the workload went from 8,299
to 8,524 queries (308 popular queries replaced, 533 added, 60 of them
own-popular).

| | before (022949Z) | after (024543Z) |
| --- | ---: | ---: |
| queries | 8,299 | 8,524 |
| truth occurrences | 340,265 | 370,627 |
| equal | 339,241 | 369,459 |
| **wrong** | **681** (93 queries) | **0** |
| missed | 1,024 | 1,168 |
| bound fraction | 0.997 | 0.997 |

On the 7,991 queries in both runs: truth 337,595 → 338,274, equal
336,603 → 337,282 (the 679 formerly wrong sites in those queries, now in
truth and equal), missed 992 in both. The new queries add 176 missed
occurrences (150 "Kotlin name changed in a jar the producer did not have", the
rest file taint and absent producer jars); they are honestly unbound.

00 has the same rule (`rotejvm/analyze.py` `dependents_scope`), so 00's own
references answers and 12's captured workload leave Kotlin-only units out too;
not changed here (open question).

## Layout

```
config/evaluation-v1.toml   draft contract: gates (plan), budgets, workload, network model
rote14/l11.py               11 at the pin: snapshot, producer build, split binder (link state + per edge)
rote14/outbound.py          outbound shards, manifests, filters, inbound index; store and client views
rote14/filters.py           xor8 and Bloom filters
rote14/truth.py             ground truth (00's local facts and scope rule, Kotlin units in) and workload
rote14/own.py               consumer own-code references (11/interface, JVM)
rote14/query.py             the client: candidates, keys, filter, fetch, bind; cost model
rote14/evaluate.py          `run`: audited queries, comparison, diagnosis
rote14/check.py report.py   `make check` data checks; aggregation, gates, report.md
tests/                      unit tests with hand-computed expectations
build/                      ignored: l11 snapshot and its outputs, store, truth, check.json
results/<utc>-<commit>/     ignored: summary.json, report.md, queries.json.zst
```
