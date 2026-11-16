// Experiment 00 (npm): local baseline extraction for one project configuration.
//
//   node extract.cjs <request.json>
//
// The request names the install tree, the pinned compiler, compilerOptions,
// the installed packages and the consumer's direct dependencies. This program:
//   1. plans: discovers every package whose declarations the program loads
//      (ts.preProcessFile + module/type-reference resolution, no full parse),
//      timed as the client's context-establishment work;
//   2. builds one program over the dependency closure: synthetic importer
//      files (never written to disk) import every public entry point of every
//      loaded package, from the package's own position in the install tree,
//      in each resolution mode the configuration has; parse and bind are
//      timed per file;
//   3. extracts, per package instance (unit), declarations, exports and
//      references with the checker, timed per unit.
// Facts name other units by install path (@@rote-unit:node_modules/...@@); the Python
// side replaces those with context keys. The host refuses every path outside
// the install tree and the compiler's lib directory, so resolution never sees
// ancestor node_modules directories.
"use strict";

const fs = require("fs");
const path = require("path");

const req = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const ts = require(path.join(req.tools, "node_modules", `typescript-${req.typescript}`));
const ROOT = req.root;

function cpu() {
  const u = process.cpuUsage();
  return (u.user + u.system) / 1e6;
}

// ------------------------------------------------------------------ options

const conv = ts.convertCompilerOptionsFromJson(req.options, ROOT);
if (conv.errors.length) {
  const msgs = conv.errors.map((d) => ts.flattenDiagnosticMessageText(d.messageText, "\n"));
  throw new Error("invalid compilerOptions: " + msgs.join("; "));
}
const options = Object.assign({}, conv.options, { noEmit: true });
const LIB_DIR = path.dirname(ts.getDefaultLibFilePath(options));
const MR = ts.getEmitModuleResolutionKind(options);
const TWO_MODES = MR === ts.ModuleResolutionKind.Node16 || MR === ts.ModuleResolutionKind.NodeNext;
const MODES = TWO_MODES
  ? [{ mode: "import", ext: ".mts", kind: ts.ModuleKind.ESNext },
     { mode: "require", ext: ".cts", kind: ts.ModuleKind.CommonJS }]
  : [{ mode: "import", ext: ".ts", kind: undefined }];
const TYPED_EXT = new Set([".d.ts", ".d.mts", ".d.cts", ".ts", ".tsx", ".mts", ".cts"]);
if (options.resolveJsonModule) TYPED_EXT.add(".json");
if (options.allowJs && (options.maxNodeModuleJsDepth || 0) > 0) {
  for (const e of [".js", ".jsx", ".mjs", ".cjs"]) TYPED_EXT.add(e);
}

// ------------------------------------------------------------------ packages

const PKGS = new Map(); // install path -> package record
for (const p of req.packages) PKGS.set(p.path, p);

function rel(f) {
  return path.relative(ROOT, f).split(path.sep).join("/");
}

function ownerOf(fileName) {
  // Install path of the package containing `fileName`, or null.
  const r = rel(fileName);
  const idx = r.lastIndexOf("node_modules/");
  if (idx < 0) return null;
  const rest = r.slice(idx + "node_modules/".length).split("/");
  const n = rest[0].startsWith("@") ? 2 : 1;
  const p = r.slice(0, idx) + "node_modules/" + rest.slice(0, n).join("/");
  return PKGS.has(p) ? p : null;
}

function inPackage(fileName, pkgPath) {
  return rel(fileName).slice(pkgPath.length + 1);
}

function isLib(fileName) {
  return fileName.startsWith(LIB_DIR + path.sep);
}

function parentDir(pkgPath) {
  const idx = pkgPath.lastIndexOf("node_modules/");
  return pkgPath.slice(0, idx).replace(/\/$/, "");
}

function entrySubpaths(pkgPath) {
  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(path.join(ROOT, pkgPath, "package.json"), "utf8"));
  } catch (e) {
    return { subpaths: ["."], patterns: 0 };
  }
  const ex = manifest.exports;
  if (ex === undefined || ex === null || typeof ex === "string" || Array.isArray(ex)) {
    return { subpaths: ["."], patterns: 0 };
  }
  const keys = Object.keys(ex);
  if (!keys.some((k) => k.startsWith("."))) return { subpaths: ["."], patterns: 0 };
  const subs = [];
  let patterns = 0;
  for (const k of keys.sort()) {
    if (k.includes("*")) { patterns++; continue; }
    if (k === "./package.json" || k.endsWith("/")) continue;
    if (ex[k] === null) continue;
    subs.push(k);
  }
  return { subpaths: subs, patterns };
}

function specOf(pkg, subpath) {
  return subpath === "." ? pkg.name : pkg.name + subpath.slice(1);
}

// ------------------------------------------------------------------ host

const VIRTUAL = new Map(); // absolute path -> text
const inside = (p) => p === ROOT || p.startsWith(ROOT + path.sep) || p === LIB_DIR ||
  p.startsWith(LIB_DIR + path.sep);

function makeHost(parseCpu) {
  const base = ts.createCompilerHost(options, true);
  const host = Object.assign({}, base);
  host.getCurrentDirectory = () => ROOT;
  host.fileExists = (f) => VIRTUAL.has(f) || (inside(f) && base.fileExists(f));
  host.directoryExists = (d) => inside(d) && (base.directoryExists ? base.directoryExists(d) : true);
  host.readFile = (f) => (VIRTUAL.has(f) ? VIRTUAL.get(f) : inside(f) ? base.readFile(f) : undefined);
  host.getDirectories = (d) => (inside(d) && base.getDirectories ? base.getDirectories(d) : []);
  host.realpath = (f) => f; // the install tree has no symlinks
  host.getSourceFile = (f, langOrOpts, onError, shouldCreate) => {
    if (VIRTUAL.has(f)) return ts.createSourceFile(f, VIRTUAL.get(f), langOrOpts, true);
    if (!inside(f)) return undefined;
    const t0 = cpu();
    const sf = base.getSourceFile(f, langOrOpts, onError, shouldCreate);
    if (parseCpu) parseCpu.set(f, (parseCpu.get(f) || 0) + cpu() - t0);
    return sf;
  };
  return host;
}

// ------------------------------------------------------------------ entries

const ENTRY = new Map(); // install path -> {subpaths, patterns}
function importerPath(parent, m) {
  return path.join(ROOT, parent, "__rote_entry__" + m.ext);
}

function writeImporters(unitPaths) {
  VIRTUAL.clear();
  const byImporter = new Map();
  for (const p of [...unitPaths].sort()) {
    if (!ENTRY.has(p)) ENTRY.set(p, entrySubpaths(p));
    const pkg = PKGS.get(p);
    for (const m of MODES) {
      const imp = importerPath(parentDir(p), m);
      if (!byImporter.has(imp)) byImporter.set(imp, []);
      for (const sub of ENTRY.get(p).subpaths) byImporter.get(imp).push(specOf(pkg, sub));
    }
  }
  for (const [imp, specs] of byImporter) {
    const cts = imp.endsWith(".cts");
    const lines = [...new Set(specs)].map((s, i) =>
      cts ? `import e${i} = require(${JSON.stringify(s)});`
          : `import type * as e${i} from ${JSON.stringify(s)};`);
    VIRTUAL.set(imp, lines.join("\n") + "\nexport {};\n");
  }
  return [...byImporter.keys()].sort();
}

// ------------------------------------------------------------------ planner

function plan() {
  // The client's view: which packages' declarations load, and how files
  // resolve, without parsing or checking anything.
  const host = makeHost(null);
  const cache = ts.createModuleResolutionCache(ROOT, (x) => x, options);
  const tcache = ts.createTypeReferenceDirectiveResolutionCache(ROOT, (x) => x, options,
    cache.getPackageJsonInfoCache());
  const units = new Set();
  const files = new Set();
  const queue = [];
  let resolutions = 0;
  const enqueueFile = (f) => {
    if (!f || files.has(f) || isLib(f)) return;
    files.add(f);
    queue.push(f);
  };
  const addUnit = (p) => {
    if (units.has(p)) return;
    units.add(p);
    if (!ENTRY.has(p)) ENTRY.set(p, entrySubpaths(p));
    for (const m of MODES) {
      const imp = importerPath(parentDir(p), m);
      for (const sub of ENTRY.get(p).subpaths) {
        resolutions++;
        const r = ts.resolveModuleName(specOf(PKGS.get(p), sub), imp, options, host, cache,
          undefined, m.kind).resolvedModule;
        if (r && TYPED_EXT.has(r.extension)) onFile(r.resolvedFileName);
      }
    }
  };
  const onFile = (f) => {
    const o = ownerOf(f);
    if (o) addUnit(o);
    enqueueFile(f);
  };
  for (const p of Object.values(req.direct)) if (PKGS.has(p)) addUnit(p);
  const rootImporter = importerPath("", MODES[0]);
  const auto = options.types !== undefined ? options.types
    : ts.getAutomaticTypeDirectiveNames(options, host);
  for (const name of auto) {
    resolutions++;
    const r = ts.resolveTypeReferenceDirective(name, rootImporter, options, host, undefined,
      tcache).resolvedTypeReferenceDirective;
    if (r && r.resolvedFileName) onFile(r.resolvedFileName);
  }
  while (queue.length) {
    const f = queue.shift();
    const text = host.readFile(f);
    if (text === undefined || f.endsWith(".json")) continue;
    const info = ts.preProcessFile(text, true, true);
    const fmt = ts.getImpliedNodeFormatForFile(f, cache.getPackageJsonInfoCache(), host, options);
    for (const imp of info.importedFiles) {
      resolutions++;
      const r = ts.resolveModuleName(imp.fileName, f, options, host, cache, undefined,
        imp.resolutionMode !== undefined ? imp.resolutionMode : fmt).resolvedModule;
      if (r && TYPED_EXT.has(r.extension)) onFile(r.resolvedFileName);
    }
    for (const ref of info.referencedFiles) {
      const target = path.resolve(path.dirname(f), ref.fileName);
      if (host.fileExists(target)) onFile(target);
    }
    for (const t of info.typeReferenceDirectives) {
      resolutions++;
      const r = ts.resolveTypeReferenceDirective(t.fileName, f, options, host, undefined, tcache,
        t.resolutionMode !== undefined ? t.resolutionMode : fmt).resolvedTypeReferenceDirective;
      if (r && r.resolvedFileName) onFile(r.resolvedFileName);
    }
  }
  return { units, files, resolutions };
}

// ------------------------------------------------------------------ program

const t0plan = cpu();
const planned = plan();
const planCpu = cpu() - t0plan;

let unitPaths = new Set(planned.units);
let program;
let parseCpu;
let createCpu;
const missed = [];
for (let round = 0; ; round++) {
  const roots = writeImporters(unitPaths);
  parseCpu = new Map();
  const host = makeHost(parseCpu);
  const t0 = cpu();
  program = ts.createProgram({ rootNames: roots, options, host });
  createCpu = cpu() - t0;
  const loaded = new Set();
  for (const sf of program.getSourceFiles()) {
    const o = ownerOf(sf.fileName);
    if (o) loaded.add(o);
  }
  const extra = [...loaded].filter((p) => !unitPaths.has(p)).sort();
  if (!extra.length) break;
  if (round >= 4) throw new Error("program discovery did not converge: " + extra.join(", "));
  missed.push(...extra);
  for (const p of extra) unitPaths.add(p);
}

const sourceFiles = program.getSourceFiles();
const bindCpu = new Map();
for (const sf of sourceFiles) {
  const t0 = cpu();
  ts.bindSourceFile(sf, options);
  bindCpu.set(sf.fileName, cpu() - t0);
}
const t0check = cpu();
const checker = program.getTypeChecker();
const checkerInitCpu = cpu() - t0check;

// ------------------------------------------------------------------ program graph

const filesOf = new Map(); // unit -> [SourceFile]
const libFiles = [];
for (const sf of sourceFiles) {
  if (VIRTUAL.has(sf.fileName)) continue;
  if (isLib(sf.fileName)) { libFiles.push(sf); continue; }
  const o = ownerOf(sf.fileName);
  if (!o) throw new Error("file outside every installed package: " + rel(sf.fileName));
  if (!filesOf.has(o)) filesOf.set(o, []);
  filesOf.get(o).push(sf);
}

function edgesOf(sf) {
  // Every resolution the program made for this file: [{spec, kind, file}].
  const out = [];
  const specNodes = [...(sf.imports || []), ...(sf.moduleAugmentations || [])];
  for (const node of specNodes) {
    if (!node || !ts.isStringLiteralLike(node)) continue;
    const r = program.getResolvedModuleFromModuleSpecifier(node, sf);
    const rm = r && r.resolvedModule;
    out.push({ spec: node.text, kind: "module",
      file: rm && TYPED_EXT.has(rm.extension) ? rm.resolvedFileName : null,
      untyped: !!(rm && !TYPED_EXT.has(rm.extension)) });
  }
  for (const ref of sf.typeReferenceDirectives || []) {
    const r = program.getResolvedTypeReferenceDirectiveFromTypeReferenceDirective(ref, sf);
    const rt = r && r.resolvedTypeReferenceDirective;
    out.push({ spec: ref.fileName, kind: "types", file: rt ? rt.resolvedFileName : null });
  }
  for (const ref of sf.referencedFiles || []) {
    const target = path.resolve(path.dirname(sf.fileName), ref.fileName);
    out.push({ spec: ref.fileName, kind: "path",
      file: program.getSourceFile(target) ? target : null });
  }
  return out;
}

// Entry resolution, from the synthetic importers (authoritative: the program's).
const entries = new Map(); // unit -> [{subpath, mode, file}]
for (const sf of sourceFiles) {
  if (!VIRTUAL.has(sf.fileName)) continue;
  const mode = MODES.find((m) => sf.fileName.endsWith(m.ext)).mode;
  const parent = rel(path.dirname(sf.fileName));
  for (const node of sf.imports || []) {
    const r = program.getResolvedModuleFromModuleSpecifier(node, sf);
    const rm = r && r.resolvedModule;
    // Which unit this specifier names: the package at parent/node_modules/<name>.
    const spec = node.text;
    const parts = spec.split("/");
    const name = spec.startsWith("@") ? parts.slice(0, 2).join("/") : parts[0];
    const sub = "." + spec.slice(name.length);
    const unit = (parent && parent !== "." ? parent + "/" : "") + "node_modules/" + name;
    if (!entries.has(unit)) entries.set(unit, []);
    entries.get(unit).push({ subpath: sub === "." ? "." : sub, mode,
      file: rm && TYPED_EXT.has(rm.extension) ? rm.resolvedFileName : null,
      extension: rm ? rm.extension : null });
  }
}

// Files of a unit reachable from its own entry points through its own files.
const reach = new Map();
const fileEdges = new Map();
for (const sf of sourceFiles) fileEdges.set(sf.fileName, edgesOf(sf));
for (const [unit, sfs] of filesOf) {
  const own = new Set(sfs.map((s) => s.fileName));
  const seen = new Set();
  const stack = (entries.get(unit) || []).map((e) => e.file).filter((f) => f && own.has(f));
  while (stack.length) {
    const f = stack.pop();
    if (seen.has(f)) continue;
    seen.add(f);
    for (const e of fileEdges.get(f) || []) if (e.file && own.has(e.file)) stack.push(e.file);
  }
  reach.set(unit, seen);
}

// ------------------------------------------------------------------ naming

const DECL = new Map([
  [ts.SyntaxKind.ModuleDeclaration, "module"], [ts.SyntaxKind.ClassDeclaration, "class"],
  [ts.SyntaxKind.InterfaceDeclaration, "interface"], [ts.SyntaxKind.EnumDeclaration, "enum"],
  [ts.SyntaxKind.EnumMember, "enum_member"], [ts.SyntaxKind.FunctionDeclaration, "function"],
  [ts.SyntaxKind.TypeAliasDeclaration, "type_alias"],
  [ts.SyntaxKind.VariableDeclaration, "variable"], [ts.SyntaxKind.MethodSignature, "method"],
  [ts.SyntaxKind.MethodDeclaration, "method"], [ts.SyntaxKind.PropertySignature, "property"],
  [ts.SyntaxKind.PropertyDeclaration, "property"], [ts.SyntaxKind.GetAccessor, "accessor"],
  [ts.SyntaxKind.SetAccessor, "accessor"], [ts.SyntaxKind.Constructor, "constructor"],
  [ts.SyntaxKind.ConstructSignature, "construct_signature"],
  [ts.SyntaxKind.CallSignature, "call_signature"],
  [ts.SyntaxKind.IndexSignature, "index_signature"],
  [ts.SyntaxKind.ExportAssignment, "export_assignment"],
]);
const TRANSPARENT = new Set([ts.SyntaxKind.ModuleBlock, ts.SyntaxKind.VariableDeclarationList,
  ts.SyntaxKind.VariableStatement]);

function nameOf(n) {
  switch (n.kind) {
    case ts.SyntaxKind.ModuleDeclaration:
      if (n.flags & ts.NodeFlags.GlobalAugmentation) return "global";
      return ts.isStringLiteral(n.name) ? JSON.stringify(n.name.text) : n.name.text;
    case ts.SyntaxKind.Constructor: return "constructor";
    case ts.SyntaxKind.CallSignature: return "()";
    case ts.SyntaxKind.ConstructSignature: return "new()";
    case ts.SyntaxKind.IndexSignature: return "[]";
    case ts.SyntaxKind.ExportAssignment: return n.isExportEquals ? "export=" : "default";
  }
  const nm = n.name;
  if (!nm) {
    if (n.kind === ts.SyntaxKind.ClassDeclaration || n.kind === ts.SyntaxKind.FunctionDeclaration) {
      return "default";
    }
    return null;
  }
  if (ts.isIdentifier(nm) || ts.isPrivateIdentifier(nm) || ts.isStringLiteral(nm) ||
      ts.isNumericLiteral(nm)) return nm.text;
  if (ts.isComputedPropertyName(nm)) return "[" + nm.expression.getText() + "]";
  return null;
}

function chainOf(node) {
  const names = [];
  for (let cur = node; cur && cur.kind !== ts.SyntaxKind.SourceFile; cur = cur.parent) {
    if (DECL.has(cur.kind)) {
      const nm = nameOf(cur);
      if (nm === null) return null;
      names.unshift(nm);
    } else if (!TRANSPARENT.has(cur.kind)) {
      return null;
    }
  }
  return names.join(".");
}

function lineCol(sf, pos) {
  const lc = sf.getLineAndCharacterOfPosition(pos);
  return [lc.line + 1, lc.character];
}

function declTarget(decl) {
  const sf = decl.getSourceFile();
  if (VIRTUAL.has(sf.fileName)) return null;
  let owner;
  let file;
  if (isLib(sf.fileName)) {
    owner = "toolchain";
    file = path.basename(sf.fileName);
  } else {
    const o = ownerOf(sf.fileName);
    if (!o) return null;
    owner = `@@rote-unit:${o}@@`;
    file = inPackage(sf.fileName, o);
  }
  const chain = chainOf(decl);
  if (chain === null || chain === "") {
    const a = lineCol(sf, decl.getStart(sf))[0];
    const b = lineCol(sf, decl.end)[0];
    return `${owner}|src:${file}#${a}-${b}`;
  }
  return `${owner}|${file}::${chain}`;
}

function symbolTargets(sym) {
  const out = new Set();
  for (const d of sym.declarations || []) {
    const t = declTarget(d);
    if (t) out.add(t);
  }
  return [...out].sort();
}

function resolveAlias(sym) {
  let s = sym;
  for (let i = 0; i < 16 && s && (s.flags & ts.SymbolFlags.Alias); i++) {
    const t = checker.getAliasedSymbol(s);
    if (!t || t === s) break;
    s = t;
  }
  return s;
}

const KIND_FLAGS = [
  [ts.SymbolFlags.Class, "class"], [ts.SymbolFlags.Interface, "interface"],
  [ts.SymbolFlags.Enum, "enum"], [ts.SymbolFlags.Function, "function"],
  [ts.SymbolFlags.TypeAlias, "type_alias"],
  [ts.SymbolFlags.ValueModule | ts.SymbolFlags.NamespaceModule, "module"],
  [ts.SymbolFlags.Variable, "variable"], [ts.SymbolFlags.Property, "property"],
  [ts.SymbolFlags.Method, "method"], [ts.SymbolFlags.EnumMember, "enum_member"],
  [ts.SymbolFlags.Accessor, "accessor"], [ts.SymbolFlags.TypeParameter, "type_parameter"],
];
function symbolKind(sym) {
  const kinds = KIND_FLAGS.filter(([f]) => sym.flags & f).map(([, k]) => k);
  return kinds.length ? kinds.join("+") : "other";
}

function isUnresolved(sym) {
  return !sym || (!(sym.declarations && sym.declarations.length) && sym.flags === 0);
}

// ------------------------------------------------------------------ facts

function signatureText(n, sf) {
  const start = n.getStart(sf);
  let end = n.end;
  if (n.members && (ts.isClassDeclaration(n) || ts.isInterfaceDeclaration(n) ||
      ts.isEnumDeclaration(n))) end = n.members.pos;
  else if (ts.isModuleDeclaration(n) && n.body) end = n.body.getStart(sf);
  else if (n.body && n.body.kind === ts.SyntaxKind.Block) end = n.body.getStart(sf);
  let text = sf.text.slice(start, end);
  if (ts.isVariableDeclaration(n) && n.parent && ts.isVariableDeclarationList(n.parent)) {
    const f = n.parent.flags;
    const kw = f & ts.NodeFlags.Const ? "const" : f & ts.NodeFlags.Let ? "let" : "var";
    text = kw + " " + text;
  }
  return { text: text.replace(/\s+/g, " ").trim(), start, end };
}

function modifiersOf(n) {
  const out = new Set();
  const add = (node) => {
    for (const m of (ts.canHaveModifiers(node) && ts.getModifiers(node)) || []) {
      out.add(ts.tokenToString(m.kind) || String(m.kind));
    }
  };
  add(n);
  if (ts.isVariableDeclaration(n) && n.parent && n.parent.parent &&
      ts.isVariableStatement(n.parent.parent)) add(n.parent.parent);
  if (n.questionToken) out.add("?");
  return [...out].sort();
}

function docsOf(n, sf) {
  const texts = [];
  for (const d of ts.getJSDocCommentsAndTags(n)) {
    if (d.kind !== ts.SyntaxKind.JSDoc) continue;
    texts.push(sf.text.slice(d.pos, d.end).split(/\r?\n/).map((l) => l.trimEnd()).join("\n"));
  }
  return texts.length ? [...new Set(texts)].join("\n") : null;
}

function deprecationOf(n) {
  const tag = ts.getJSDocDeprecatedTag(n);
  if (!tag) return null;
  return ts.getTextOfJSDocComment(tag.comment) || "";
}

function isDeclName(id) {
  const p = id.parent;
  if (!p) return false;
  try {
    if (ts.getNameOfDeclaration(p) === id) return true;
  } catch (e) { /* not a declaration */ }
  return false;
}

function idTarget(id) {
  const sym = checker.getSymbolAtLocation(id);
  if (!sym) {
    const p = id.parent;
    if (p && (ts.isTypeReferenceNode(p) || ts.isExpressionWithTypeArguments(p) ||
        (ts.isQualifiedName(p) && p.left === id))) {
      return ["other|unresolved:" + id.text];
    }
    return null;
  }
  const r = resolveAlias(sym);
  if (isUnresolved(r)) return ["other|unresolved:" + id.text];
  const t = symbolTargets(r);
  return t.length ? t : null;
}

function forEachIdentifier(node, sf, start, end, fn) {
  const visit = (n) => {
    if (n.end <= start || n.pos >= end) return;
    if (n.kind === ts.SyntaxKind.Identifier || n.kind === ts.SyntaxKind.PrivateIdentifier) {
      if (n.getStart(sf) >= start && n.end <= end) fn(n);
      return;
    }
    ts.forEachChild(n, visit);
  };
  visit(node);
}

function declarations(unit, sfs) {
  const out = {};
  for (const sf of sfs) {
    if (sf.fileName.endsWith(".json")) continue;
    const file = inPackage(sf.fileName, unit);
    const visit = (n) => {
      const kind = DECL.get(n.kind);
      if (kind) {
        const chain = chainOf(n);
        if (chain) {
          const key = `${file}::${chain}|${kind}`;
          const sig = signatureText(n, sf);
          const links = new Set();
          forEachIdentifier(n, sf, sig.start, sig.end, (id) => {
            if (isDeclName(id)) return;
            const t = idTarget(id);
            if (!t) return;
            const joined = t.join(" & ");
            if (joined.includes("|src:")) return; // locals are not links
            links.add(JSON.stringify([id.text, t]));
          });
          const span = { file, begin: lineCol(sf, sig.start), end: lineCol(sf, n.end) };
          const fact = out[key] || (out[key] = { path: `${file}::${chain}`, kind, spans: [],
            signature: [], docs: [], deprecation: null, attrs: [], links: [] });
          fact.spans.push(span);
          fact.signature.push(sig.text);
          const d = docsOf(n, sf);
          if (d !== null) fact.docs.push(d);
          const dep = deprecationOf(n);
          if (dep !== null) fact.deprecation = dep;
          fact.attrs = [...new Set([...fact.attrs, ...modifiersOf(n)])].sort();
          fact.links = [...new Set([...fact.links, ...links])].sort();
        }
      }
      ts.forEachChild(n, visit);
    };
    ts.forEachChild(sf, visit);
  }
  for (const f of Object.values(out)) {
    f.span = f.spans[0];
    if (f.spans.length === 1) delete f.spans;
    f.docs = f.docs.length ? f.docs.join("\n") : null;
    f.links = f.links.map((s) => JSON.parse(s));
  }
  return out;
}

function exportsOf(unit, sfs) {
  const names = {};
  const unresolved = [];
  const pkg = PKGS.get(unit);
  const walk = (sym, prefix, depth, seen) => {
    let exps;
    try {
      exps = checker.getExportsOfModule(sym);
    } catch (e) {
      unresolved.push({ at: prefix, error: String(e.message || e).slice(0, 200) });
      return;
    }
    for (const s of exps) {
      const name = s.name;
      const r = resolveAlias(s);
      if (isUnresolved(r)) {
        unresolved.push({ at: prefix, name });
        continue;
      }
      const kind = symbolKind(r);
      const p = `${prefix}::${name}`;
      names[`${p}|${kind}`] = { path: p, kind, target: symbolTargets(r) };
      if ((r.flags & (ts.SymbolFlags.ValueModule | ts.SymbolFlags.NamespaceModule)) &&
          depth < 4 && !seen.has(r)) {
        walk(r, p, depth + 1, new Set([...seen, r]));
      }
    }
  };
  // Entry points: package.json exports/types (via resolution), per mode.
  const bySub = new Map();
  for (const e of entries.get(unit) || []) {
    if (!bySub.has(e.subpath)) bySub.set(e.subpath, []);
    bySub.get(e.subpath).push(e);
  }
  for (const [sub, es] of [...bySub].sort()) {
    const spec = specOf(pkg, sub);
    const distinct = new Set(es.map((e) => e.file));
    for (const e of es) {
      if (!e.file) {
        unresolved.push({ at: spec, mode: e.mode, entry: e.extension || "unresolved" });
        continue;
      }
      const sf = program.getSourceFile(e.file);
      const sym = sf && checker.getSymbolAtLocation(sf);
      if (!sym) continue; // a script (global) file: see globals below
      const prefix = distinct.size > 1 ? `${spec}[${e.mode}]` : spec;
      if (distinct.size === 1 && e !== es[0]) continue;
      walk(sym, prefix, 0, new Set([sym]));
    }
  }
  // Ambient modules and globals declared in this unit's script files.
  for (const sf of sfs) {
    if (sf.fileName.endsWith(".json") || ts.isExternalModule(sf)) continue;
    for (const st of sf.statements) {
      if (ts.isModuleDeclaration(st) && ts.isStringLiteral(st.name)) {
        const sym = checker.getSymbolAtLocation(st.name) || st.symbol;
        if (sym) walk(sym, JSON.stringify(st.name.text), 0, new Set([sym]));
        continue;
      }
      const decls = ts.isVariableStatement(st) ? st.declarationList.declarations : [st];
      for (const d of decls) {
        const nm = ts.getNameOfDeclaration(d);
        if (!nm || !ts.isIdentifier(nm)) continue;
        const sym = checker.getSymbolAtLocation(nm);
        if (!sym) continue;
        const kind = symbolKind(sym);
        const p = `global::${nm.text}`;
        names[`${p}|${kind}`] = { path: p, kind, target: symbolTargets(sym) };
      }
    }
  }
  unresolved.sort((a, b) => JSON.stringify(a) < JSON.stringify(b) ? -1 : 1);
  return { names, unresolved };
}

function references(unit, sfs) {
  const occ = [];
  for (const sf of sfs) {
    if (sf.fileName.endsWith(".json")) continue;
    const file = inPackage(sf.fileName, unit);
    const visit = (n) => {
      if (n.kind === ts.SyntaxKind.Identifier || n.kind === ts.SyntaxKind.PrivateIdentifier) {
        if (n.flags & ts.NodeFlags.JSDoc || isDeclName(n)) return;
        const t = idTarget(n);
        if (!t) return;
        const start = n.getStart(sf);
        const [line, col] = lineCol(sf, start);
        occ.push({ file, line, col, len: n.end - start, target: t });
        return;
      }
      ts.forEachChild(n, visit);
    };
    ts.forEachChild(sf, visit);
  }
  return occ;
}

function ambientReasons(sfs) {
  const out = new Set();
  for (const sf of sfs) {
    if (sf.fileName.endsWith(".json")) continue;
    if (!ts.isExternalModule(sf)) {
      out.add(sf.isDeclarationFile ? "script declaration file (globals)" : "script file");
    }
    if (sf.moduleAugmentations && sf.moduleAugmentations.length) {
      for (const a of sf.moduleAugmentations) {
        out.add(ts.isIdentifier(a) && a.text === "global" ? "declare global"
          : "module augmentation");
      }
    }
    for (const st of sf.statements) {
      if (ts.isNamespaceExportDeclaration(st)) out.add("UMD global (export as namespace)");
    }
  }
  return [...out].sort();
}

// ------------------------------------------------------------------ output

// Global-scope contributions of a unit's files, syntactically (no checker):
// names declared in script files and in `declare global` blocks (also nested
// in `declare module "x" { global { ... } }`), UMD globals, ambient module
// declarations (script files) and module augmentations (module files). Used
// by the producer-backfill applicability check (rotets/backfill.py).
function declaredNames(st) {
  if (ts.isVariableStatement(st)) {
    return st.declarationList.declarations.filter((d) => ts.isIdentifier(d.name))
      .map((d) => d.name.text);
  }
  if ((ts.isInterfaceDeclaration(st) || ts.isClassDeclaration(st) ||
       ts.isFunctionDeclaration(st) || ts.isTypeAliasDeclaration(st) ||
       ts.isEnumDeclaration(st)) && st.name) return [st.name.text];
  if (ts.isModuleDeclaration(st) && ts.isIdentifier(st.name) &&
      !(st.flags & ts.NodeFlags.GlobalAugmentation)) return [st.name.text];
  return [];
}

function globalsOf(sfs, fileName) {
  const names = new Set();
  const ambient = new Set();
  const aug = new Set();
  const add = (set, a, b) => set.add(JSON.stringify([a, b]));
  const inGlobalBlock = (block, file) => {
    for (const st of (block && block.statements) || []) {
      for (const n of declaredNames(st)) add(names, n, file);
    }
  };
  const scanModuleBody = (body, file) => {
    for (const st of (body && body.statements) || []) {
      if (ts.isModuleDeclaration(st) && (st.flags & ts.NodeFlags.GlobalAugmentation)) {
        inGlobalBlock(st.body, file);
      }
    }
  };
  for (const sf of sfs) {
    if (sf.fileName.endsWith(".json")) continue;
    const file = fileName(sf);
    const external = ts.isExternalModule(sf);
    for (const st of sf.statements) {
      if (ts.isModuleDeclaration(st) && (st.flags & ts.NodeFlags.GlobalAugmentation)) {
        inGlobalBlock(st.body, file);
      } else if (ts.isModuleDeclaration(st) && ts.isStringLiteral(st.name)) {
        add(external ? aug : ambient, st.name.text, file);
        scanModuleBody(st.body, file);
      } else if (ts.isNamespaceExportDeclaration(st)) {
        add(names, st.name.text, file);
      } else if (!external) {
        for (const n of declaredNames(st)) add(names, n, file);
      }
    }
  }
  const out = (set) => [...set].sort().map((x) => JSON.parse(x));
  return { names: out(names), ambient_modules: out(ambient), augmentations: out(aug) };
}

const outDir = req.out;
fs.mkdirSync(path.join(outDir, "units"), { recursive: true });
const unitRows = [];
const units = [...filesOf.keys()].sort();
// `only` (producer runs): extract facts for these units; the others get their
// row (files, edges, environment) but no facts.
const ONLY = req.only ? new Set(req.only) : null;
const factsT0 = cpu();
for (const unit of units) {
  const sfs = filesOf.get(unit);
  const reached = reach.get(unit);
  const own = sfs.filter((s) => reached.has(s.fileName)).sort((a, b) =>
    a.fileName < b.fileName ? -1 : 1);
  const skip = ONLY !== null && !ONLY.has(unit);
  const t0 = cpu();
  const decl = skip ? {} : declarations(unit, own);
  const ex = skip ? { names: {}, unresolved: [] } : exportsOf(unit, own);
  const tDecl = cpu() - t0;
  const t1 = cpu();
  const refs = skip ? [] : references(unit, own);
  const tRefs = cpu() - t1;
  const externs = new Map();
  const untypedImports = new Set();
  const unresolvedSpecs = new Set();
  for (const sf of own) {
    for (const e of fileEdges.get(sf.fileName) || []) {
      if (e.untyped) untypedImports.add(e.spec);
      if (!e.file && !e.untyped) unresolvedSpecs.add(`${e.kind}:${e.spec}`);
      if (!e.file || isLib(e.file)) continue;
      const o = ownerOf(e.file);
      if (o && o !== unit) {
        const k = `${e.kind}:${e.spec}`;
        if (!externs.has(k)) externs.set(k, new Set());
        externs.get(k).add(o);
      }
    }
  }
  const idx = unitRows.length;
  const facts = { declarations: decl, exports: ex.names, unresolved_exports: ex.unresolved,
    references: refs };
  if (!skip) fs.writeFileSync(path.join(outDir, "units", `${idx}.json`), JSON.stringify(facts));
  unitRows.push({
    unit, index: idx, facts_skipped: skip,
    unresolved_specs: [...unresolvedSpecs].sort(),
    files: sfs.map((s) => ({ file: inPackage(s.fileName, unit), bytes: s.text.length,
      parse_cpu_s: parseCpu.get(s.fileName) || 0, bind_cpu_s: bindCpu.get(s.fileName) || 0,
      entry_reachable: reached.has(s.fileName), module: ts.isExternalModule(s),
      declaration_file: s.isDeclarationFile })).sort((a, b) => a.file < b.file ? -1 : 1),
    entries: (entries.get(unit) || []).map((e) => ({ subpath: e.subpath, mode: e.mode,
      file: e.file ? (ownerOf(e.file) === unit ? inPackage(e.file, unit)
        : `@@rote-unit:${ownerOf(e.file)}@@/${inPackage(e.file, ownerOf(e.file))}`) : null,
      extension: e.extension })).sort((a, b) =>
      JSON.stringify(a) < JSON.stringify(b) ? -1 : 1),
    entry_patterns_not_enumerated: (ENTRY.get(unit) || { patterns: 0 }).patterns,
    externs: [...externs].map(([k, s]) => [k, [...s].sort()]).sort(),
    untyped_imports: [...untypedImports].sort(),
    ambient: ambientReasons(sfs),
    planned: planned.units.has(unit),
    decl_cpu_s: tDecl, refs_cpu_s: tRefs,
    counts: { declarations: Object.keys(decl).length, exports: Object.keys(ex.names).length,
      unresolved_exports: ex.unresolved.length, references: refs.length,
      files: sfs.length, entry_files: own.length },
  });
}
const factsCpu = cpu() - factsT0;
// Outside every timed region: syntactic global-scope contributions.
for (const row of unitRows) {
  row.globals = globalsOf(filesOf.get(row.unit), (sf) => inPackage(sf.fileName, row.unit));
}
const libGlobals = {};
for (const sf of libFiles) {
  libGlobals[path.basename(sf.fileName)] = globalsOf([sf], () => path.basename(sf.fileName))
    .names.map(([n]) => n).filter((n, i, a) => a.indexOf(n) === i);
}

// The consumer's direct dependencies, resolved as the consumer's own files would.
const direct = {};
for (const [name, p] of Object.entries(req.direct)) {
  direct[name] = { path: p, entries: (entries.get(p) || []).filter((e) => e.subpath === ".")
    .map((e) => ({ mode: e.mode, extension: e.extension,
      owner: e.file ? ownerOf(e.file) : null })) };
}
// A direct dependency with no entry resolution of its own (never planned, so no
// importer line) is resolved here, for the record only.
{
  const host = makeHost(null);
  for (const [name, d] of Object.entries(direct)) {
    if (d.entries.length) continue;
    for (const m of MODES) {
      const r = ts.resolveModuleName(name, importerPath("", m), options, host).resolvedModule;
      d.entries.push({ mode: m.mode, extension: r ? r.extension : null,
        owner: r && TYPED_EXT.has(r.extension) ? ownerOf(r.resolvedFileName) : null });
    }
  }
}

const result = {
  typescript: ts.version,
  options: req.options,
  resolved_options: Object.fromEntries(Object.entries(options).sort()),
  module_resolution: ts.ModuleResolutionKind[MR],
  modes: MODES.map((m) => m.mode),
  lib_files: libFiles.map((s) => path.basename(s.fileName)).sort(),
  lib_globals: libGlobals,
  lib_parse_cpu_s: libFiles.reduce((a, s) => a + (parseCpu.get(s.fileName) || 0), 0),
  lib_bind_cpu_s: libFiles.reduce((a, s) => a + (bindCpu.get(s.fileName) || 0), 0),
  plan: { cpu_s: planCpu, units: planned.units.size, files: planned.files.size,
    resolutions: planned.resolutions, missed_units: missed },
  program: { create_cpu_s: createCpu, checker_init_cpu_s: checkerInitCpu,
    source_files: sourceFiles.length,
    parse_cpu_s: [...parseCpu.values()].reduce((a, b) => a + b, 0),
    bind_cpu_s: [...bindCpu.values()].reduce((a, b) => a + b, 0) },
  facts_cpu_s: factsCpu,
  direct,
  units: unitRows,
  max_rss_bytes: process.resourceUsage().maxRSS * 1024,
};
fs.writeFileSync(path.join(outDir, "extract.json"), JSON.stringify(result, null, 1));
process.stdout.write(`units ${unitRows.length} files ${sourceFiles.length} ` +
  `plan ${planCpu.toFixed(2)}s program ${createCpu.toFixed(2)}s ` +
  `checker ${checkerInitCpu.toFixed(2)}s facts ${factsCpu.toFixed(2)}s\n`);
