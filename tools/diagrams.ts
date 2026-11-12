// Renders spec/diagrams/*.mmd (Mermaid) to SVG files beside their sources, so
// the spec can inline them with <pre class=include-raw>. No browser involved.
//
//   elide run tools/diagrams.ts        (or: mise run diagrams)
//
// The first `%% ` comment line of a diagram becomes its accessible label.
// Colors are left as CSS variables (--diagram-bg / --diagram-fg), which
// spec/index.bs maps onto Bikeshed's light and dark palettes.

import { readdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { renderMermaidSVG } from 'beautiful-mermaid'

const dir = 'spec/diagrams'

const escapeAttr = (s: string) =>
  s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')

function render(source: string, namespace: string): string {
  const label = source.match(/^%%\s*(.+)$/m)?.[1]?.trim()

  let svg = renderMermaidSVG(source, {
    bg: 'var(--diagram-bg)',
    fg: 'var(--diagram-fg)',
    transparent: true,
  })

  // The renderer pulls a web font and names it on every <text>; use the
  // spec's own font instead, and fetch nothing at view time.
  svg = svg
    .replace(/^\s*@import url\([^)]*\);\n/m, '')
    .replace(/text \{ font-family:[^}]*\}/, 'svg text { font-family: inherit; }')

  if (svg.includes('@import') || svg.includes('fonts.googleapis.com')) {
    throw new Error('renderer output changed: web font import was not removed')
  }

  // Each figure is inlined into one HTML document. Scope renderer IDs and
  // their references so markers in different diagrams cannot collide.
  const ids = new Map(
    [...svg.matchAll(/\bid="([^"]+)"/g)].map((match) => [match[1], `${namespace}-${match[1]}`]),
  )
  svg = svg
    .replace(/\bid="([^"]+)"/g, (_, id) => `id="${ids.get(id)}"`)
    .replace(/url\(#([^)]+)\)/g, (ref, id) => ids.has(id) ? `url(#${ids.get(id)})` : ref)
    .replace(/\b(href|xlink:href)="#([^"]+)"/g, (ref, attr, id) =>
      ids.has(id) ? `${attr}="#${ids.get(id)}"` : ref)

  const a11y = label ? ` role="img" aria-label="${escapeAttr(label)}"` : ''
  return svg.replace(/^<svg /, `<svg${a11y} `).trimEnd() + '\n'
}

const sources = (await readdir(dir)).filter((f) => f.endsWith('.mmd')).sort()
let failed = false

for (const file of sources) {
  const out = file.replace(/\.mmd$/, '.svg')
  try {
    await writeFile(join(dir, out), render(await readFile(join(dir, file), 'utf8'), file.slice(0, -4)))
    console.log(`${dir}/${file} -> ${out}`)
  } catch (err) {
    failed = true
    console.error(`${dir}/${file}: ${err instanceof Error ? err.message : err}`)
  }
}

if (failed) process.exit(1)
