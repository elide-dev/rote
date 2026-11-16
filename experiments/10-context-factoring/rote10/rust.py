"""Rust/Cargo adapter: experiment 00's release-identity facts, consumer and producer.

Inputs (read-only): `00-useful-coverage/build/facts/<project>/<config>/units.json`
(consumer configurations) and `00-useful-coverage/build/producer/facts/<release>/
<profile>/units.json` (producer profiles). A context is one documented registry
unit (`tool == rustdoc`, `release_facts` present). Its facts file is
`<key>.release.json.zst`: every exact key already replaced by the keyed unit's
`name@version` (`release-identity-v1`), so no rustdoc id or context key remains.
"""

import glob
import json
import os
import re
from compression import zstd

from . import core, paths

PARTS = ("declarations", "exports", "unresolved_exports", "references")
ITEM_PARTS = ("declarations", "exports", "unresolved_exports")
FEATURE = 'feature="'
# A release identity `name@version` (crates.io names; semver version).
RELEASE = re.compile(r"(?<![A-Za-z0-9_.@-])([A-Za-z0-9_-]+)@(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]*)?)")
# html_root_url links carry the dependency's own version string.
DOCS_RS = re.compile(r"(https://docs\.rs/[A-Za-z0-9_-]+/)(\d[^/]*)/")
ASSOC = re.compile(r"#(method|tymethod|associatedtype|associatedconstant)\.")
# rustdoc prints `CfgAttrTrace` attributes with span syntax-context ids, which
# number macro expansions in compilation order: an extractor artifact.
HYGIENE = re.compile(r"(span: [^\"]*?) \(#\d+\)")
# 00 names impl members `impl:<trait>:for:<hash>`, hashing the release-named
# target type; the hash cannot be re-slotted from the facts.
IMPL_FOR = re.compile(r":for:[0-9a-f]{16}")
# Interface digests compare one item across releases: the source position a
# CfgAttrTrace span names is release-local (path and line), not signature.
ATTR_SPAN = re.compile(r"span: [^\"]*? \(#_\)")
NORMALIZED = {}


def root():
    return paths.EXP00 / "build"


def require():
    missing = [p for p in (root() / "facts", root() / "producer" / "facts",
                           root() / "producer" / "plan.json") if not p.exists()]
    if missing:
        raise SystemExit("rust: missing experiment 00 inputs " +
                         ", ".join(str(paths.rel(p)) for p in missing) +
                         "; run `make -C experiments/00-useful-coverage build run "
                         "ECOSYSTEMS=`")


def slotify(text):
    """Replace every release identity with its import slot (`name@*`)."""
    return DOCS_RS.sub(r"\1*/", RELEASE.sub(r"\1@*", text))


def release_of_target(target):
    """(slot, version) of a reference target's owner, or None for non-release owners."""
    owner, _, url = target.partition("|")
    m = RELEASE.fullmatch(owner)
    if m:
        return m[1], m[2]
    if owner == "url":
        d = re.match(r"https://docs\.rs/([A-Za-z0-9_-]+)/(\d[^/]*)/", url)
        if d:
            return d[1], "docs.rs:" + d[2]
    return None


def url_item(url):
    """Item path named by a rustdoc URL (`a/b/struct.X.html#method.f` -> `a::b::X::f`)."""
    page, _, frag = url.partition("#")
    if page.startswith("src:"):
        return None
    if page.startswith("https://docs.rs/"):
        parts = page[len("https://docs.rs/"):].split("/")
        page = "/".join(parts[2:])
    segs = page.split("/")
    last = segs[-1]
    if not last.endswith(".html"):
        return None
    if last == "index.html":
        path = segs[:-1]
    else:
        _, _, name = last[:-len(".html")].partition(".")
        path = segs[:-1] + [name]
    if frag and "." in frag:
        path.append(frag.split(".", 1)[1])
    return "::".join(path)


def syntax(target, line_text, col):
    """Reference syntax class from the source text at the site."""
    if line_text is None:
        return "unknown (no source)"
    before = line_text[:col].rstrip()
    dotted = before.endswith(".") and not before.endswith("..")
    if ASSOC.search(target):
        return "method call (type-dependent)" if dotted else \
            "associated path (type-relative)"
    if "#structfield." in target and dotted:
        return "field access (type-dependent)"
    return "path"


# ------------------------------------------------------------------ contexts

class Ctx:
    def __init__(self, source, label, facts_path, row, by_key, src_dir):
        self.source, self.label, self.facts_path, self.row = source, label, facts_path, row
        self.src_dir = src_dir
        m = row["material"]
        cfgs = m.get("cfgs") or []
        ident = {k: r.get("release_identity") or _ident(r["package"], r["crate"])
                 for k, r in by_key.items()}
        names = row.get("extern_names") or [""] * len(row["externs"])
        deps = sorted((n, ident.get(k, k)) for n, k in zip(names, row["externs"]))
        pks = sorted((n, ident.get(k, k), (by_key.get(k) or {}).get("projected_key", k))
                     for n, k in zip(names, row["externs"]))
        self.slots = {}
        for _, idt in deps:
            mm = RELEASE.fullmatch(idt)
            if mm:
                self.slots[mm[1]] = mm[2]
        self.all_deps = tuple(map(tuple, deps))
        self.all_dep_contexts = tuple(map(tuple, pks))
        self.dims = {
            "features": tuple(sorted(c for c in cfgs if c.startswith(FEATURE))),
            "target": row["target"],
            "build_cfgs": tuple(sorted(c for c in cfgs if not c.startswith(FEATURE))),
            "generated": (m.get("out_dir_digest"),
                          tuple(sorted((k, v) for k, v in (m.get("env") or {}).items()
                                       if not k.startswith("CARGO_") and k != "OUT_DIR"))),
            "env_reads": tuple(sorted(m.get("env_deps") or ())),
            "dep_versions": tuple(map(tuple, deps)),
            "dep_contexts": tuple(map(tuple, pks)),
            "side": source,
        }


def _slot(ident):
    m = RELEASE.fullmatch(ident)
    return m[1] if m else ident


def _ident(package, crate):
    if package.get("kind") == "registry":
        return f"{package['name']}@{package['version']}"
    return f"{package.get('kind')}:{crate}"


def _src_dir(row):
    src = (row["material"].get("sources") or [None])[0]
    if not src or not src.startswith("$REGISTRY/"):
        return None
    return str(root() / "cargo-home" / "registry" / "src" / os.path.dirname(src[len("$REGISTRY/"):]))


def contexts():
    """{release: [Ctx]} over consumer configurations and producer profiles."""
    out = {}
    for f in sorted(glob.glob(str(root() / "facts" / "*" / "*" / "units.json"))):
        d = json.loads(open(f).read())
        by_key = {r["key"]: r for r in d["units"]}
        for r in d["units"]:
            if r["tool"] == "rustdoc" and r.get("release_facts") \
                    and r["package"].get("kind") == "registry":
                out.setdefault(r["release_identity"], []).append(
                    Ctx("consumer", f"{d['project']}/{d['config']}",
                        os.path.join(os.path.dirname(f), r["release_facts"]), r, by_key,
                        _src_dir(r)))
    for f in sorted(glob.glob(str(root() / "producer" / "facts" / "*" / "*" / "units.json"))):
        rid = os.path.basename(os.path.dirname(os.path.dirname(f)))
        pid = os.path.basename(os.path.dirname(f))
        d = json.loads(open(f).read())
        by_key = {r["key"]: r for r in d["units"]}
        for r in d["units"]:
            if r["tool"] == "rustdoc" and r.get("release_facts") \
                    and r.get("release_identity") == rid:
                out.setdefault(rid, []).append(
                    Ctx("producer", pid, os.path.join(os.path.dirname(f), r["release_facts"]),
                        r, by_key, _src_dir(r)))
    return out


def dims_for(ctxs, per_context=None, rid=None):
    """Dimensions in priority order, plus groups; dependency slots per release."""
    slots = sorted({s for c in ctxs for s in c.slots})
    common = {s for s in slots if all(s in c.slots for c in ctxs)}
    for c in ctxs:
        for s in slots:
            c.dims[f"dep_present:{s}"] = s in c.slots
            c.dims[f"dep:{s}"] = c.slots.get(s)
        # Version and context dimensions cover only dependencies present in
        # every context; presence itself is the dep_present condition.
        c.dims["dep_versions"] = tuple(d for d in c.all_deps if _slot(d[1]) in common)
        c.dims["dep_contexts"] = tuple(d for d in c.all_dep_contexts if _slot(d[1]) in common)
    cond = [core.Dim("features", "condition"), core.Dim("target", "condition"),
            core.Dim("build_cfgs", "condition")]
    cond += [core.Dim(f"dep_present:{s}", "condition") for s in slots]
    dep = [core.Dim(f"dep:{s}", "dependency") for s in slots]
    dep += [core.Dim("dep_versions", "dependency"), core.Dim("dep_contexts", "dependency")]
    other = [core.Dim("generated", "generated"), core.Dim("env_reads", "environment")]
    dims = cond + dep + other
    cnames = [d.name for d in cond]
    dnames = [d.name for d in dep]
    groups = [("features+target+build_cfgs", "condition", cnames),
              ("dependency versions+contexts", "dependency", dnames),
              ("condition+dependency", "condition+dependency", cnames + dnames),
              ("condition+dependency+generated+env", "condition+dependency+other",
               cnames + dnames + ["generated", "env_reads"])]
    basic = ["features", "target", "build_cfgs"]
    pairs = [(a, b) for i, a in enumerate(basic) for b in basic[i + 1:]]
    pairs += [(a, b) for a in basic + ["generated", "env_reads"]
              for b in ("dep_versions", "dep_contexts")]
    return dims, groups, ["side"], pairs


# ------------------------------------------------------------------ facts

def load(path):
    with open(path, "rb") as h:
        return json.loads(zstd.decompress(h.read()))


IMPL_LISTS = ("impls", "implementations", "blanket_impls", "synthetic_impls")


def _drop_impls(value):
    if isinstance(value, dict):
        return {k: _drop_impls(v) for k, v in value.items() if k not in IMPL_LISTS}
    if isinstance(value, list):
        return [_drop_impls(v) for v in value]
    return value


def iface_digest(fact):
    """Signature-level content of a declaration in slot form (no docs, span, links).

    Impl lists are left out: an impl is its own item, and a struct's list of
    impls changes with features (derives behind cfg_attr) without changing
    what a path reference to the struct binds to.
    """
    text = core.canonical({k: _drop_impls(fact.get(k))
                           for k in ("kind", "signature", "attrs", "deprecation")})
    text = ATTR_SPAN.sub("span: _", HYGIENE.sub(r"\1 (#_)", text))
    return core.digest(IMPL_FOR.sub(":for:#", slotify(text)))


def decompose(facts):
    """{part: {identity: (raw, slot)}} plus the interface table {path: digest}."""
    out = {}
    decl, table = {}, {}
    for key, fact in (facts.get("declarations") or {}).items():
        span = fact.get("span") or {}
        ident = f"{fact['path']}|{fact['kind']}|{span.get('file')}:{(span.get('begin') or [None])[0]}"
        text = core.canonical(fact)
        clean = HYGIENE.sub(r"\1 (#_)", text)
        if clean != text:
            NORMALIZED["CfgAttrTrace span hygiene ids"] = \
                NORMALIZED.get("CfgAttrTrace span hygiene ids", 0) + 1
        strict = slotify(clean)
        decl[ident] = (core.digest(clean.encode()), core.digest(IMPL_FOR.sub(":for:#", strict).encode()),
                       core.digest(strict.encode()))
        table.setdefault(fact["path"], set()).add(iface_digest(fact))
    out["declarations"] = decl
    exp = {}
    for key, fact in (facts.get("exports") or {}).items():
        text = core.canonical(fact)
        exp[key] = (core.digest(text.encode()), core.digest(slotify(text).encode()))
    out["exports"] = exp
    unr = {}
    for fact in facts.get("unresolved_exports") or []:
        text = core.canonical(fact)
        unr[slotify(text)] = (core.digest(text.encode()), core.digest(slotify(text).encode()))
    out["unresolved_exports"] = unr
    refs = facts.get("references")
    if refs is not None:
        rmap = {}
        for r in refs:
            site = f"{r['file']}:{r['line']}:{r['col']}:{r['len']}"
            sym = slotify(r["target"])
            ident = f"{site}>{sym}"
            n = 1
            while ident in rmap:
                n += 1
                ident = f"{site}>{sym}~{n}"
            rmap[ident] = (r["target"], sym)
        out["references"] = rmap
    return out, table


class Source:
    """Lazy source lines of one release, for syntax classification."""

    def __init__(self, src_dir):
        self.src_dir, self.cache = src_dir, {}

    def line(self, file, line):
        if self.src_dir is None or file.startswith("$"):
            return None
        if file not in self.cache:
            try:
                with open(os.path.join(self.src_dir, file), encoding="utf-8") as h:
                    self.cache[file] = h.read().split("\n")
            except OSError:
                self.cache[file] = None
        lines = self.cache[file]
        if lines is None or line - 1 >= len(lines):
            return None
        return lines[line - 1]


def edge_info(ident, raw_values, source, rid):
    """Dependency edge description: (slot, item, syntax) or None if not into a dependency."""
    site, _, sym = ident.partition(">")
    raws = [v for v in raw_values if v is not None]
    owner = release_of_target(raws[0]) if raws else None
    if owner is None:
        return None
    slot = owner[0]
    if slot == release_id(rid)[0]:
        return None  # a reference into the release itself
    url = raws[0].partition("|")[2]
    file, line, col, _ = site.rsplit(":", 3)
    text = source.line(file, int(line))
    kind = "html_root_url link" if raws[0].startswith("url|") else \
        syntax(raws[0], text, int(col))
    versions = sorted({release_of_target(v)[1] for v in raws if release_of_target(v)})
    return {"slot": slot, "item": url_item(url), "syntax": kind, "versions": versions}


def release_id(rid):
    m = RELEASE.fullmatch(rid)
    return (m[1], m[2]) if m else (rid, "")


# ------------------------------------------------------------------ adapter API

NAME = "rust"
EDGE_PART = "references"


def load_facts(ctx):
    return load(ctx.facts_path)


def source(ctxs):
    return Source(next((c.src_dir for c in ctxs if c.src_dir), None))


def iface_group(ctx):
    """Interface tables are compared per target triple."""
    return ctx.dims["target"]
