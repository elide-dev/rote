// Experiment 11, risk 0 (TypeScript): index a consumer's own files.
//
//   node indexer.cjs <request.json>
//
// mode "truth":    ground truth / baseline. One program over the consumer's own
//                  files with its real install tree (00's node_modules, mapped
//                  read-only under <root>/node_modules), @types and lib — what
//                  tsserver loads for the project.
// mode "client":   the same program, but <root>/node_modules is a *virtual* tree
//                  materialized in memory from producer-published interface
//                  artifacts (one zstd JSON bundle per release, sha256-verified
//                  against the producer manifest). No dependency file exists on
//                  the client's disk view; the harness additionally denies reads
//                  of every dependency location and audits every open.
// mode "producer": per release artifact, the interface item table (every
//                  declaration name path of its declaration files, syntax only)
//                  and the files reached from its entry points (the
//                  "reached-only" artifact variant).
//
// Both indexing modes name targets identically: `<name>@<version>|<file in
// package>::<declaration chain>` for dependency declarations (or
// `|src:<file>#<a>-<b>` for unnamed ones), `toolchain|<lib file>::<chain>`,
// `own|<file>::<chain>`. The chain rules are experiment 00's (extract.cjs).
"use strict";

const fs = require("fs");
const path = require("path");
const zlib = require("zlib");
const crypto = require("crypto");

const req = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const ts = require(req.typescript);

function cpu() {
  const u = process.cpuUsage();
  return (u.user + u.system) / 1e6;
}

// ------------------------------------------------------------------ naming (00's rules)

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

// ------------------------------------------------------------------ artifacts

function loadArtifact(file, sha256) {
  const raw = fs.readFileSync(file);
  if (sha256) {
    const got = crypto.createHash("sha256").update(raw).digest("hex");
    if (got !== sha256) throw new Error(`artifact ${path.basename(file)} sha256 ${got} != ${sha256}`);
  }
  return { bytes: raw.length, doc: JSON.parse(zlib.zstdDecompressSync(raw).toString("utf8")) };
}

if (req.mode === "producer") {
  producer();
} else {
  index();
}

// ------------------------------------------------------------------ producer

function producer() {
  const out = {};
  const ROOTP = "/rote-producer";
  for (const r of req.releases) {
    const t0 = cpu();
    const { doc } = loadArtifact(r.artifact, null);
    const pkgDir = `${ROOTP}/node_modules/${doc.name}`;
    const vfs = new Map();
    const vdirs = new Set([ROOTP, `${ROOTP}/node_modules`]);
    for (const [rel, text] of Object.entries(doc.files)) {
      const abs = `${pkgDir}/${rel}`;
      vfs.set(abs, text);
      for (let d = path.dirname(abs); d.length > ROOTP.length; d = path.dirname(d)) vdirs.add(d);
    }
    const host = {
      fileExists: (f) => vfs.has(f),
      readFile: (f) => vfs.get(f),
      directoryExists: (d) => vdirs.has(d.length > 1 ? d.replace(/\/+$/, "") : d),
      realpath: (f) => f,
      getCurrentDirectory: () => ROOTP,
      getDirectories: () => [],
    };
    // Item table: every declaration chain in every declaration file (syntax only).
    const items = new Set();
    const declFiles = Object.keys(doc.files).filter((f) => /\.(d\.[mc]?ts|[mc]?tsx?)$/.test(f));
    for (const rel of declFiles) {
      const sf = ts.createSourceFile(`${pkgDir}/${rel}`, doc.files[rel], ts.ScriptTarget.Latest, true);
      const visit = (n) => {
        if (DECL.has(n.kind)) {
          const c = chainOf(n);
          if (c) items.add(`${rel}::${c}`);
        }
        ts.forEachChild(n, visit);
      };
      ts.forEachChild(sf, visit);
    }
    // Reached files: entry subpaths under every resolution family and mode,
    // then relative/self imports, `/// <reference path>` and in-package type
    // references, followed transitively (ts.preProcessFile; no checker).
    const subs = entrySubpaths(doc.files["package.json"]);
    const families = [
      { moduleResolution: ts.ModuleResolutionKind.NodeNext, module: ts.ModuleKind.NodeNext,
        modes: [ts.ModuleKind.ESNext, ts.ModuleKind.CommonJS] },
      { moduleResolution: ts.ModuleResolutionKind.Bundler, module: ts.ModuleKind.ESNext,
        modes: [undefined] },
      { moduleResolution: ts.ModuleResolutionKind.Node10, module: ts.ModuleKind.CommonJS,
        modes: [undefined] },
    ];
    const reached = new Set();
    const queue = [];
    const add = (f) => {
      if (f && f.startsWith(pkgDir + "/") && !reached.has(f)) { reached.add(f); queue.push(f); }
    };
    for (const fam of families) {
      const options = { moduleResolution: fam.moduleResolution, module: fam.module,
        resolveJsonModule: false, allowJs: false };
      for (const mode of fam.modes) {
        for (const sub of subs) {
          const spec = sub === "." ? doc.name : doc.name + sub.slice(1);
          const r = ts.resolveModuleName(spec, `${ROOTP}/__e.ts`, options, host, undefined,
            undefined, mode).resolvedModule;
          if (r) add(r.resolvedFileName);
        }
        // `types`/`typings` for @types-style packages reached via type directives.
        const t = ts.resolveTypeReferenceDirective(doc.name.replace(/^@types\//, ""),
          `${ROOTP}/__e.ts`, Object.assign({ typeRoots: [`${ROOTP}/node_modules/@types`] }, options),
          host).resolvedTypeReferenceDirective;
        if (t && t.resolvedFileName) add(t.resolvedFileName);
      }
      while (queue.length) {
        const f = queue.shift();
        const text = vfs.get(f);
        if (text === undefined || f.endsWith(".json")) continue;
        const info = ts.preProcessFile(text, true, true);
        for (const imp of info.importedFiles) {
          for (const mode of fam.modes) {
            const r = ts.resolveModuleName(imp.fileName, f, options, host, undefined, undefined,
              imp.resolutionMode !== undefined ? imp.resolutionMode : mode).resolvedModule;
            if (r) add(r.resolvedFileName);
          }
        }
        for (const ref of info.referencedFiles) add(path.resolve(path.dirname(f), ref.fileName));
      }
    }
    const reachedRel = [...reached].map((f) => f.slice(pkgDir.length + 1)).sort();
    out[r.release] = { items: [...items].sort(), reached: reachedRel, entries: subs,
      cpu_s: cpu() - t0 };
  }
  fs.writeFileSync(req.out, JSON.stringify(out));
}

function entrySubpaths(manifestText) {
  let manifest;
  try { manifest = JSON.parse(manifestText); } catch (e) { return ["."]; }
  const ex = manifest.exports;
  if (ex === undefined || ex === null || typeof ex === "string" || Array.isArray(ex)) return ["."];
  const keys = Object.keys(ex);
  if (!keys.some((k) => k.startsWith("."))) return ["."];
  return keys.filter((k) => !k.includes("*") && k !== "./package.json" && !k.endsWith("/") &&
    ex[k] !== null).sort();
}

// ------------------------------------------------------------------ indexing

function index() {
  const t0all = cpu();
  const ROOT = req.root;
  const NM = path.join(ROOT, "node_modules");
  const CLIENT = req.mode === "client";

  const conv = ts.convertCompilerOptionsFromJson(req.options, ROOT);
  if (conv.errors.length) {
    throw new Error("invalid compilerOptions: " +
      conv.errors.map((d) => ts.flattenDiagnosticMessageText(d.messageText, "\n")).join("; "));
  }
  const options = Object.assign({}, conv.options, { noEmit: true });
  const LIB_DIR = path.dirname(ts.getDefaultLibFilePath(options));

  // install path -> release, and (client) the virtual node_modules
  const PKGS = new Map();
  for (const p of req.packages) PKGS.set(p.path, p);
  const vfs = new Map();
  const vdirs = new Set();
  let artifactBytes = 0;
  let artifactFiles = 0;
  const t0load = cpu();
  if (CLIENT) {
    vdirs.add(NM);
    for (const p of req.packages) {
      if (!p.artifact) continue;
      const { bytes, doc } = loadArtifact(p.artifact, p.sha256);
      if (doc.release !== `${p.name}@${p.version}`) {
        throw new Error(`artifact for ${p.path} is ${doc.release}, lockfile says ${p.name}@${p.version}`);
      }
      artifactBytes += bytes;
      const base = path.join(ROOT, p.path);
      for (const [rel, text] of Object.entries(doc.files)) {
        const abs = path.join(base, rel);
        vfs.set(abs, text);
        artifactFiles++;
        for (let d = path.dirname(abs); d.length > ROOT.length; d = path.dirname(d)) vdirs.add(d);
      }
      for (let d = base; d.length > ROOT.length; d = path.dirname(d)) vdirs.add(d);
    }
  }
  const loadCpu = cpu() - t0load;

  const underNM = (p) => p === NM || p.startsWith(NM + path.sep);
  const inside = (p) => p === ROOT || p.startsWith(ROOT + path.sep) || p === LIB_DIR ||
    p.startsWith(LIB_DIR + path.sep);
  const phys = (p) => path.join(req.node_modules, path.relative(NM, p));
  const reads = { own: 0, lib: 0, dependency: 0, dependency_bytes: 0, refused: 0 };
  const isFile = (p) => { try { return fs.statSync(p).isFile(); } catch (e) { return false; } };
  const isDir = (p) => { try { return fs.statSync(p).isDirectory(); } catch (e) { return false; } };

  const host = ts.createCompilerHost(options, true);
  host.getCurrentDirectory = () => ROOT;
  host.realpath = (f) => f;
  host.fileExists = (f) => {
    if (underNM(f)) return CLIENT ? vfs.has(f) : isFile(phys(f));
    if (!inside(f)) { reads.refused++; return false; }
    return isFile(f);
  };
  host.directoryExists = (d0) => {
    // TS asks for "<dir>/" when resolving "../"; the disk accepts it, so must the virtual tree.
    const d = d0.length > 1 ? d0.replace(/\/+$/, "") : d0;
    if (underNM(d)) return CLIENT ? vdirs.has(d) : isDir(phys(d));
    if (!inside(d)) return false;
    return isDir(d);
  };
  host.getDirectories = (d0) => {
    const d = d0.length > 1 ? d0.replace(/\/+$/, "") : d0;
    if (underNM(d)) {
      if (CLIENT) {
        const pre = d.endsWith(path.sep) ? d : d + path.sep;
        const out = new Set();
        for (const x of vdirs) if (x.startsWith(pre)) out.add(x.slice(pre.length).split(path.sep)[0]);
        return [...out];
      }
      try {
        return fs.readdirSync(phys(d), { withFileTypes: true }).filter((e) => e.isDirectory())
          .map((e) => e.name);
      } catch (e) { return []; }
    }
    if (!inside(d)) return [];
    try {
      return fs.readdirSync(d, { withFileTypes: true }).filter((e) => e.isDirectory()).map((e) => e.name);
    } catch (e) { return []; }
  };
  host.readFile = (f) => {
    if (underNM(f)) {
      if (CLIENT) return vfs.get(f);
      try {
        const t = fs.readFileSync(phys(f), "utf8");
        reads.dependency++;
        reads.dependency_bytes += Buffer.byteLength(t);
        return t;
      } catch (e) { return undefined; }
    }
    if (!inside(f)) { reads.refused++; return undefined; }
    try {
      const t = fs.readFileSync(f, "utf8");
      if (f.startsWith(LIB_DIR + path.sep)) reads.lib++; else reads.own++;
      return t;
    } catch (e) { return undefined; }
  };
  const area = (f) => (underNM(f) ? "dependency" : f.startsWith(LIB_DIR + path.sep) ? "lib" : "own");
  const parse = { own: 0, dependency: 0, lib: 0 };
  const nfiles = { own: 0, dependency: 0, lib: 0 };
  const parsedBytes = { own: 0, dependency: 0, lib: 0 };
  host.getSourceFile = (f, langOrOpts, onError) => {
    const text = host.readFile(f);
    if (text === undefined) { if (onError) onError("cannot read " + f); return undefined; }
    const t0 = cpu();
    const sf = ts.createSourceFile(f, text, langOrOpts, true);
    const a = area(f);
    parse[a] += cpu() - t0;
    nfiles[a]++;
    parsedBytes[a] += text.length;
    return sf;
  };

  const t0prog = cpu();
  const program = ts.createProgram({ rootNames: req.own, options, host });
  const programCpu = cpu() - t0prog;
  const bind = { own: 0, dependency: 0, lib: 0 };
  for (const sf of program.getSourceFiles()) {
    const t0 = cpu();
    ts.bindSourceFile(sf, options);
    bind[area(sf.fileName)] += cpu() - t0;
  }
  const t0check = cpu();
  const checker = program.getTypeChecker();

  function ownerOf(fileName) {
    const r = path.relative(ROOT, fileName).split(path.sep).join("/");
    const idx = r.lastIndexOf("node_modules/");
    if (idx < 0) return null;
    const rest = r.slice(idx + "node_modules/".length).split("/");
    const n = rest[0].startsWith("@") ? 2 : 1;
    const p = r.slice(0, idx) + "node_modules/" + rest.slice(0, n).join("/");
    return PKGS.has(p) ? p : null;
  }

  function declTarget(decl) {
    const sf = decl.getSourceFile();
    let owner;
    let file;
    if (sf.fileName.startsWith(LIB_DIR + path.sep)) {
      owner = "toolchain";
      file = path.basename(sf.fileName);
    } else if (underNM(sf.fileName)) {
      const o = ownerOf(sf.fileName);
      if (!o) return `other|${path.relative(ROOT, sf.fileName)}`;
      const p = PKGS.get(o);
      owner = `${p.name}@${p.version}`;
      file = path.relative(path.join(ROOT, o), sf.fileName).split(path.sep).join("/");
    } else {
      owner = "own";
      file = path.relative(ROOT, sf.fileName).split(path.sep).join("/");
    }
    const chain = chainOf(decl);
    if (chain === null || chain === "") {
      const a = lineCol(sf, decl.getStart(sf))[0];
      const b = lineCol(sf, decl.end)[0];
      return `${owner}|src:${file}#${a}-${b}`;
    }
    return `${owner}|${file}::${chain}`;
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

  function isDeclName(id) {
    const p = id.parent;
    if (!p) return false;
    // Unlike 00's extractor, member accesses (`w.render`) are references, not
    // expando declarations: type-dependent references are the interesting part.
    if (ts.isPropertyAccessExpression(p) || ts.isQualifiedName(p)) return false;
    try { if (ts.getNameOfDeclaration(p) === id) return true; } catch (e) { /* not a declaration */ }
    return false;
  }

  function idTarget(id) {
    const sym = checker.getSymbolAtLocation(id);
    if (!sym) {
      const p = id.parent;
      if (p && (ts.isTypeReferenceNode(p) || ts.isExpressionWithTypeArguments(p) ||
          (ts.isQualifiedName(p) && p.left === id))) return "unresolved:" + id.text;
      return null;
    }
    const r = resolveAlias(sym);
    if (!r || (!(r.declarations && r.declarations.length) && r.flags === 0)) {
      return "unresolved:" + id.text;
    }
    const out = new Set();
    for (const d of r.declarations || []) out.add(declTarget(d));
    return out.size ? [...out].sort().join(" & ") : null;
  }

  const ownSet = new Set(req.own);
  const refs = [];
  const decls = {};
  let diagnostics = 0;
  const diagCodes = {};
  for (const sf of program.getSourceFiles()) {
    if (!ownSet.has(sf.fileName)) continue;
    const file = path.relative(ROOT, sf.fileName).split(path.sep).join("/");
    const visit = (n) => {
      const kind = DECL.get(n.kind);
      if (kind) {
        const chain = chainOf(n);
        if (chain) {
          let type = null;
          const nameNode = ts.getNameOfDeclaration(n) || n;
          try { type = checker.typeToString(checker.getTypeAtLocation(nameNode)).slice(0, 400); }
          catch (e) { type = "error"; }
          const key = `${file}::${chain}|${kind}`;
          (decls[key] = decls[key] || []).push([lineCol(sf, n.getStart(sf))[0], type]);
        }
      }
      if (n.kind === ts.SyntaxKind.Identifier || n.kind === ts.SyntaxKind.PrivateIdentifier) {
        if (n.flags & ts.NodeFlags.JSDoc || isDeclName(n)) return;
        const t = idTarget(n);
        if (!t) return;
        const start = n.getStart(sf);
        const [line, col] = lineCol(sf, start);
        refs.push([file, line, col, n.end - start, t]);
        return;
      }
      ts.forEachChild(n, visit);
    };
    ts.forEachChild(sf, visit);
    for (const d of program.getSemanticDiagnostics(sf)) {
      diagnostics++;
      diagCodes[d.code] = (diagCodes[d.code] || 0) + 1;
    }
  }
  const checkCpu = cpu() - t0check;
  fs.writeFileSync(req.out, JSON.stringify({
    mode: req.mode, typescript: ts.version, decls, refs, diagnostics, diag_codes: diagCodes,
    timing: { total_cpu_s: cpu() - t0all, artifact_load_cpu_s: loadCpu, program_cpu_s: programCpu,
      parse_cpu_s: parse, bind_cpu_s: bind, check_cpu_s: checkCpu },
    files: nfiles, parsed_chars: parsedBytes, reads,
    artifact_bytes: artifactBytes, artifact_files: artifactFiles,
  }));
}
