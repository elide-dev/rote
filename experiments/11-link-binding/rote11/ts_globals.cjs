// Experiment 11 (npm): one global merge table, registry side.
//
//   node ts_globals.cjs <request.json>
//
// Key: (TypeScript version, lib files, global-environment releases). The
// program holds exactly the lib files (noLib, as roots) and each environment
// release's entry files, plus an empty script probe. Every symbol in the
// probe's global scope, and its members and namespace exports to depth 4, is
// recorded under its global chain with the merged declaration targets,
// rendered with experiment 00's extract.cjs naming (nameOf/chainOf/declTarget
// are copied verbatim in behaviour). No consumer code is in the program.
"use strict";

const fs = require("fs");
const path = require("path");

const req = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const ts = require(path.join(req.tools, "node_modules", `typescript-${req.typescript}`));
const t0 = process.cpuUsage();

const options = { noLib: true, noEmit: true, types: [], skipLibCheck: true,
  module: ts.ModuleKind.NodeNext, moduleResolution: ts.ModuleResolutionKind.NodeNext,
  target: ts.ScriptTarget.ES2022, allowJs: false };
const LIB_DIR = path.dirname(ts.getDefaultLibFilePath({}));
const PROBE = path.join(req.probe_dir, "__rote_global_probe__.ts");
const host = ts.createCompilerHost(options, true);
const baseRead = host.readFile.bind(host);
const baseExists = host.fileExists.bind(host);
const baseGet = host.getSourceFile.bind(host);
host.fileExists = (f) => f === PROBE || baseExists(f);
host.readFile = (f) => (f === PROBE ? "" : baseRead(f));
host.getSourceFile = (f, l, e, c) => (f === PROBE ? ts.createSourceFile(f, "", l, true)
  : baseGet(f, l, e, c));

const roots = req.lib_files.map((f) => path.join(LIB_DIR, f));
const owners = []; // [abs package dir, identity]
for (const c of req.contributors) {
  owners.push([c.dir, c.identity]);
  for (const e of c.entries) roots.push(path.join(c.dir, e));
}
roots.push(PROBE);
const program = ts.createProgram({ rootNames: roots, options, host });
const checker = program.getTypeChecker();

function ownerOf(fileName) {
  let best = null;
  for (const [dir, ident] of owners) {
    if (fileName.startsWith(dir + path.sep) && (!best || dir.length > best[0].length)) {
      best = [dir, ident];
    }
  }
  if (best) return best;
  // A file of a package the environment pulls in (e.g. undici-types): its own package.json.
  let d = path.dirname(fileName);
  while (d.includes("node_modules")) {
    const pj = path.join(d, "package.json");
    if (fs.existsSync(pj) && path.basename(path.dirname(d)).length) {
      try {
        const m = JSON.parse(fs.readFileSync(pj, "utf8"));
        if (m.name && m.version && d.endsWith(m.name.split("/").join(path.sep))) {
          return [d, `${m.name}@${m.version}`];
        }
      } catch (_) { /* not a package root */ }
    }
    d = path.dirname(d);
  }
  return null;
}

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
  if (sf.fileName === PROBE) return null;
  let owner;
  let file;
  if (sf.fileName.startsWith(LIB_DIR + path.sep)) {
    owner = "toolchain";
    file = path.basename(sf.fileName);
  } else {
    const o = ownerOf(sf.fileName);
    if (!o) return null;
    owner = o[1];
    file = path.relative(o[0], sf.fileName).split(path.sep).join("/");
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

const table = new Map();
const kinds = new Map();
function record(key, sym) {
  const t = symbolTargets(sym);
  if (!t.length) return;
  if (table.has(key)) {
    const prev = table.get(key);
    // Two different symbols under one chain: ambiguous, never bound.
    if (prev === null || prev.join(" & ") !== t.join(" & ")) table.set(key, null);
    return;
  }
  table.set(key, t);
  kinds.set(key, symbolKind(sym));
}

function walk(sym, key, depth, seen) {
  if (!sym || seen.has(sym) || depth > 4) return;
  seen.add(sym);
  record(key, sym);
  for (const coll of [sym.members, sym.exports]) {
    if (!coll) continue;
    coll.forEach((m, name) => {
      let n = String(name);
      // extract.cjs names signatures "()", "new()" and "[]"; other internal names are skipped.
      if (n === "__call") n = "()";
      else if (n === "__new") n = "new()";
      else if (n === "__index") n = "[]";
      else if (n.startsWith("__")) return;
      walk(m, `${key}.${n}`, depth + 1, seen);
    });
  }
}

const probe = program.getSourceFile(PROBE);
const globals = checker.getSymbolsInScope(probe, ts.SymbolFlags.All);
for (const s of globals) walk(s, s.name, 0, new Set());
// Ambient modules (`declare module "x"`) merge program-wide too, augmentations included.
for (const m of checker.getAmbientModules()) walk(m, m.name, 0, new Set());
const used = process.cpuUsage(t0);
fs.writeFileSync(req.out, JSON.stringify({
  typescript: ts.version, lib_dir_files: req.lib_files.length,
  roots: roots.length, source_files: program.getSourceFiles().length,
  cpu_s: (used.user + used.system) / 1e6, table: Object.fromEntries(table),
  kinds: Object.fromEntries(kinds),
}));
