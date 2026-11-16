// Experiment 11 (npm), round 3: the declaration index of one global merge table, registry side.
//
//   node ts_decls.cjs <request.json>
//
// Same key and the same program as ts_globals.cjs: the lib files (noLib, as
// roots), each global-environment release's entry files and an empty script
// probe. No consumer code is in the program.
//
// ts_globals.cjs indexes merged symbols by global *access path* (to depth 4).
// A producer's ambient-slot target names a *declaration* chain instead, and
// many have no global access path: locals of an `export =` ambient module
// ("events".EventEmitter), module-scoped declarations in a file that also
// declares globals (Color, Sinon.SinonStub), members deeper than depth 4.
// This index records, for every declaration with a chain in every non-lib file
// of the program, the merged symbol it belongs to, keyed by the declaration's
// own target (`name@version|file::chain`):
//
//   * `files`: every non-lib file the program holds, per owner (a declaration
//     in one of these files that is absent from `decls` belongs to a symbol
//     whose merged declarations are exactly itself);
//   * `decls`: declarations whose merged symbol has other declarations too
//     ([merged targets, merged kind]), or null when two different symbols
//     have a declaration under the same target (ambiguous, never bound).
//
// Naming (nameOf/chainOf/declTarget) is ts_globals.cjs's, i.e. experiment
// 00's extract.cjs naming.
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
const owners = [];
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

function symbolOf(n) {
  const nm = n.name;
  let s = nm && (ts.isIdentifier(nm) || ts.isStringLiteral(nm) || ts.isPrivateIdentifier(nm) ||
    ts.isNumericLiteral(nm)) ? checker.getSymbolAtLocation(nm) : undefined;
  if (!s) s = n.symbol;
  return s ? checker.getMergedSymbol(s) : undefined;
}

const files = {};
const bySym = new Map(); // key -> symbol
const ambiguous = new Set();
for (const sf of program.getSourceFiles()) {
  if (sf.fileName === PROBE || sf.fileName.startsWith(LIB_DIR + path.sep)) continue;
  const o = ownerOf(sf.fileName);
  if (!o) continue;
  const file = path.relative(o[0], sf.fileName).split(path.sep).join("/");
  (files[o[1]] || (files[o[1]] = [])).push(file);
  const visit = (n) => {
    if (DECL.has(n.kind)) {
      const chain = chainOf(n);
      if (chain) {
        const key = `${o[1]}|${file}::${chain}`;
        const sym = symbolOf(n);
        if (!sym) ambiguous.add(key);
        else if (bySym.has(key) && bySym.get(key) !== sym) ambiguous.add(key);
        else bySym.set(key, sym);
      }
    }
    ts.forEachChild(n, visit);
  };
  ts.forEachChild(sf, visit);
}
const decls = {};
for (const [key, sym] of bySym) {
  if (ambiguous.has(key)) continue;
  const t = symbolTargets(sym);
  if (t.length === 1 && t[0] === key) continue; // merged declarations are exactly itself
  decls[key] = [t, symbolKind(sym)];
}
for (const key of ambiguous) decls[key] = null;
for (const k of Object.keys(files)) files[k].sort();
const used = process.cpuUsage(t0);
fs.writeFileSync(req.out, JSON.stringify({
  typescript: ts.version, cpu_s: (used.user + used.system) / 1e6, files, decls,
}));
