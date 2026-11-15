"""Exact context keys for npm dependency units: npm-context-v1.

A unit is one installed package instance whose declarations the program
loads. Its key is the digest of:

  * package identity: name, version, lockfile integrity, admission kind;
  * compiler identity (TypeScript version);
  * semantic compiler options, as the compiler resolved them (enums to
    numbers, `lib` to file names), with machine paths replaced by `$ROOT`;
    options in NON_SEMANTIC (emit, output and diagnostics only) are dropped,
    every other option is kept, including unknown ones;
  * the structural keys of every unit its entry-reachable files resolve an
    import, augmentation, type reference or path reference to, labeled by
    specifier (recursively; a dependency cycle is keyed as one strongly
    connected component);
  * the program's global environment: the lib files plus the structural keys
    of every unit that declares globals, augments a module, declares an
    ambient module or a UMD global. In TypeScript every file of a program
    shares one global scope, so any such unit can change what a name in any
    other unit resolves to.

The structural key (`skey`) is everything except the environment; the key is
the digest of skey and environment. Install paths never enter a key.
"""

import hashlib
import json

SCHEME = "npm-context-v1"

# Options that only affect emit, output placement or diagnostics. Dropping one
# can only merge contexts whose facts are equal; everything else splits.
NON_SEMANTIC = frozenset({
    "noEmit", "outDir", "rootDir", "sourceMap", "inlineSources", "inlineSourceMap",
    "declaration", "declarationMap", "emitDeclarationOnly", "declarationDir", "removeComments",
    "pretty", "noUnusedLocals", "noUnusedParameters", "noImplicitReturns",
    "noFallthroughCasesInSwitch", "forceConsistentCasingInFileNames", "skipLibCheck",
    "skipDefaultLibCheck", "incremental", "composite", "tsBuildInfoFile", "ignoreDeprecations",
    "emitDecoratorMetadata", "erasableSyntaxOnly", "isolatedModules", "verbatimModuleSyntax",
    "noErrorTruncation", "listFiles", "diagnostics", "extendedDiagnostics", "newLine",
    "importHelpers", "noEmitHelpers", "noEmitOnError", "sourceRoot", "mapRoot",
    "allowUnreachableCode", "allowUnusedLabels", "noImplicitOverride",
    "noPropertyAccessFromIndexSignature", "configFilePath",
})


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def h(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def normalize(value, root):
    if isinstance(value, str):
        return value.replace(root, "$ROOT")
    if isinstance(value, list):
        return [normalize(v, root) for v in value]
    if isinstance(value, dict):
        return {k: normalize(v, root) for k, v in value.items()}
    return value


def semantic_options(resolved, root):
    return {k: normalize(v, root) for k, v in sorted(resolved.items()) if k not in NON_SEMANTIC}


def sccs(nodes, edges):
    """Tarjan's algorithm, iterative. Components come out in reverse topological order."""
    index, low, on, stack, out = {}, {}, set(), [], []
    counter = 0
    for start in nodes:
        if start in index:
            continue
        work = [(start, iter(edges.get(start, ())))]
        index[start] = low[start] = counter
        counter += 1
        stack.append(start)
        on.add(start)
        while work:
            v, it = work[-1]
            advanced = False
            for w in it:
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on.add(w)
                    work.append((w, iter(edges.get(w, ()))))
                    advanced = True
                    break
                if w in on:
                    low[v] = min(low[v], index[w])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                out.append(sorted(comp))
    return out


def identity(pkg):
    return {"name": pkg["name"], "version": pkg["version"], "integrity": pkg.get("integrity"),
            "kind": pkg["kind"]}


def compute(units, packages, compiler, options, lib_files):
    """Keys for one program.

    units: {path: {"externs": [(label, [paths])], "ambient": [...]}}
    packages: {path: install record row}
    Returns {path: {"skey", "key", "material", "component_size"}}, env digest, env material.
    """
    base = {"scheme": SCHEME, "compiler": compiler, "options": options}
    edges = {p: sorted({t for _, ts in u["externs"] for t in ts if t in units})
             for p, u in units.items()}
    ident = {p: identity(packages[p]) for p in units}
    skey = {}
    material = {}
    sizes = {}
    for comp in sccs(sorted(units), edges):
        members = set(comp)
        if len({canonical(ident[p]) for p in comp}) != len(comp):
            raise SystemExit(f"cycle with duplicate package identities: {comp}")
        rows = []
        for p in comp:
            internal, external = [], []
            for label, targets in units[p]["externs"]:
                for t in targets:
                    if t in members:
                        internal.append([label, h(ident[t])])
                    elif t in skey:
                        external.append([label, skey[t]])
                    else:
                        external.append([label, "unproduced:" + t.rsplit("node_modules/", 1)[-1]])
            rows.append({"package": ident[p], "internal": sorted(internal),
                         "externs": sorted(external)})
        if len(comp) == 1:
            m = dict(base, **rows[0])
            material[comp[0]] = m
            skey[comp[0]] = h(m)
            sizes[comp[0]] = 1
            continue
        digest = h(dict(base, component=sorted(rows, key=lambda r: canonical(r))))
        for p, row in zip(comp, rows):
            material[p] = dict(base, component=digest, **row)
            skey[p] = h({"component": digest, "member": ident[p]})
            sizes[p] = len(comp)
    contributors = sorted(skey[p] for p, u in units.items() if u["ambient"])
    env_material = {"scheme": SCHEME, "compiler": compiler, "options": options,
                    "lib": sorted(lib_files), "contributors": contributors}
    env = h(env_material)
    out = {}
    for p in units:
        out[p] = {"skey": skey[p], "key": h({"skey": skey[p], "env": env}),
                  "material": dict(material[p], env=env), "component_size": sizes[p]}
    return out, env, env_material
