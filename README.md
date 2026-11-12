# Rote

Rote is a distributed software indexing system: publish immutable semantic
facts about code once, compose them under exact dependency bindings and
context, and retrieve only the verified information a tool needs.

This repository holds the Rote specification, written in
[Bikeshed](https://speced.github.io/bikeshed/). The current draft is seeded
from the [conceptual architecture briefing 0.3](https://gist.github.com/sgammon/4dbb33f2484055e8f7a52e75e6f1d7e3).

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
| `mise run check` | Strictest build (warnings and lints are errors), writes nothing. CI runs this. |
| `mise run dev` | `watch` and `serve` together. Reload the page to see changes; after editing a diagram, run `mise run diagrams`. |
| `mise run diagrams` | Renders `spec/diagrams/*.mmd` to SVG. |
| `mise run update` | Refreshes Bikeshed's cross-reference and bibliography data. |
| `mise run clean` | Removes `dist/` and rendered diagrams. |

## Layout

| Path | Contents |
| --- | --- |
| `spec/index.bs` | The specification source. |
| `spec/biblio.json` | References that Bikeshed's bibliography does not already know. Cite as `[[KEY]]`; RFCs resolve on their own (`[[RFC9110]]`). |
| `spec/diagrams/*.mmd` | Mermaid diagram sources. The first `%%` comment is the diagram's accessible label. |
| `spec/copyright.include` | Copyright line in the page header (Elide Technologies, Inc.); replaces Bikeshed's default CC0 text. |
| `tools/diagrams.ts` | Renders the diagrams, run by Elide. No browser needed. |
| `mise.toml`, `mise.lock` | Tool versions, their checksums, and the tasks above. |
| `pyproject.toml`, `uv.lock` | The pinned Bikeshed and its Python dependencies. |
| `package.json`, `aube-lock.yaml` | The npm package used by `tools/`, installed by Elide. |

## Writing conventions

- One sentence per line in `spec/index.bs`, so diffs stay readable.
- Give every heading an explicit ID: `## Heading ## {#section-heading}`.
- Define a term once with `<dfn export>Term</dfn>` and link it with `[=Term=]`.
- Record an open question with `Issue: ...` or `<p class="issue" id="issue-...">`; Bikeshed collects them in an index at the end.
- To add a diagram, create `spec/diagrams/name.mmd` and include it:

  ```html
  <figure class="diagram" id="fig-name">
    <pre class="include-raw">
    path: diagrams/name.svg
    </pre>
    <figcaption>Caption.</figcaption>
  </figure>
  ```

## Publishing

`.github/workflows/spec.yml` builds every push and pull request, and deploys
`main` to GitHub Pages at <https://rote.elide.dev/>. The site is private:
only people with read access to this repository can view it, after signing in
with GitHub. Pull request builds attach the rendered spec to the run as the
`github-pages` artifact.

## Upgrading tools

- Bikeshed: change the version in `pyproject.toml`, then `uv lock`.
- uv or Elide: change the version in `mise.toml`, then
  `mise lock --platform linux-x64,linux-arm64,macos-arm64`.
- Diagram renderer: change the version in `package.json`, then `mise run install`.
