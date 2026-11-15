# 07 — Search projections: implementation

Implements [BRIEFING.md](BRIEFING.md) for experiment 00's real Rust corpus. It
starts with declaration-oriented lexical search and exact source bindings
(DEC-11). The contract [`config/evaluation-v1.toml`](config/evaluation-v1.toml)
is a **draft**, so every report says **UNSCORED**.

```sh
mise exec -- make -C experiments run ONLY=07-search-projections   # build, check, run
make build    # project 00's facts into lex-v1 projections (offline, ~12 s)
make check    # 25 tests on hand-checked fixtures (no 00 facts needed, <1 s)
make run      # quality, exact operations, costs, maintenance (~1 min, one core)
```

Requirements: uv and Python 3.14 (stdlib only, `uv.lock` pinned). Nothing needs
network access. Every target runs under `nice -n 10` on one core. `run` peaks at
about 3.1 GB RSS, because all projections and the index are resident at once.
`build` and `run` read `../00-useful-coverage/build/facts/` read-only. If it is
missing, they fail and say to run 00 first. They never fall back to synthetic
data. If 00's facts change after `build`, `run` refuses and asks for
`make clean build`. Outputs: `build/projections/` and
`results/<utc>-<commit>/{summary.json,report.md,samples.json.zst}`. The `.zst`
file holds every query, its judged relevant set, the top-10 hits of every
configuration, and every raw latency sample.

## Corpus, subjects and bindings

- **Corpus:** every distinct public (registry) documented unit in 00's facts.
  That is 800 units, 434 package versions, 157,927 declarations and 2.43 M
  reference occurrences. Private consumer units are excluded.
- **Subject** (SEARCH-1): a public pathed declaration from 00's `declarations`
  facet. Methods, fields and impl members are not subjects; rustdoc does not
  path them.
- **Entry** (SEARCH-2): binds the exact unit key, rustc key, package identity,
  path, kind, normalized source span, and the sha256 of 00's canonical
  declaration fact. It names a **payload** by digest.
- **Payload** (SEARCH-4): equal indexed content shares one payload across
  contexts *and versions*. There are 3.23 entries per payload. Withdrawing one
  contributor never removes another's entry. A hit lists the exact entries
  behind it.
- **Hits** are collapsed for display and judging to groups
  `(package@version, path, kind)`.
- **Profile `lex-v1`** ([`textnorm.py`](rote07/textnorm.py),
  [`project.py`](rote07/project.py)):
  - identifier components split at `_`, non-alphanumerics and case boundaries,
    plus the joined form, all lowercased;
  - no stemming; stopwords removed from documentation text and queries only;
  - four fields: `name`, `path` (enclosing modules), `docs`, and `sig`
    (signature type and argument names);
  - a separate case-preserved `ident` table for exact names.

  Its identity is the sha256 of the declared rules plus both source files. The
  hash is a placeholder, as in 01–06 (DEC-2 is open).
- **References** (SEARCH-10): 00's compiler-resolved links, grouped by
  canonical target `<rustc key>|<path>|<kind>`. Cross-crate page spellings
  (`fn.f.html`) and local JSON spellings (`function.f.html`) are unified, which
  is 04's finding 4. A `#member` anchor, `src:` spans, toolchain, external-URL,
  inexact-crate and unproduced targets stay distinct. Binding to a declaration
  happens at query time against live entries. A late target therefore binds
  without re-indexing its referrers, and a withdrawn target stops binding at once.

## What is compared

| Configuration | Fields (weights) | Notes |
| --- | --- | --- |
| `lex-ident` | ident 4, name 3, path 1 | identifier-only baseline |
| `lex-ident-docs` | + docs 1 | adds documentation text |
| `lex-ident-docs-sig` | + sig 0.5 | adds signature terms |
| `lex-ident-docs-tuned` | ident 20, name 3, path 2, docs 3 | *added after the first run*; weights from a dev-split grid only |

Ranking is per-field BM25 over payloads (k1 1.2, b 0.75), plus a constant boost
when the query's last `::` segment equals a declared name exactly. Ties break by
group key.

**Exact operations** are checked against an independent reference
([`reference.py`](rote07/reference.py)). The reference shares no code with
projection or indexing: it scans 00's raw facts and enumerates URL spellings
itself.

- `exact_name(name)`: case-sensitive. It is run on all 300 judged names plus
  100 negative names: absent names, and lowercased spellings of names whose
  lowercase form does not exist.
- `refs_to(declaration)`: 150 subjects sampled from referenced declarations
  plus 150 uniform subjects (83 have no references).
- **Binding check:** every entry in every query's top-10 hits, about 16.5 K
  entries, is compared field by field with the raw fact.

## Relevance judgments ([`judgments.py`](rote07/judgments.py))

Judgments are derived from raw facts by string equality. They are independent
of the index, and their splitter and sentence normalizer are separate code.
Targets are sampled as a package uniformly, then a declaration within it, so
`libc`'s 76 K constants do not dominate. Each query goes to `dev` or `test` by
a hash of its type and text. Tuning may look only at `dev`.

| Type | Query | Relevant |
| --- | --- | --- |
| `name` | declared name verbatim | every group with that exact name |
| `path` | last two path segments | every group whose path ends with them |
| `words` | name split into lowercase words | every group whose name splits the same way |
| `doc` | ≤8 content words of the first doc sentence, minus stopwords and the item's own path words | every group whose first sentence is identical |

**Bias.** `doc` queries reuse the target's own documentation vocabulary. They
are an upper bound for lexical matching of natural-language intent and say
nothing about paraphrase or synonyms, which is where embeddings would differ.
`words` encodes one splitting convention. Relevance is binary, and no person
judged anything. Metrics are MRR, recall@1/10/100 normalized by
min(|relevant|, k), and binary nDCG@10.

## Maintenance ([`maintenance.py`](rote07/maintenance.py))

This follows 04's approach. A seeded sequence of change sets runs over real
units:

1. 8 random admission batches; late targets arise naturally.
2. Withdrawal of the two packages with the most units, then two random packages.
3. Re-admission of one withdrawn package.

After each change set, every logical component is compared with an index rebuilt
from the admitted projections alone (SEARCH-18, SEARCH-27):

- units, entries, payload membership, postings per field, ident, length sums
  and reference postings;
- 60 sampled ranked queries, exact-name and refs answers.

Each step also checks two lifecycle properties:

- a cursor opened before the change set must be refused (SEARCH-14);
- after a withdrawal, no exact-name, ranked or reference answer may contain a
  withdrawn unit.

`make check` repeats this on fixtures with 30 random sequences. A deliberately
leaky withdrawal must be caught (power check).

## First unscored results (2026-11-15, run `20261115T195233Z`, dirty tree)

**Correctness.**

- 0 exact-name mismatches in 400 queries, 0 refs mismatches in 300 subjects,
  and 0 binding errors in 16,556 hit entries.
- The index is identical under another admission order, and 40 re-projected
  units match.
- 0 convergence mismatches over 13 change sets, 0 suppression leaks, and
  0 stale cursors accepted.

**Quality** (test split, 150 queries per type; MRR / recall@10):

| Type | lex-ident | lex-ident-docs | lex-ident-docs-sig | lex-ident-docs-tuned |
| --- | --- | --- | --- | --- |
| name | 0.958 / 0.995 | 0.965 / 0.987 | 0.948 / 0.987 | 0.960 / 0.987 |
| path | 0.863 / 0.964 | 0.838 / 0.968 | 0.833 / 0.965 | 0.869 / 0.968 |
| words | 1.000 / 1.000 | 0.993 / 1.000 | 0.988 / 1.000 | 0.900 / 0.968 |
| doc | 0.004 / 0.007 | 0.161 / 0.231 | 0.162 / 0.228 | 0.474 / 0.629 |

**Costs.**

- Projection takes 8.0 s CPU (`build`, kept apart from indexing).
- Index construction takes 0.65 s CPU (about 240 K entries/s).
- Index size is 27.6 MiB zstd-3 in total, about 171–183 bytes per entry by
  configuration. Reference postings are 14.2 MiB of that, and the entry table
  is 8.7 MiB. The postings themselves are small: `name` 0.75 MiB, `docs`
  1.4 MiB, `sig` 0.47 MiB.
- Warm query p50 / p95 / p99: 0.34 / 2.1 / 7.8 ms (`lex-ident`) and 0.64 / 3.4 /
  8.2 ms (with docs). Refs-to-declaration p95 is 0.005 ms.
- Admitting 100 units costs at most 0.10 s CPU, against a 0.56 s clean rebuild.
  Withdrawals take ≤ 0.01 s. Suppression (apply plus the next query) is
  ≤ 8 ms.

**Relationship coverage.**

- 25% of occurrences bind to a declaration in the corpus, and 70 K of 158 K
  entries are referenced at least once.
- 36% point at local source spans (unpathed or private items).
- 28% go to the toolchain, which has no exact context.
- 9% point into admitted units at pages with no public declaration, such as
  re-export or private paths.
- 1.8% are external URLs, and 47 name a unit outside the corpus.

**Draft budgets.** No configuration meets every one. The doc MRR target (0.50)
is the binding miss: the tuned configuration reaches 0.474 on test (0.538 on
dev). The draft rule would therefore record *narrow/redesign*. That is not a
decision.

## Findings while building

1. **One weighting cannot serve identifier and prose queries.** In the first
   run, doc MRR was 0.16 with docs weight 1: short names that match one common
   query word ("bytes", "string") outscore a declaration whose docs match every
   query word. The dev grid shows a straight trade-off. Docs weight 3 raises
   dev doc MRR to 0.55, but path MRR falls from 0.86 to 0.77 unless the
   exact-name boost rises to 20. The tuned configuration recovers name/path but
   costs `words` 0.10 MRR. A query-shape router (identifier/path vs prose) is
   the obvious next candidate. It is not implemented.
2. **Joined-words query term.** Without it, `words` queries ("choose app
   strategy") scored 0.87 dev MRR under docs weighting. Matching the query's
   2–4 words joined as one identifier term (`chooseappstrategy`, which the index
   already holds for `choose_app_strategy` and `ChooseAppStrategy`) raised it to
   0.99. It was added to `lex-v1` after the first run, using dev results only.
3. **Signature terms earn nothing.** `sig` adds 0.47 MiB and 3,000 more postings
   read per query at p95, for +0.001 doc MRR and small losses elsewhere. The
   draft rule drops it.
4. **Duplicates dominate result lists.** In the top 10, each hit carries about
   1.8 exact entries (contexts), and about 3.4 slots are the same declaration
   in another version (`rayon` 1.10/1.11/1.12 `Bytes`). Version collapse or an
   explicit version policy (SEARCH-13) would free most of the list. Payload
   sharing across versions already keeps the index small (48,863 payloads for
   157,927 entries).
5. **Reference postings are most of the index.** They take 14 of 28 MiB and
   2.4 M occurrences, against 3 MiB for all lexical postings. Only a quarter of
   occurrences bind to a public declaration. Most of the rest are local spans
   and toolchain links, which a declaration-oriented search cannot use as
   subjects.
6. **Query-time binding makes late targets and withdrawal trivial.** Postings
   are keyed by canonical target, not by resolved subject. Admission order and
   withdrawal never re-resolve referrers. 04's late-target invalidation problem
   does not arise for this operation.
7. **At this scale maintenance is not the bottleneck.** A clean rebuild of the
   whole index costs 0.56 s CPU, against 8 s for projection and 372 s of 00's
   rustdoc. This is the same caveat as 04.

## Unmeasured (also listed in every report)

- **Vector/embedding search.** There is no pinned local model or inference
  runtime: the harness is stdlib-only, and hosted APIs are excluded. Adding it
  needs a pinned small model downloaded in `build` and a locked runtime with
  Python 3.14 wheels. See the open decisions.
- **Source-pattern (regex) search.** 00's facts carry no source text, so there
  is no source payload with exact content bindings (SEARCH-2, SEARCH-6). 00's
  verified `.crate` archives could supply it. That includes cross-chunk
  matching.
- **Cold per-query latency and on-disk layout.** The index is in memory and no
  02 layout is applied. The report gives the rebuild-from-projections and
  parse-serialized costs instead.
- **Sharding and failed shards** (SEARCH-22).
- **Concurrent queries during maintenance**, and lag or suppression delay under
  load.
- **Re-exported paths as search keys:** the `exports` facet is not projected.
- **Members as subjects.**
- **Human or paraphrased judgments.**
- **Snippets and payload bytes.**
- **Version selection policy.**
- **The inventory protocol:** interrupted backfill, stale completion, purge and
  replay are 04's and are not reimplemented here.

## Spec coverage

| Requirement | Covered by |
| --- | --- |
| SEARCH-1 | profile `lex-v1`: subjects, fields, normalization, coordinates, identity over rules + code |
| SEARCH-2 | entry bindings; binding check against raw facts |
| SEARCH-4 | payload sharing across contexts and versions; collapsed hits keep exact entries |
| SEARCH-5 | lexical form: original spelling indexed (`ident`), configuration in the report; ranked results make no exhaustiveness claim (exact ops are separate) |
| SEARCH-10 | canonical targets; unresolved/inexact/member kept distinct; one inventory per revision |
| SEARCH-12 | per-unit reverse derivation map; withdrawal suppression check |
| SEARCH-14 | cursors bound to revision; refused after any change set |
| SEARCH-18, SEARCH-19 | clean rebuild from projections equals incremental state after every change set |
| SEARCH-23 | fan-out (posting lists), postings read and candidate counts reported per query type |
| SEARCH-25 (partial) | identifier, NL and relationship queries with negative exact cases; source-pattern unmeasured |
| SEARCH-27 (partial) | removed membership, newly resolved targets, withdrawal during pagination |
| BACKFILL-6/-9 (partial) | projection keyed by exact inputs and profile identity; report states the serving inventory |

## Open decisions for the user before freezing

1. **Doc-query target.** Keep `min_mrr_doc = 0.50`, which nothing meets yet.
   Alternatively, lower it, or allow a query-shape router so identifier and
   prose queries get separate weightings.
2. **Embeddings.** Authorize a pinned local model (for example a small
   sentence-embedding ONNX model fetched in `build`, plus a locked runtime).
   Or record vector search as unmeasured for this profile.
3. **Version collapse.** Should results collapse across versions by default
   (SEARCH-13 policy), with judgments counting any version as relevant?
4. **Source patterns.** Extend projection to source text from 00's `.crate`
   archives, or leave it unmeasured for the initial profile.
5. **Reference postings.** Index only occurrences that bind to public
   declarations (25% of bytes), or keep all targets for completeness.
6. **Judgment realism.** Accept fact-derived judgments, or add a small
   hand-judged paraphrase set.

## Layout

```
config/evaluation-v1.toml   draft contract: profile, configurations, queries, budgets
rote07/                     harness (stdlib-only Python)
tests/                      `make check` (fixtures, metrics, judgments)
build/                      ignored: projections + manifest (input digests, profile id)
results/<utc>-<commit>/     ignored: summary.json, report.md, samples.json.zst
```
