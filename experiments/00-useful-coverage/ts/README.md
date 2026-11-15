# 00 — Useful coverage: TypeScript/JavaScript (npm) ecosystem

Implements [../BRIEFING.md](../BRIEFING.md) for a second ecosystem: **npm**
packages consumed by TypeScript and JavaScript projects. The Rust/Cargo
implementation is one directory up. This directory owns its own toolchain
pins, corpus, contract, build state and results. It imports `rote00` read-only
for the shared answer semantics, verdict and fact encoding.

```sh
mise trust && mise install                 # from this directory: node 24.22.1, uv
make build    # verify node/npm, npm ci the pinned compilers, fetch + admit the corpus
make check    # unit tests + the extractor over a hand-written fixture
make run      # cold extraction of every configuration, facts, analysis
```

`build` needs network access to `raw.githubusercontent.com` (pinned corpus
manifests) and `registry.npmjs.org` (tarballs, and the compilers through
`npm ci`). `mise install` also downloads Node from `nodejs.org` once. `run` is
offline. A full `run` takes about 7 minutes on an 18-core M5 Max, mostly
single-threaded: about 35 s of extraction, 2 minutes of fact compression and
4 minutes of analysis. `build/` takes about 400 MB.

**Status: draft contract, unscored runs.** [`config/evaluation-v1.toml`](config/evaluation-v1.toml)
copies the Rust contract's thresholds verbatim and has not been frozen.

## Credentials and environment

Every tool runs with an allowlisted environment ([`rotets/toolenv.py`](rotets/toolenv.py)),
mirroring `rote00/fetch.py`. Only these pass through: `PATH`, `USER`,
`LOGNAME`, `SHELL`, `TMPDIR`, `TERM`, `LANG`, `LC_*`, the proxy variables,
`SSL_CERT_*` and `NODE_EXTRA_CA_CERTS`. `NODE_OPTIONS`, `npm_config_*`, tokens
and everything else are withheld.

`HOME` is `build/home`. npm's user config is [`npmrc`](npmrc), which names the
public registry and nothing else. Its global config is an empty file. The
caller's `~/.npmrc` is never read. Tarballs are fetched by the harness itself,
unauthenticated. No lifecycle scripts run (`--ignore-scripts`; corpus
packages are unpacked directly).

## What is compared

| | Local baseline (per project configuration) | Exact-context reuse |
| --- | --- | --- |
| Declaration + docs | TypeScript compiler API: one program over the dependency closure; declarations, JSDoc, spans, declaration text and resolved links per unit | facts for the same unit key, produced by another project |
| Exported-name prefix | same program: `checker.getExportsOfModule` over every entry point, plus ambient modules and globals | same |
| References | same program: `checker.getSymbolAtLocation` over every identifier in the unit's files | same |

The store is simulated leave-one-project-out, as in Rust. A project's queries
reuse only facts that other projects produced.

### The baseline program ([`tools/extract.cjs`](tools/extract.cjs))

The extractor does three things:

1. **Plan.** `ts.preProcessFile` plus module and type-reference resolution
   discover every package whose declarations load. Nothing is parsed or
   checked. This is timed as the client's planning cost.
2. **Build the program.** Synthetic importer files exist in memory only. They
   import every public entry point of every loaded package: each non-pattern
   `exports` subpath, or `.` when there is no `exports` map. Each importer
   sits at the package's own place in the install tree, so a bare specifier
   resolves to that exact instance. Under node16/nodenext both resolution
   modes are used (`.mts` import and `.cts` require); otherwise only import.
   Parse is timed per file, and bind per file (`ts.bindSourceFile`, which is
   idempotent) before the checker is created.
3. **Extract facts** per unit with the checker, timed per unit.

The host refuses every path outside the install tree and the compiler's lib
directory. Without that, resolution would walk up into ancestor `node_modules`
directories, and the repository root has one.

A unit's facts cover only the files reachable from its own entry points
through its own files. A file loaded only because another package deep-imports
it is excluded and counted. Otherwise a unit's facts would depend on who
imports it, and that is not in its key.

### Facts (rote00's format, [`rotets/facts.py`](rotets/facts.py))

`<key>.json.zst` holds `declarations`, `exports`, `unresolved_exports` and
`references`, encoded with `rote00.facts.canonical_bytes`:

- **Declarations** are keyed `<file>::<qualified name>|<kind>`. Each carries
  normalized spans, the declaration text with whitespace collapsed (for
  classes, interfaces, enums and namespaces, the header only; members are
  their own facts), raw JSDoc, the `@deprecated` text, modifiers, and links:
  the checker-resolved targets of the names in the signature.
- **Exports** are keyed `<specifier>::<name>|<kind>`. When the import and
  require modes resolve to different files, the specifier is suffixed
  `[import]` or `[require]`. Namespaces are walked 4 levels deep. Ambient
  modules (`"fs"::readFile`) and script globals (`global::Buffer`) are
  included.
- **References** record file, line, column, length and target. A target is
  `<key>|<file>::<name>`, `<key>|src:<file>#<lines>` (locals),
  `toolchain|<lib file>::<name>` or `other|unresolved:<name>`. A merged symbol
  joins its sorted targets with ` & `.
- **Signatures are source text, not checker-printed types.** TypeScript 5.x
  and 6.x order union members by internal type id, which depends on checking
  order. Printed types would differ between equal contexts.

`units.json` uses rote00's row shape. These changes are additive:

- `tool` is `tsc` for the program role (parse and bind of the package's
  files; rote00's `rustc`) or `tsdoc` for fact extraction (rote00's
  `rustdoc`). Both rows carry the unit key.
- New row fields: `skey`, `component_size`, `ambient`, `direct`,
  `direct_names`, `entries`, `untyped_imports`, `deep_import_only_files`,
  `planned`, `parse_cpu_s`/`bind_cpu_s` (tsc), and `package.admission` and
  `package.path`.
- New top-level fields: `env`, `env_material`, `semantic_options`,
  `lib_files`, `plan`, `program` and `install`.
- `crate` is the package name. `target` summarizes the compiler and
  resolution.

`rotets/analyze.py` reuses rote00's `answer`, `is_refused`, `pct`, `median`
and `verdict` unchanged. For references it pre-filters each unit's
occurrences by target (an index), which leaves answers unchanged.

## Exact context (`npm-context-v1`, [`rotets/keys.py`](rotets/keys.py))

A unit is one installed package instance whose declarations the program
loads. Its key is the digest of:

- **Package identity:** name, version, lockfile integrity and admission kind.
  An npm package ships prebuilt `.d.ts` files, so there is no compilation
  context beyond what follows.
- **Compiler version.** The parser, resolution rules (`typesVersions`,
  `exports` conditions), lib contents and defaults all change with it.
- **Semantic compiler options**, as the compiler resolved them: enums become
  numbers, `lib` becomes file names, paths become `$ROOT`. Options that only
  affect emit, output or diagnostics are dropped (`NON_SEMANTIC`). Every other
  option is kept, including unknown ones, so unknowns split and never merge.
  `moduleResolution`, `module`, `customConditions`, `types`, `typeRoots`,
  `baseUrl`, `paths`, `strict*`, `exactOptionalPropertyTypes`, `target`/`lib`,
  `esModuleInterop` and `allowJs` all stay in the key.
- **Extern keys, recursively:** the structural keys of every unit its files
  resolve an import, module augmentation, `/// <reference types>` or
  `/// <reference path>` to, labeled by specifier. This captures which
  `@types` and peer dependencies resolved, which instance of a duplicated
  package, and the resolution mode. A dependency cycle is keyed as one
  strongly connected component.
- **The global environment:** lib files, plus the structural keys of every
  unit that declares globals (script `.d.ts`), uses `declare global`, augments
  a module, or declares a UMD global. In TypeScript all files of a program
  share one global scope, so any such unit can change what a name in any
  other unit resolves to.

Install paths never enter a key.

**Admission** requires two things. The entry must resolve to a
`registry.npmjs.org` tarball. Its bytes must match the lockfile's SRI
integrity (the strongest listed hash). The harness checks both before
unpacking. Workspace links, git/file/other-registry sources and bundled
dependencies (they have no integrity of their own) are refused.

The consumer's code is private and never fetched. Only `package.json`,
`package-lock.json` and `tsconfig.json` are read, at a pinned commit, each
checked by sha256.

**JavaScript packages without types** are refused as an unsupported facet,
not inferred. With `maxNodeModuleJsDepth` at its default of 0, the
consumer's compiler sees `any`, so local extraction has nothing either. A
direct dependency with no declarations is counted as a refused unit. It is
excluded from the prefix scope, because the baseline cannot answer for it
either. Untyped transitive dependencies never enter the program. Inferring
declarations with `allowJs` and checking JS would be a different context and
is a separate candidate (unmeasured).

## Corpus ([`corpus/projects-v1.toml`](corpus/projects-v1.toml))

The corpus has 10 public projects at pinned commits with committed npm v2/v3
lockfiles. It mixes TypeScript-first apps and libraries (actions/checkout,
setup-node, cache, upload-artifact, probot, octokit.js, ioredis,
class-validator) with JavaScript packages (winston ships its own `.d.ts`;
node-red is a JS app with many untyped and DefinitelyTyped dependencies).

The selection policy is in the file. It is not a popularity claim.

**Roots:** dependencies, optionalDependencies and peerDependencies, plus
`@types/*` devDependencies. **Selected closure:** what those roots reach in the
lockfile. That is 16–413 packages per project, out of 180–1063 in the lock.

There are 3 configurations per project, 30 in all:

- `repo` transcribes the project's tsconfig, with the pinned compiler of the
  project's locked TypeScript major.
- The other two each change one thing: the compiler (5.9.3 ↔ 6.0.3), the
  resolution (NodeNext ↔ Bundler, node10 → NodeNext), or strictness
  (class-validator `loose`).
- node-red has no tsconfig. Its three configurations stand for a JS
  consumer's checker (`allowJs`/`checkJs`).

pnpm and yarn lockfiles are out of scope for corpus-v1. pnpm's isolated
layout changes which instance resolves, which is a context input.

## Accounting

All CPU figures come from `process.cpuUsage()` inside the extractor:

- **Baseline:**
  - program creation (parse + resolution);
  - bind of every file;
  - checker initialization;
  - fact extraction of every dependency unit: declarations and exports for
    declaration and prefix queries, the reference walk for references.
- **With reuse:**
  - *Context establishment:* the planner's resolution walk and key
    computation (re-measured in analysis). npm has no build scripts.
  - *Fallback for uncovered units:* parse and bind of their closure (their
    files, their transitive externs, every global-environment unit and its
    externs, and the lib files), resolution overhead in proportion to that
    parse work, checker initialization, and their extraction.
- **Install** (download and unpack) is needed on both sides. It is reported
  but not charged, like `cargo fetch` in Rust.

The checker is lazy. Work done for one unit is cached for later units, so
per-unit extraction CPU depends on extraction order (install-path order).
Run totals are unaffected.

## First run (2026-11-15, unscored, untracked tree on `6c70dce`; results/20261115T234025Z-6c70dce6)

| Check (threshold) | exact | partial | projection | combined |
| --- | ---: | ---: | ---: | ---: |
| unit coverage (≥ 0.5) | 0.000 | 0.000 | 0.000 | 0.000 |
| declaration / prefix / references query coverage | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| avoided extraction (≥ 0.4) | −0.114 | −0.114 | −0.113 | −0.113 |
| context establishment (≤ 0.5) | 0.130 | 0.130 | 0.130 | 0.130 |
| answer mismatches + key conflicts (0) | 0 | 0 | 0 | 0 |

Latency, transfer and failed-run checks pass: warm p95 0.66 ms, cold p95 106
ms, 0 failed configurations.

- **Correctness holds:** 0 equal-key conflicts, 0 reused-versus-local
  mismatches, 0 answer mismatches over 24,000 sampled queries.
- **Exact-context reuse covers nothing.** 854 units, 199 package identities,
  827 exact keys and 825 distinct fact sets. No key occurs in more than one
  project. 46 identities occur in several projects.
  - **Global environment.** Every project locks a different `@types/node`
    (eight versions across ten projects), and `@types/node` declares globals.
    The environment therefore differs per project and enters every key.
  - **Compiler and options.** Only 3 of the 25 distinct compiler-and-option
    contexts occur in more than one project (the GitHub Actions repos). Even
    those never share a key, because of `@types/node`.
- **The baseline is cheap.** The median configuration costs 1.4 s of CPU
  (max 2.3 s). Context establishment is about 13% of that. Reuse that covers
  nothing is therefore a net loss (−11%).
- **Projection (`observed-env-v1`)** keeps only the environment units a unit's
  facts resolve into, plus its unresolved names. It is sound on this corpus:
  827 exact keys map to 796 projected keys, with 0 conflicts. 428 of 827
  units resolve into no environment unit. Only 19 projected keys recur across
  projects, and the median run still covers 0. What still splits keys is the
  compiler-and-option context and transitive extern versions. Projection
  coverage is also an upper bound: the client-side variant selection is
  unmeasured.
- **Partial answers** are correct but serve nothing, because nothing is
  covered.
- **Published build-script outputs** are not applicable: npm needs no step
  before declarations can be read.

Recommendation from the evidence (not adopted): **narrow/redesign** for npm
exact context. Two narrowings follow from the data:

1. a declaration-facts projection that drops the options which provably cannot
   change `.d.ts` facts (most of `target`, `esModuleInterop`,
   `noImplicitAny`, ...), with soundness measured as above;
2. treating `@types/node` (and other global-only packages) as a pinned
   "platform" whose version is a context axis that consumers align on, the
   way Rust aligns on a toolchain.

Neither is measured yet.

## Findings recorded while building the harness

- **scip-typescript 0.6.2 indexes only the tsconfig's own files.** Dependency
  symbols appear only as `npm <name> <version> <file>/<symbol>` monikers,
  with no integrity or context. Listing dependency `.d.ts` files in `files`
  makes it index them, but monikers stay name@version. It also skips files
  over 1 MB by default. It was rejected as the references baseline. The
  checker-based walk resolves the same symbols and names exact keys.
- **TypeScript 7 (`typescript@7.0.2`, now `latest`) is the native Go
  compiler.** Its JS API is only `typescript/unstable/*`. The baseline pins
  5.9.3 and 6.0.3, so contexts that use TS 7 are unmeasured, although real
  projects use it already (axios locks `^7.0.2`).
- **TS 6.0.3 loads fewer units under the same options.** With `types` unset,
  `@types` packages that nothing imports were not loaded: checkout lost 6
  `@types/*` units, class-validator 6, cache 6, upload-artifact 6. 5.9.3
  includes every top-level `@types` package automatically. A compiler upgrade
  changes the global environment, and the key captures it.
- **The global scope is shared.** 146 environment-contributor reasons recorded across
  the 30 runs (57 script declaration files, 42 `declare global`, 26 UMD
  globals, 21 module augmentations). `@octokit/plugin-retry` augments
  `@octokit/core/types`, so `@octokit/core`'s facts name plugin-retry. This is
  why the environment is in the key.
- **Module resolution walks ancestor directories.** The repository root has a
  `node_modules`. The host confines resolution to the install tree and the
  lib directory.
- **Union member order depends on checking order** in TS 5.x/6.x, so facts use
  declaration source text, not printed types.
- **The planner (no full parse) missed 2 packages in every node-red
  configuration** (`dom-serializer`, `domutils`): 6 misses in total. The
  program found them, and keys use the program's graph.
- **Other counts** (summed over the 30 runs):
  - 108 untyped direct dependencies refused (31 per node-red configuration,
    5 per winston configuration);
  - 45 untyped imports inside typed units (those imports become `any`);
  - 79 unresolved exports;
  - 12 `exports` subpath patterns not enumerated;
  - 1 deep-import-only file excluded;
  - 60 units in dependency cycles (keyed by component);
  - 143 bundled packages in node-red (from `npm`) refused at admission, none
    in the type closure.
- **No selected package declares install scripts** (`hasInstallScript`), so
  nothing needed `--ignore-scripts` lifted.

## Unmeasured

- TS 7 contexts.
- `allowJs` inference for untyped packages.
- JavaScript implementation files of typed packages: they are not part of the
  type program, so references inside them are not recorded.
- `exports` patterns (`./*`).
- pnpm and yarn layouts.
- Browser and custom conditions (`customConditions`).
- The projection's client-side variant selection.
- A larger corpus.

## Layout

```
mise.toml, npmrc            pinned node 24.22.1 (npm 11.19.1) + uv; public-registry npm config
config/evaluation-v1.toml   draft contract (Rust v1 thresholds) ⇒ unscored report
corpus/projects-v1.toml     10 projects × 3 configurations, pinned commits + sha256
tools/                      package.json + package-lock.json (typescript 5.9.3 / 6.0.3,
                            scip-typescript 0.6.2 for the recorded probe), extract.cjs
rotets/                     harness (stdlib Python; imports rote00 read-only)
tests/                      `make check` (tests/fixture is a hand-written install tree)
build/                      ignored: inputs, downloads, projects, runs, facts, home
results/<utc>-<commit>/     ignored: summary.json + report.md (v1 + v2 candidates)
```
