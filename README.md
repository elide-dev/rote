# Rote

Rote is a distributed software indexing system: publish immutable semantic
facts about code once, compose them under exact dependency bindings and
context, and retrieve only the verified information a tool needs.

This repository holds the Rote specification, written in
[Bikeshed](https://speced.github.io/bikeshed/). Draft 0.11 extends
[specification 0.10](https://github.com/elide-dev/rote/blob/5c132861eaa8293c67fb9be8bbe6f64de98f367f/spec/index.bs)
with explicit canonical rules for extended Bebop types, fixed NaN patterns,
schema-level UTC instants, and independent conformance evidence.
It preserves the pinned upstream indexed-message layout, including 16-byte
timestamps with semantic offsets. Supported type subsets remain explicit.
The bounded launch profile, staged formal assurance, and experiments that test
whether added complexity earns its cost remain in place.
The [format comparison](https://elide-dev.github.io/rote/#format-tradeoffs) explains the
storage, query, and interchange tradeoffs behind these choices.
It is a design proposal, with no implementation, benchmark, conformance, or
registration claim.

## Revision history

- **0.11:** [Current specification](spec/index.bs), defining extended primitive semantics, schema refinements, and shared conformance evidence within the upstream Bebop wire layout.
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

[Ten numbered experiment briefings](experiments/README.md) cover useful coverage,
codec choice, storage layout, normalization, invalidation, trust operations,
query execution, search, compatibility, and the complete pilot. **The experiment
directories contain briefings only; no experiments or measurements exist yet.**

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
| `spec/biblio.json` | References that Bikeshed's bibliography does not already know. Cite as `[[KEY]]`; RFCs resolve on their own (`[[RFC9110]]`). |
| `spec/diagrams/*.mmd` | Mermaid diagram sources. The first `%%` comment is the diagram's accessible label; use a descriptive sentence. |
| `spec/copyright.include` | Copyright line in the page header (Elide Technologies, Inc.); replaces Bikeshed's default CC0 text. |
| `tools/diagrams.ts` | Renders the diagrams, run by Elide. No browser needed. |
| `experiments/` | Numbered briefing-only experiments, common Makefile, and execution/evidence contract. |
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
- To add a diagram, create `spec/diagrams/name.mmd` and include it:

  ```html
  <figure class="diagram" id="fig-name">
    <div class="diagram-canvas" tabindex="0" role="region" aria-label="Descriptive diagram name">
      <pre class="include-raw">
      path: diagrams/name.svg
      </pre>
    </div>
    <figcaption>Explain what the diagram establishes.</figcaption>
  </figure>
  ```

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
