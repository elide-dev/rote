"""Round 3, Rust: item-level interface graphs, interface slices and reached-item witnesses.

Producer side only. From a crate's own raw rustdoc JSON:

* **Node** per documented item with a path (`a::b::Name|kind`): a digest over
  its version-free content (ids replaced by `crate|path|kind`, spans, docs and
  links dropped, hygiene ids and attribute spans normalized) with every nested
  item expanded in place: fields, variants, trait items, **all impls of a type
  or trait** (inherent, trait, blanket and synthetic auto-trait impls) with
  their members. A `macro_rules!` node digests its definition's source text
  (rustdoc JSON elides macro bodies) and has edges to the `$crate::` paths it
  names. A module node digests its visible names (direct children, re-exports
  and glob re-exports): the negative entries for glob imports.
* **Edges**: every item another node's content names, by (crate, path).
* **Module table**: per module, name -> targets, for resolving `use` paths.

An **interface slice** of a release R (one producer profile) is the closure,
over the graphs of R's dependencies as documented in R's own producer build, of
everything R names: reference targets, items named in declarations and exports,
external ids in R's raw rustdoc JSON, `use` paths and glob imports in R's
sources (resolved through the module tables), `#[macro_use]` crates. Per
dependency crate the slice publishes the reached keys and a digest of their node
digests. A changed dependency whose node digests over those keys are equal in
the consumer's bound release cannot change R's facts: each node digest covers
the node's outgoing edges, so equal digests mean an equal closure; method and
trait candidates for a type are its impls (in its node) or a trait's impls (in
the trait's node), and by the orphan rule a crate outside the slice cannot add
an impl involving only types and traits R reaches (plan risk 1).
"""

import hashlib
import json
import os
import re

HYGIENE = re.compile(r"(span: [^\"]*?) \(#\d+\)")
ATTR_SPAN = re.compile(r"span: [^\"]*? \(#_\)")
# Attribute traces carry source spans (absolute paths, lines): not interface content.
ANY_SPAN = re.compile(r"[^\s\"(,]*:\d+:\d+: \d+:\d+ \(#\d+\)")
DOLLAR_CRATE = re.compile(r"\$crate((?:\s*::\s*[A-Za-z_][A-Za-z0-9_]*)+)(\s*::\s*\*)?")
NODE_KINDS = {"struct", "enum", "union", "trait", "trait_alias", "function", "type_alias",
              "constant", "static", "macro", "proc_derive", "proc_attribute", "module",
              "extern_type", "primitive"}
EXPAND_SORTED = ("impls", "implementations")
EXPAND_ORDERED = ("variants", "fields", "items", "tuple")
MEMBER_KINDS = ("variant", "struct_field", "assoc_const", "assoc_type")


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def toolchain_crate(ext):
    """An external crate entry of rustdoc JSON that comes from the toolchain sysroot."""
    p = (ext or {}).get("path") or ""
    return "/rustlib/" in p.replace(os.sep, "/")


class Graph:
    """The interface graph of one crate, from its own raw rustdoc JSON."""

    def __init__(self, doc, read_source=None):
        self.doc = doc
        self.index = doc["index"]
        self.paths = doc["paths"]
        root = self.index[str(doc["root"])]
        self.crate = root["name"]
        self.ext = doc["external_crates"]
        self.toolchain = {k for k, e in self.ext.items() if toolchain_crate(e)}
        self.read_source = read_source
        self.nodes = {}       # key -> [digest, sorted edge strings "crate\tpath"]
        self.opaque = set()   # keys whose content names something not documented
        self.mods = {}        # module path (or #id) -> {name: [target "crate\tpath" or "#id"]}
        self.deps = sorted({e["name"] for k, e in self.ext.items() if k not in self.toolchain})
        self.sysroot = sorted({self.ext[k].get("name") for k in self.toolchain})
        self._build()

    # ---------------------------------------------------------------- ids
    def ref(self, iid, edges):
        e = self.paths.get(str(iid))
        if e is not None:
            cid = str(e["crate_id"])
            crate = self.crate if cid == "0" else (self.ext.get(cid) or {}).get("name", "?")
            path = list(e["path"])
            if cid not in self.toolchain:
                p = path[:-1] if e["kind"] in MEMBER_KINDS else path
                edges.add(f"{crate}\t{'::'.join(p)}")
            return f"{crate}|{'::'.join(path)}|{e['kind']}"
        item = self.index.get(str(iid))
        if item is not None:
            return f"local:{item.get('name')}"
        return "?"

    def _vf(self, value, edges):
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k in ("span", "docs", "links"):
                    continue
                if k in ("id", "trait_id", "parent") and isinstance(v, int):
                    out[k] = self.ref(v, edges)
                elif k in EXPAND_SORTED and isinstance(v, list) and \
                        all(isinstance(x, int) for x in v):
                    out[k] = sorted(canonical(self.content(x, edges)) for x in v)
                elif k in EXPAND_ORDERED and isinstance(v, list) and \
                        all(isinstance(x, int) or x is None for x in v):
                    vals = [None if x is None else self.content(x, edges) for x in v]
                    if k == "items":
                        vals = sorted(vals, key=canonical)
                    out[k] = vals
                else:
                    out[k] = self._vf(v, edges)
            return out
        if isinstance(value, list):
            return [self._vf(v, edges) for v in value]
        return value

    def content(self, iid, edges):
        item = self.index.get(str(iid))
        if item is None:
            return {"ref": self.ref(iid, edges)}
        inner = item.get("inner") or {}
        kind = next(iter(inner), None)
        out = {"name": item.get("name"), "visibility": item.get("visibility"),
               "attrs": item.get("attrs"), "deprecation": item.get("deprecation"),
               "kind": kind}
        if kind == "module":
            out["inner"] = {"module": self._module_key(iid)}
        elif kind == "macro":
            out["inner"] = {"macro": self._macro_text(item)}
        else:
            out["inner"] = self._vf(inner.get(kind), edges)
        return out

    def _macro_text(self, item):
        sp = item.get("span")
        text = None
        if sp and self.read_source:
            text = self.read_source(sp["filename"], sp["begin"], sp["end"])
        return text if text is not None else ["?unreadable", (item.get("inner") or {}).get("macro")]

    # ---------------------------------------------------------------- modules
    def _module_key(self, iid):
        e = self.paths.get(str(iid))
        if e is not None and str(e["crate_id"]) == "0":
            return "::".join(e["path"])
        return f"#{iid}"

    def _target(self, iid):
        """(`crate\tpath` or `crate\t#id`, kind) of a module child or use target."""
        e = self.paths.get(str(iid))
        if e is not None:
            cid = str(e["crate_id"])
            if cid in self.toolchain:
                return None, e["kind"]
            crate = self.crate if cid == "0" else (self.ext.get(cid) or {}).get("name", "?")
            return f"{crate}\t{'::'.join(e['path'])}", e["kind"]
        item = self.index.get(str(iid))
        if item is not None:
            kind = next(iter(item.get("inner") or {}), None)
            if kind == "module":
                return f"{self.crate}\t#{iid}", kind
        return "?", None

    def _expanded(self, mk, seen=None):
        """A module's visible names with globs of undocumented local modules merged."""
        seen = set() if seen is None else seen
        if mk in seen:
            return {}
        seen.add(mk)
        out = {}
        for n, ts in self.mods.get(mk, {}).items():
            for t, kind in ts:
                if n == "*" and t.startswith(f"{self.crate}\t#"):
                    for n2, ts2 in self._expanded(t.partition("\t")[2], seen).items():
                        out.setdefault(n2, set()).update(ts2)
                else:
                    out.setdefault(n, set()).add((t, kind))
        return out

    def _build(self):
        idx = self.index
        raw = {}
        for k, item in idx.items():
            inner = item.get("inner") or {}
            if "module" not in inner:
                continue
            names = {}
            for c in inner["module"].get("items") or ():
                ci = idx.get(str(c))
                if ci is None:
                    continue
                cin = ci.get("inner") or {}
                if "use" in cin:
                    u = cin["use"]
                    t, kind = self._target(u["id"]) if u.get("id") is not None else ("?", None)
                    if t is None:
                        continue
                    names.setdefault("*" if u.get("is_glob") else u["name"], set()).add((t, kind))
                elif ci.get("name"):
                    t, kind = self._target(c)
                    if t is None:
                        continue
                    if t == "?":
                        kind = next(iter(cin), None)
                        t = f"{self.crate}\t{self._module_key(k)}::{ci['name']}"
                    names.setdefault(ci["name"], set()).add((t, kind))
            raw[self._module_key(k)] = names
        self.mods = raw
        exp = {mk: self._expanded(mk) for mk in raw}
        macros = []
        self.mods = {mk: {n: sorted(t for t, _ in ts) for n, ts in names.items()}
                     for mk, names in exp.items()}
        for k, e in self.paths.items():
            if str(e["crate_id"]) != "0" or e["kind"] not in NODE_KINDS or k not in idx:
                continue
            key = f"{'::'.join(e['path'])}|{e['kind']}"
            edges = set()
            if e["kind"] == "module":
                names = exp.get("::".join(e["path"]), {})
                content = {"names": {n: sorted(t for t, _ in ts) for n, ts in names.items()}}
                for n, ts in names.items():
                    for t, kind in ts:
                        if t == "?":
                            continue
                        if n == "*" or kind in ("trait", "trait_alias"):
                            edges.add(t)
            else:
                content = self.content(k, edges)
                if e["kind"] == "macro" and "macro" in content["inner"]:
                    text = content["inner"]["macro"]
                    if not isinstance(text, str):
                        self.opaque.add(key)
                    else:
                        macros.append((key, text))
            text = canonical(content)
            text = ANY_SPAN.sub("_span", text)
            if '"?"' in text or "\t?" in text:
                self.opaque.add(key)
            edges.discard("?")
            self.nodes[key] = [_digest(text), sorted(edges)]
        self.by_path = {}
        for key in self.nodes:
            self.by_path.setdefault(key.rpartition("|")[0], []).append(key)
        # `$crate::` paths a macro's expansion names (resolved once every node exists).
        for key, text in macros:
            for segs, _ in dollar_crate_paths(text):
                got = resolve({self.crate: self}, self.crate, segs)
                if got is None:
                    self.opaque.add(key)
                else:
                    self.nodes[key][1] = sorted(set(self.nodes[key][1]) | got)

    def keys_for(self, path):
        return self.by_path.get(path) or ()

    def to_json(self):
        return {"crate": self.crate, "nodes": self.nodes, "opaque": sorted(self.opaque),
                "mods": self.mods, "deps": self.deps, "sysroot": self.sysroot}


class Loaded:
    """A published graph (to_json form) with lookups."""

    def __init__(self, d):
        self.crate = d["crate"]
        self.nodes = d["nodes"]
        self.opaque = set(d.get("opaque") or ())
        self.mods = d.get("mods") or {}
        self.deps = d.get("deps") or []
        self.sysroot = d.get("sysroot")
        self.by_path = {}
        for key in self.nodes:
            self.by_path.setdefault(key.rpartition("|")[0], []).append(key)

    def keys_for(self, path):
        return self.by_path.get(path) or ()


TYPE_KINDS = ("enum", "struct", "union", "trait", "type_alias", "trait_alias")


def _children(graphs, crate, mod, seen):
    """Visible names of a module: {name: [targets]}, globs of other crates expanded."""
    g = graphs.get(crate)
    if g is None or (crate, mod) in seen:
        return None if g is None else {}
    seen.add((crate, mod))
    names = g.mods.get(mod)
    if names is None:
        return None
    out = {n: list(ts) for n, ts in names.items() if n != "*"}
    for t in names.get("*", ()):
        if t == "?":
            return None
        c, _, p = t.partition("\t")
        gg = graphs.get(c)
        if gg is None:
            return None
        if p in gg.mods:
            sub = _children(graphs, c, p, seen)
            if sub is None:
                return None
            for n, ts in sub.items():
                out.setdefault(n, []).extend(ts)
        elif not any(f"{p}|{k}" in gg.nodes for k in TYPE_KINDS):
            return None
        # a glob over an enum's variants adds variant names, reached through the enum
    return out


def resolve(graphs, crate, segs):
    """Targets (`crate\tpath`) that the path `crate::segs` names, through the module tables.

    None when a step cannot be resolved (an undocumented item, or a crate
    without a graph): the caller treats the crate as unwitnessed."""
    g = graphs.get(crate)
    if g is None or crate not in g.mods:
        return None
    cur, terminal = {f"{crate}\t{crate}"}, set()
    for seg in segs:
        nxt = set()
        for t in cur:
            c, _, p = t.partition("\t")
            gg = graphs.get(c)
            if gg is None:
                return None
            if p in gg.mods:
                ch = _children(graphs, c, p, set())
                if ch is None:
                    return None
                nxt.update(ch.get(seg, ()))
            elif any(f"{p}|{k}" in gg.nodes for k in TYPE_KINDS):
                terminal.add(t)  # the rest names a variant or associated item
            else:
                return None
        if "?" in nxt:
            return None
        if not nxt:
            return terminal or None
        cur = nxt
    return terminal | {t for t in cur if "\t#" not in t}


def dollar_crate_paths(text):
    """[(segments, glob)] of every `$crate::a::b` path in macro source text."""
    out = []
    for m in DOLLAR_CRATE.finditer(text):
        segs = [s.strip() for s in m[1].split("::") if s.strip()]
        out.append((segs, bool(m[2])))
    return out


# ------------------------------------------------------------------ use scan

_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_STRING = re.compile(r"r(#*)\"(?:.|\n)*?\"\1|b?\"(?:\\.|[^\"\\])*\"|b?'(?:\\.|[^'\\])'")
_USE = re.compile(r"(?:\A|(?<=[;{}\]]))\s*(?:pub\s*(?:\([^)]*\))?\s*)?use\s+([^;]*);", re.S)
_EXTERN = re.compile(r"(#\s*\[\s*macro_use\s*\]\s*)?extern\s+crate\s+([A-Za-z_][A-Za-z0-9_]*)"
                     r"(?:\s+as\s+([A-Za-z_][A-Za-z0-9_]*))?\s*;")


def strip_source(text):
    text = _COMMENT.sub(" ", text)
    return _STRING.sub('""', text)


def _expand_tree(tree, prefix, out):
    tree = tree.strip()
    if not tree:
        return
    # split top-level commas
    depth, start, parts = 0, 0, []
    for i, c in enumerate(tree):
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(tree[start:i])
            start = i + 1
    parts.append(tree[start:])
    if len(parts) > 1:
        for p in parts:
            _expand_tree(p, prefix, out)
        return
    t = parts[0].strip()
    if "{" in t:
        head, _, rest = t.partition("{")
        inner = rest[:rest.rfind("}")]
        head = head.strip().rstrip(":").strip()
        segs = prefix + [s.strip() for s in head.split("::") if s.strip()]
        _expand_tree(inner, segs, out)
        return
    t = re.sub(r"\s+as\s+[A-Za-z_][A-Za-z0-9_]*$", "", t).strip()
    segs = prefix + [s.strip() for s in t.split("::") if s.strip()]
    if segs and segs[-1] == "*":
        out.append((segs[:-1], True))
    elif segs and segs[-1] == "self":
        out.append((segs[:-1], False))
    elif segs:
        out.append((segs, False))


def scan_uses(text):
    """([(segments, glob)] of every `use` path, {alias: crate}, [macro_use crates]) in source text."""
    s = strip_source(text)
    uses = []
    for m in _USE.finditer(s):
        tree = m[1].strip()
        if tree.startswith("::"):
            tree = tree[2:]
        _expand_tree(tree, [], uses)
    aliases, macro_use = {}, []
    for m in _EXTERN.finditer(s):
        if m[3]:
            aliases[m[3]] = m[2]
        if m[1]:
            macro_use.append(m[2])
    return uses, aliases, macro_use


# ------------------------------------------------------------------ slices

def slice_of(start, graphs, unavailable_ok=()):
    """Close `start` ({(crate, path or key)}) over `graphs` ({crate: Loaded}).

    Returns ({crate: sorted keys}, unwitnessed crates, reasons). A crate is
    unwitnessed when a start item or reached edge names something its graph does
    not document (or it has no graph): its items, and those of its dependencies,
    are not known."""
    reached, unw, reasons = {}, set(), {}
    stack = list(start)
    seen = set()
    while stack:
        crate, path = stack.pop()
        if (crate, path) in seen:
            continue
        seen.add((crate, path))
        g = graphs.get(crate)
        if g is None:
            if crate not in unavailable_ok:
                unw.add(crate)
                reasons.setdefault(crate, "no graph")
            continue
        keys = [path] if "|" in path and path in g.nodes else list(g.keys_for(path))
        if not keys:
            # Another crate's view of the item's path (a re-export): resolve it
            # through the module tables of the crate the path starts in.
            segs = path.split("::")
            first = segs[0] if segs[0] in graphs else crate
            got = resolve(graphs, first, segs[1:] if segs[0] == first else segs)
            got = {t for t in got or () if t != f"{crate}\t{path}"}
            if not got:
                unw.add(crate)
                reasons.setdefault(crate, f"not documented: {path}")
            for t in got:
                c, _, p = t.partition("\t")
                stack.append((c, p))
            continue
        for k in keys:
            if k in reached.setdefault(crate, set()):
                continue
            reached[crate].add(k)
            if k in g.opaque:
                unw.add(crate)
                reasons.setdefault(crate, f"opaque: {k}")
            for e in g.nodes[k][1]:
                c, _, p = e.partition("\t")
                stack.append((c, p))
    return {c: sorted(ks) for c, ks in reached.items()}, unw, reasons


def slice_digest(keys, node_digest):
    """Digest of a slice's keys under one graph (`node_digest(key)` -> digest or None)."""
    h = hashlib.sha256()
    for k in keys:
        h.update(f"{k}={node_digest(k)}\n".encode())
    return h.hexdigest()[:16]
