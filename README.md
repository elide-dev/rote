# Rote

Rote is a distributed software indexing system: publish immutable semantic
facts about code once, compose them under exact dependency bindings and
context, and retrieve only the verified information a tool needs.

This monorepo holds the [Bikeshed specification](spec/index.bs), the research
experiments, and a Bazel-built JVM index producer and reader. Drafts 0.15 and 0.16 record the decisions: those the evidence settles, and the owner's on admission, baselines, and gates. Draft 0.14 added the JVM language profile, written from the one implementation that works end to end. Draft 0.13 changed the model after the first experiment wave ([experiments/README.md](experiments/README.md)). Draft 0.12 rewrote
[specification 0.11](https://github.com/elide-dev/rote/blob/b5f2df388261244ee7442fd623d537994caffc4b/spec/index.bs)
in plain language, merges overlapping requirements, and adds figures. It
changes no wire layout or canonical rule.
The bounded launch profile, staged formal assurance, and experiments that test
whether added complexity earns its cost remain in place.
The [format comparison](https://elide-dev.github.io/rote/#format-tradeoffs) explains the
storage, query, and interchange tradeoffs behind these choices.
The specification is a design proposal. The JVM prototype exercises release
index production, optional Maven attachment delivery and local queries.
Pilot acceptance and interoperability remain open.

## Run the JVM prototype

Bazelisk picks up the pinned Bazel version. Bazel downloads the JDK and
checksum-pinned libraries. This example builds an index for a Java release,
then looks up a declaration and its documentation.

```sh
bazel build //pilot:greeting-1.0
bazel run //jvm:rote -- query bazel-bin/pilot/libgreeting.jar \
    bazel-bin/pilot/greeting-1.0-rote-index.jar declaration org.example.greeting.Greeting
bazel test //...
```

A publisher can attach the index to a Maven release with classifier
`rote-index`. An IDE can request that classifier for an exact dependency
version and open the downloaded index with the matching binary JAR.
See the [JVM reader API](jvm/README.md) and the
[Maven publication and retrieval example](integrations/README.md).

Run `bazel run //pilot/navigation:demo` to follow a call between two modules,
change its overload in an unsaved buffer, and undo. The [navigation example](pilot/navigation/README.md)
also runs on two real Graal SDK modules.

## Open the full Graal checkout in VS Code

Install the [Rote for Graal extension](editors/vscode/README.md) and open the checkout root.
Use Go to Definition and Find All References across mx projects and Visualizer Maven modules, including unsaved edits.
The extension computes Java source facts locally. The [Graal IDE feasibility plan](experiments/15-time-to-ready/GRAAL-IDE-PLAN.md)
covers the separate benchmarks for published indexes and IDE-wide time to ready.

## How it compares

A first, unscored comparison with existing tools on two Java projects
([details](experiments/15-time-to-ready/baselines/COMPARISON.md)):

| | Rote | IntelliJ (JetBrains shared indexes on) | JDT LS | Kythe |
| --- | ---: | ---: | ---: | ---: |
| **google-java-format** | | | | |
| Time to ready, cold | 🟢 **1.71 s** | 11.85 s | 7.27 s | 27.6 s (64.5 s without precomputed entries) |
| Time to ready, warm | 🟢 **1.56 s** | 6.66 s | 6.55 s | not measured |
| Queries answered, of 25 | 25 | 25 (24 warm) | 18 | 17 |
| Client CPU | 🟢 **1.45 s** (0.17 s for dependencies) | 119.8 s | 33.8 s | 42.6 s |
| Bytes fetched | 🟢 **0.61 MiB** | 5.74 MiB | 5.74 MiB | 33.2 MiB |
| **jib-core** | | | | |
| Time to ready, cold | 🟢 **2.05 s** | 12.58 s | 9.32 s | 80.5 s (253.9 s without precomputed entries) |
| Time to ready, warm | 🟢 **1.83 s** | 6.93 s | 7.54 s | not measured |
| Queries answered, of 25 | 25 | 25 | 18 | 20 |
| Client CPU | 🟢 **1.59 s** (0.21 s for dependencies) | 104.2 s | 38.2 s | 101.6 s |
| Bytes fetched | 🟢 **1.44 MiB** | 19.93 MiB | 19.93 MiB | 121.5 MiB |
| **Both** | | | | |
| Wrong answers | 0 | none reported | 0 | 0 (it never claims an answer is complete) |
| Exported-name prefix lookup | yes | yes | types only | no equivalent |
| Kotlin | yes | yes | no | no |
| Work before the first query | 🟢 **own code only** | indexes every dependency jar | indexes every dependency jar | builds serving tables for the whole closure (1.0 and 3.5 GiB) |
| Dependency versions differ from the producer's | bound by witness, or reported unbound | not applicable: it indexes the consumer's own jars | not applicable: it indexes the consumer's own jars | references go missing with no signal |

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
  experiment 15's report. Apache NetBeans's Java LSP server is a further JVM
  baseline in experiment 15, measured on 2026-12-07: it answers slightly more
  queries than JDT LS at about twice JDT LS's time to ready and CPU. Declaration
  ranges are scored against javac's there (+1 equal, −1 different): NetBeans,
  which runs javac, and Rote both agree on all 74 Java declarations (+74 each),
  JDT LS on 26 of the 72 it reports (−20)
  ([details](experiments/15-time-to-ready/baselines/NETBEANS.md)).

## Revision history

- **0.17:** [Current specification](spec/index.bs). Adds a first comparison with IntelliJ, JDT LS and Kythe on two Java consumers to the evidence section; the IntelliJ and Kythe baselines exist as unscored drafts.
- **0.16:** [Pinned specification](https://github.com/elide-dev/rote/blob/cfd7942/spec/index.bs). Adopts the registry-attested match rule as a default, records Sigstore as the direction for operator signing, sets the draft pilot gates at 4 times for time to ready and 1.4 times for store size, and names IntelliJ with shared indexes and Kythe as JVM baselines. See the spec's "Changes in 0.16".
- **0.15:** [Pinned specification](https://github.com/elide-dev/rote/blob/b0b3432/spec/index.bs). Decides the binding-record statement layout, the launch content hash, dictionary scope, linkage semantics, and the pilot's scope; defers production trust policy; and closes all but one inline issue. See the spec's "Changes in 0.15".
- **0.14:** [Pinned specification](https://github.com/elide-dev/rote/blob/d8fe04ff811a12491083abc0242b8f71b0784e3e/spec/index.bs). Adds the JVM language profile of the pilot (units, conditions, producer context, closure establishment, witnesses, binding tables, facet keys, stub jars, own-code indexing), corrects the completeness rule for references, and adds evaluation rules and pilot gates from the JVM runs. See the spec's "Changes in 0.14".
- **0.13:** [Pinned specification](https://github.com/elide-dev/rote/blob/5ab75d3425900f11ce42ede6f57f5157ad3566fc/spec/index.bs). Changes the model after the first experiment wave and the 0.12 review: unit identity without consumer context, symbolic edges and witnesses, a link step with bound, unbound and not-produced outcomes, closure manifests from lockfiles, demand-addressed pages, per-root status, and conformance classes.
- **0.12:** Rewritten in plain language with overlapping requirements merged; no wire or rule change.
- **0.11:** [Pinned specification](https://github.com/elide-dev/rote/blob/b5f2df388261244ee7442fd623d537994caffc4b/spec/index.bs) and [content revision](https://github.com/elide-dev/rote/commit/b5f2df388261244ee7442fd623d537994caffc4b), defining extended primitive semantics, schema refinements, and shared conformance evidence within the upstream Bebop wire layout.
- **0.10:** [Pinned specification](https://github.com/elide-dev/rote/blob/5c132861eaa8293c67fb9be8bbe6f64de98f367f/spec/index.bs) and [content revision](https://github.com/elide-dev/rote/commit/dde26385e74cb096da90d8fc60b69e063c59b360), narrowing the launch profile, staging formal assurance and layout selection, and defining a numbered experiment program.
- **0.9:** [Pinned specification](https://github.com/elide-dev/rote/blob/4f45ce863c56bc6a3ad752a88c41d0ad084892ab/spec/index.bs) and [content revision](https://github.com/elide-dev/rote/commit/0bf32e3c24e83875bf88218152de81cd1050aa19), adding batch queries and format tradeoffs; [publishing-link correction](https://github.com/elide-dev/rote/commit/4f45ce863c56bc6a3ad752a88c41d0ad084892ab).
- **0.8:** [Pinned specification](https://github.com/elide-dev/rote/blob/0dc8e55545533ba2e4b103288daa5cf7f75440fc/spec/index.bs) and [complete revision](https://github.com/elide-dev/rote/commit/0dc8e55545533ba2e4b103288daa5cf7f75440fc), adding search projections, backfill, and incremental maintenance.
- **0.7:** [Pinned specification](https://github.com/elide-dev/rote/blob/db3efdca430980fcf3f9d5005ae636845c10a0f2/spec/index.bs) and [complete revision](https://github.com/elide-dev/rote/commit/db3efdca430980fcf3f9d5005ae636845c10a0f2).
- **Initial conceptual draft:** [Pinned specification](https://github.com/elide-dev/rote/blob/e0d99ac0b92337d521716a4bda521c07c0193bc2/spec/index.bs).

The [specification commit history](https://github.com/elide-dev/rote/commits/main/spec/index.bs)
records changes between drafts. Earlier versions remain historical references,
not additional normative requirements.

## Working on the spec

You need [mise](https://mise.jdx.dev). It installs everything else.

```sh
mise install      # uv (runs Bikeshed) and Elide (runs tools/, serves previews)
mise run build    # render diagrams, then build dist/index.html
mise run dev      # rebuild on change and serve http://localhost:8080
```

| Task | What it does |
| --- | --- |
| `mise run build` | Builds `dist/index.html`; fails on Bikeshed warnings. |
| `mise run check` | Renders diagrams, then checks the spec with warnings and lints as errors; writes no HTML. CI runs this. |
| `mise run dev` | `watch` and `serve` together. Reload the page to see changes; after editing a diagram, run `mise run diagrams`. |
| `mise run diagrams` | Renders `spec/diagrams/*.mmd` to SVG. |
| `mise run update` | Refreshes Bikeshed's cross-reference and bibliography data. |
| `mise run clean` | Removes `dist/` and rendered diagrams. |

## Experiments

[Seventeen experiments (00–16)](experiments/README.md) test the costly assumptions behind the design. Experiment 00's first run is scored; the rest have draft contracts and unscored runs, and no result is accepted. Their findings and the spec changes they support are summarized in the experiments README and absorbed into drafts 0.13 to 0.17.

```sh
mise run experiments-list      # show planned versus implemented experiments
mise run experiments-validate  # validate briefings and test the common runner
mise run experiments           # build/check/run implementations; report skips
mise exec -- make -C experiments run ONLY=01-canonical-codecs REQUIRE_IMPLEMENTED=1
```

Future experiments can use any language behind a Makefile. The runner resolves
each experiment's mise environment and stops on failure. Briefing-only entries
are explicitly skipped; strict mode rejects them. See the
[implementation and evidence contract](experiments/README.md) before adding code.

## Layout

| Path | Contents |
| --- | --- |
| `spec/index.bs` | The specification source. |
| `jvm/`, `bazel/rote.bzl` | JVM index producer, consumer and Bazel rule for a release attachment. |
| `pilot/` | A Java release built and indexed by the integration test. |
| `integrations/` | End-to-end test of publishing, fetching and querying a Maven index attachment. |
| `spec/biblio.json` | References that Bikeshed's bibliography does not already know. Cite as `[[KEY]]`; RFCs resolve on their own (`[[RFC9110]]`). |
| `spec/diagrams/*.mmd` | Mermaid diagram sources. The first `%%` comment is the diagram's accessible label; use a descriptive sentence. |
| `spec/theme.include` | The specification style sheet: Elide's design tokens ([elide-dev/components](https://github.com/elide-dev/components), `packages/tokens`) mapped onto Bikeshed's palette, plus the figure, table, and requirement components below. Light and dark follow the reader's system setting (`?theme=light` or `?theme=dark` overrides it for testing). Text uses the system font; code uses JetBrains Mono from Google Fonts. |
| `spec/copyright.include` | Copyright line in the page header (Elide Technologies, Inc.); replaces Bikeshed's default CC0 text. |
| `tools/diagrams.ts` | Renders the diagrams, run by Elide. No browser needed. `elide run tools/diagrams.ts name` renders one. |
| `experiments/` | Numbered experiments with briefings and implementations, common Makefile, and execution/evidence contract. |
| `tools/experiments.py` | Shared dispatcher; `tools/test_experiments.py` verifies its behavior using temporary fixtures. |
| `mise.toml`, `mise.lock` | Tool versions, their checksums, and the tasks above. |
| `pyproject.toml`, `uv.lock` | The pinned Bikeshed and its Python dependencies. |
| `package.json`, `aube-lock.yaml` | The npm package used by `tools/`, installed by Elide. |

## Writing conventions

- One sentence per line in `spec/index.bs`, so diffs stay readable.
- Give every heading an explicit ID: `## Heading ## {#section-heading}`.
- Define a term once with `<dfn export>Term</dfn>` and link it with `[=Term=]`.
- Preserve numbered requirements and their stable `req-` anchors when editing.
- Record an open question with `Issue: ...` or `<p class="issue" id="issue-...">`; Bikeshed collects them in an index at the end.
- Mark rationale inside a requirement as `<span class="rationale">...</span>`; the style sheet labels it.

## Figures and visual components

Figures are informative unless a requirement refers to them. The style sheet
numbers figures and tables; do not number captions by hand.

- **Mermaid diagram.** Create `spec/diagrams/name.mmd` (flowchart, state, or sequence diagram) and include the rendered SVG:

  ```html
  <figure class="diagram" id="fig-name">
    <div class="diagram-canvas" tabindex="0" role="region" aria-label="Descriptive diagram name">
      <pre class="include-raw">
      path: diagrams/name.svg
      </pre>
    </div>
    <ul class="legend"><li><span class="chip ok">accepted</span></li></ul>
    <figcaption>Explain what the diagram establishes.</figcaption>
  </figure>
  ```

  Do not put colors in a diagram source. Tag flowchart and state nodes with a
  semantic class instead (`A[Reject]:::no`); `tools/diagrams.ts` defines them
  and the style sheet colors them in both themes. Add a legend for the classes
  a figure uses.

  | Class | Meaning |
  | --- | --- |
  | `ok` | accepted, verified, or published |
  | `no` | rejected, refused, or withdrawn |
  | `sig` | signed record or signing authority |
  | `priv` | private to a realm |
  | `ext` | untrusted or external input |
  | `opt` | optional or derived |

- **Field or byte layout.** `<figure class="wire">` holding one or more
  `<div class="wire-row">` of `<span class="wire-field" style="--w:2" data-off="0"><b>name</b><i>type</i></span>`.
  `--w` is the relative width; `data-off` an optional offset label; add class
  `key` to tint a field or `fixed` to hatch a reserved one.
- **Ordered stages.** `<figure class="stages"><ol><li><b>Stage</b><span>REQ-1</span></li>...</ol>`.
  Class `gate` marks a stage that can end the run; `opt` an optional stage.
- **Verdict matrix.** Add class `matrix` to a `table.data`; cells take class
  `yes`, `no`, `cond` (with the condition as text), or `na`.
- **Definitions.** `<pre class="formula">` for identities and derivations
  stated as equations or input sets.
- **Chips.** `<span class="chip ok">active</span>` names a state inline;
  variants `ok`, `no`, `warn`, `ext`, `sig`, `priv`, `opt`.
- Wrap every table in `<div class="table-scroll" role="region" aria-label="..." tabindex="0">`
  so wide tables scroll inside the column.

## Publishing

`.github/workflows/spec.yml` builds every push and pull request, and deploys
`main` to GitHub Pages at <https://elide-dev.github.io/rote/>. The repository is
private; its Pages site is currently public. Pull request builds attach the
rendered spec to the run as the `github-pages` artifact.

## Upgrading tools

- Bikeshed: change the version in `pyproject.toml`, then `uv lock`.
- uv or Elide: change the version in `mise.toml`, then
  `mise lock --platform linux-x64,linux-arm64,macos-arm64`.
- Diagram renderer: change the version in `package.json`, then `mise run install`.

## Bazel execution

Bazelisk selects [Banda Preview 11](https://github.com/elide-dev/banda/releases/tag/v9.4.0-trufflestar.11) for Bazel 9.4.0. Run `bazel --version` to check the selection.

Builds run locally by default. For authenticated builds, add both headers to the ignored `user.bazelrc`.

```text
build:buildbuddy --remote_header=x-buildbuddy-api-key=<key>
build:buildbuddy --bes_header=x-buildbuddy-api-key=<key>
```

Use `--config=buildbuddy` for the remote cache or, from a Linux x86-64 client, `--config=remote` for execution via `rbe.elide.dev`. Main-branch CI uses remote execution when the BuildBuddy key is available. Fork builds need no key.
