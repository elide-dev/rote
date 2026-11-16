"""Rust (crates.io): intrinsic shards, condition classes, interface tables, witnesses, binder.

Producer side (`build`), from experiment 00's producer-backfill store only
(`00-useful-coverage/build/producer/{plan.json,facts,runs}` and the registry
sources the producer unpacked under `build/cargo-home/registry/src`):

* **Intrinsic shard** per release: the union of the release's facts over every
  producer profile, in slot form (every `name@version` replaced by its import
  slot `name@~<semver-compatible prefix>`), each distinct value stored once
  with the set of profile condition classes it occurs in.
* **Condition class** of a (release, configuration): the release's features
  projected onto the feature names its build can observe (string literals
  `feature = "x"` in its own library sources and in the sources of every
  dependency that exports macros), the target triple, build-script outputs
  (non-feature cfgs, OUT_DIR digest, rustc-env), env reads, its own compiler
  inputs and the toolchain. Two configurations in the same class compile the
  same source text under the same cfg evaluation.
* **Interface table** per (release, profile): signature-level digests of the
  public declarations and exports (impl lists with masked hashes), plus every
  local impl item from the raw rustdoc JSON in version-free structural form.
* **Witnesses** per reference: syntax class from the release's own source
  (type-dependent: method call, field access, type-relative path; or path),
  the macro-invoking files per slot, and the slots whose versions enter impl
  member hashes.

Client side (`bind`): table lookups only. See the README for the rules.
"""

import functools
import glob
import json
import os
import re
import tomllib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

from . import common, rust_graph

NAME = "rust"
ROOT = common.EXP00 / "build"
OUT = common.BUILD / "rust"
SHARDS = OUT / "shards"
CLIENTS = OUT / "clients"
TABLES = OUT / "tables"
GRAPHS = OUT / "graphs"
SLICES = OUT / "slices"
PAIRWISE = OUT / "pairwise"
MAKE = "make -C experiments/00-useful-coverage build run ECOSYSTEMS="

RELEASE = re.compile(r"(?<![A-Za-z0-9_.@~-])([A-Za-z0-9_-]+)@(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]*)?)")
SLOT = re.compile(r"(?<![A-Za-z0-9_.@~-])([A-Za-z0-9_-]+)@~([0-9A-Za-z.+-]+?)(?=[|\"\s/#:,\]})]|$)")
HYGIENE = re.compile(r"(span: [^\"]*?) \(#\d+\)")
IMPL_FOR = re.compile(r":for:[0-9a-f]{16}")
ATTR_SPAN = re.compile(r"span: [^\"]*? \(#_\)")
FEATURE_LIT = re.compile(r"feature\s*=\s*\"([^\"]+)\"")
HTML_ROOT = re.compile(r"html_root_url\s*=\s*\"([^\"]+)\"")
DOCS_RS = re.compile(r"^url\|(https://docs\.rs/([A-Za-z0-9_-]+)/([^/]+)/)(.*)$")
ASSOC = re.compile(r"#(method|tymethod|associatedtype|associatedconstant)\.")
MACRO_PAGE = re.compile(r"(?:^|/)(macro|derive|attr)\.[A-Za-z0-9_]+\.html")
FEATURE = 'feature="'
TOOLCHAIN_CRATES = {"core", "alloc", "std", "proc_macro", "test", "compiler_builtins",
                    "panic_unwind", "panic_abort", "unwind", "std_detect", "rustc_std_workspace_core"}
URL_KIND = {"struct": "struct", "enum": "enum", "trait": "trait", "fn": "function",
            "type": "type_alias", "constant": "constant", "static": "static", "macro": "macro",
            "union": "union", "traitalias": "trait_alias", "derive": "proc_derive",
            "attr": "proc_attribute", "primitive": "primitive"}


def require():
    common.require([ROOT / "facts", ROOT / "producer" / "facts", ROOT / "producer" / "plan.json",
                    ROOT / "producer" / "runs", ROOT / "cargo-home" / "registry" / "src"], MAKE)


@functools.cache
def src_root():
    found = sorted(glob.glob(str(ROOT / "cargo-home" / "registry" / "src" / "*")))
    if not found:
        raise SystemExit(f"rust: no unpacked registry sources; run `{MAKE}`")
    return found[0]


# ------------------------------------------------------------------ slots

def compat(version):
    core, _, pre = version.partition("-")
    core = core.partition("+")[0]
    parts = core.split(".")
    if pre or len(parts) != 3:
        return version
    if parts[0] != "0":
        return parts[0]
    if parts[1] != "0":
        return f"0.{parts[1]}"
    return f"0.0.{parts[2]}"


def slot_of(name, version):
    return f"{name}@~{compat(version)}"


def slotify(text):
    return RELEASE.sub(lambda m: f"{m[1]}@~{compat(m[2])}", text)


def substitute(text, versions):
    """Replace every slot token by the bound release; None if a slot is unbound."""
    missing = []

    def sub(m):
        v = versions.get(f"{m[1]}@~{m[2]}")
        if v is None:
            missing.append(f"{m[1]}@~{m[2]}")
            return m[0]
        return f"{m[1]}@{v}"
    out = SLOT.sub(sub, text)
    return (None, missing) if missing else (out, ())


def split_release(rid):
    name, _, version = rid.rpartition("@")
    return name, version


# ------------------------------------------------------------------ conditions

def package_dir(name, version):
    return os.path.join(src_root(), f"{name}-{version}")


@functools.cache
def _lib_sources(pkg_dir):
    out = []
    for dirpath, dirnames, filenames in os.walk(pkg_dir):
        if dirpath == pkg_dir:
            dirnames[:] = [d for d in dirnames if d not in ("tests", "benches", "examples")]
        dirnames.sort()
        for f in sorted(filenames):
            if f.endswith(".rs"):
                out.append(os.path.join(dirpath, f))
    return tuple(out)


@functools.cache
def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as h:
            return h.read()
    except OSError:
        return None


@functools.cache
def feature_literals(pkg_dir):
    found = set()
    for f in _lib_sources(pkg_dir):
        found.update(FEATURE_LIT.findall(_read(f) or ""))
    return frozenset(found)


def _balanced(text, i):
    """Content of the parenthesised group opening at text[i] == '('."""
    depth, j = 0, i
    while j < len(text):
        c = text[j]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return text[i + 1:j]
        j += 1
    return text[i + 1:]


CFG_OPEN = re.compile(r"\bcfg(?:_attr)?\s*!?\s*\(")


def negated_feature(text):
    """True if some cfg predicate negates a feature, or cfg_if! branches on one."""
    if "cfg_if" in text and FEATURE_LIT.search(text):
        return True
    for m in CFG_OPEN.finditer(text):
        pred = _balanced(text, m.end() - 1)
        for n in re.finditer(r"\bnot\s*\(", pred):
            if "feature" in _balanced(pred, n.end() - 1):
                return True
    return False


@functools.cache
def monotone_features(pkg_dir):
    """No negated feature predicate in the package's library sources."""
    return not any(negated_feature(_read(f) or "") for f in _lib_sources(pkg_dir))


@functools.cache
def _manifest(pkg_dir):
    try:
        with open(os.path.join(pkg_dir, "Cargo.toml"), "rb") as h:
            return tomllib.load(h)
    except (OSError, tomllib.TOMLDecodeError):
        return None


@functools.cache
def exports_macros(pkg_dir):
    m = _manifest(pkg_dir) or {}
    if (m.get("lib") or {}).get("proc-macro") or (m.get("lib") or {}).get("proc_macro"):
        return True
    return any("macro_export" in (_read(f) or "") for f in _lib_sources(pkg_dir))


def _dep_names(manifest):
    names = set()

    def walk(t):
        for k in ("dependencies",):
            for n, v in (t.get(k) or {}).items():
                names.add(v.get("package", n) if isinstance(v, dict) else n)
    walk(manifest)
    for t in (manifest.get("target") or {}).values():
        walk(t)
    return names


@functools.cache
def vocabulary(name, version):
    """Feature names the release's compilation can observe; None if sources are missing.

    Own library sources, plus every version on disk of every dependency that
    exports macros (macro expansions evaluate `cfg(feature)` in the invoking
    crate). Conservative: a name in the vocabulary never makes two classes equal.
    """
    d = package_dir(name, version)
    manifest = _manifest(d)
    if manifest is None:
        return None
    vocab = set(feature_literals(d))
    for dep in sorted(_dep_names(manifest)):
        for p in sorted(glob.glob(os.path.join(src_root(), glob.escape(dep) + "-[0-9]*"))):
            if p[len(os.path.join(src_root(), dep)) + 1:][:1].isdigit() and exports_macros(p):
                vocab.update(feature_literals(p))
    return tuple(sorted(vocab))


@functools.cache
def monotone(name, version):
    """Feature cfgs of the release and of its macro-exporting dependencies are monotone."""
    d = package_dir(name, version)
    manifest = _manifest(d)
    if manifest is None:
        return False
    if not monotone_features(d):
        return False
    for dep in sorted(_dep_names(manifest)):
        for p in sorted(glob.glob(os.path.join(src_root(), glob.escape(dep) + "-[0-9]*"))):
            if p[len(os.path.join(src_root(), dep)) + 1:][:1].isdigit() and exports_macros(p) \
                    and not monotone_features(p):
                return False
    return True


@functools.cache
def surely_std(name, version):
    """The library root never mentions `no_std`: the crate itself loads std."""
    d = package_dir(name, version)
    m = _manifest(d) or {}
    lib = (m.get("lib") or {}).get("path") or "src/lib.rs"
    text = _read(os.path.join(d, lib))
    return text is not None and "no_std" not in text


@functools.cache
def html_root(name, version):
    """`#![doc(html_root_url = ...)]` of a release's library root, from its own source."""
    d = package_dir(name, version)
    m = _manifest(d) or {}
    lib = (m.get("lib") or {}).get("path") or "src/lib.rs"
    text = _read(os.path.join(d, lib)) or ""
    found = HTML_ROOT.search(text)
    if not found:
        return None
    url = found[1]
    return url if url.endswith("/") else url + "/"


def class_key(material, vocab, rustc):
    """Condition class of one unit: digest plus the readable record."""
    cfgs = material.get("cfgs") or []
    feats = sorted(c for c in cfgs if c.startswith(FEATURE) and c[len(FEATURE):-1] in vocab)
    rec = {"features": feats, "target": material.get("target"),
           "build_cfgs": sorted(c for c in cfgs if not c.startswith(FEATURE)),
           "out_dir": material.get("out_dir_digest"),
           "rustc_env": sorted((k, v) for k, v in (material.get("env") or {}).items()
                               if not k.startswith("CARGO_") and k != "OUT_DIR"),
           # OUT_DIR's path embeds Cargo's build hash; its content is keyed
           # by `out_dir` above.
           "env_reads": sorted("OUT_DIR=$OUT_DIR" if e.startswith("OUT_DIR=") else e
                               for e in material.get("env_deps") or ()),
           "own": {k: material.get(k) for k in ("crate_name", "crate_types", "edition",
                                                "codegen", "other_args", "sources")},
           "cargo_env": sorted((k, v) for k, v in (material.get("env") or {}).items()
                               if k.startswith("CARGO_")),
           "toolchain": rustc}
    rec = json.loads(common.canonical(rec))
    return common.digest(rec), rec


def closure(rows_by_key, key):
    """Registry units reachable through --extern edges from `key` (not `key` itself)."""
    seen, stack, out = set(), [key], []
    while stack:
        k = stack.pop()
        row = rows_by_key.get(k)
        if row is None:
            continue
        for e in row.get("externs") or ():
            if e in seen or e not in rows_by_key:
                continue
            seen.add(e)
            stack.append(e)
            r = rows_by_key[e]
            if (r.get("package") or {}).get("kind") == "registry":
                out.append(r)
    return out


def closure_slots(rows_by_key, key, rustc, vocab_of):
    """slot -> [release, class digest or None, proc_macro, crate name]; ambiguous slots map to None."""
    out = {}
    for r in closure(rows_by_key, key):
        pkg = r["package"]
        rid = f"{pkg['name']}@{pkg['version']}"
        vocab = vocab_of(pkg["name"], pkg["version"])
        cls = class_key(r["material"], vocab, rustc)[0] if vocab is not None else None
        entry = [rid, cls, "proc-macro" in (r.get("crate_types") or ()), r.get("crate")]
        s = slot_of(pkg["name"], pkg["version"])
        if s in out and out[s] is not None and out[s][:2] != entry[:2]:
            out[s] = None  # two units of one slot (host and target builds) with other classes
        elif s not in out:
            out[s] = entry
    return out


def proc_closure_digest(rows_by_key, key, rustc, vocab_of):
    """Digest of a proc-macro unit's own closure (release and class of every crate it
    links): with the proc-macro's own release and class, its expansion provenance."""
    out = []
    for r in closure(rows_by_key, key):
        pkg = r["package"]
        vocab = vocab_of(pkg["name"], pkg["version"])
        cls = class_key(r["material"], vocab, rustc)[0] if vocab is not None else None
        out.append([f"{pkg['name']}@{pkg['version']}", cls])
    return common.digest(sorted(out))


# ------------------------------------------------------------------ facts in slot form

def _decl_value(fact, counter):
    text = common.canonical(fact)
    clean = HYGIENE.sub(r"\1 (#_)", text)
    if clean != text:
        counter["CfgAttrTrace span hygiene ids"] += 1
        fact = json.loads(clean)
    if not RELEASE.search(clean):
        return clean
    rest = dict(fact)
    docs = rest.pop("docs", None)
    return {"t": slotify(common.canonical(rest)), "docs": docs}


def local_decl(fact):
    """The consumer's declaration in the form bound values are rendered in."""
    return HYGIENE.sub(r"\1 (#_)", common.canonical(fact))


def render_decl(stored, versions):
    if isinstance(stored, str):
        if "@~" not in stored:
            return stored, ()
        return substitute(stored, versions)
    text, missing = substitute(stored["t"], versions)
    if text is None:
        return None, missing
    d = json.loads(text)
    d["docs"] = stored["docs"]
    return common.canonical(d), ()


def iface_part(fact):
    sig = {k: fact.get(k) for k in ("kind", "signature", "attrs", "deprecation")}
    text = HYGIENE.sub(r"\1 (#_)", common.canonical(sig))
    text = ATTR_SPAN.sub("span: _", text)
    return IMPL_FOR.sub(":for:#", slotify(text))


def _raw_json(rid, pid):
    name, _ = split_release(rid)
    files = glob.glob(str(ROOT / "producer" / "runs" / rid / pid / "rustdoc-json" / "*" /
                          "*.json.zst")) or \
        glob.glob(str(DELTA_FACTS / rid / pid / "rustdoc-json" / "*.json.zst")) or \
        glob.glob(str(PAIRWISE / "facts" / glob.escape(rid) / glob.escape(pid) / "rustdoc-json" /
                      "*.json.zst"))
    crate = name.replace("-", "_")
    mine = [f for f in files if os.path.basename(f) == f"{crate}.json.zst"] or files
    return common.zload(mine[0]) if len(mine) == 1 else None


def _type_crates(value, doc, out):
    """Crate names of every path id inside a rustdoc type."""
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "id" and isinstance(v, int):
                entry = doc["paths"].get(str(v))
                if entry is not None and entry["crate_id"] != 0:
                    crate = doc["external_crates"].get(str(entry["crate_id"]), {}).get("name")
                    out.add(crate or "?")
            else:
                _type_crates(v, doc, out)
    elif isinstance(value, list):
        for v in value:
            _type_crates(v, doc, out)


def _vfree(value, doc):
    """A rustdoc value with ids replaced by version-free names (crate name + path)."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in ("id", "trait_id", "parent") and isinstance(v, int):
                entry = doc["paths"].get(str(v))
                if entry is None:
                    item = doc["index"].get(str(v))
                    out[k] = f"local:{item.get('name') if item else '?'}"
                else:
                    crate = "self" if entry["crate_id"] == 0 else \
                        doc["external_crates"].get(str(entry["crate_id"]), {}).get("name", "?")
                    out[k] = f"{crate}|{'::'.join(entry['path'])}|{entry['kind']}"
            elif k in ("items",) and isinstance(v, list) and all(isinstance(x, int) for x in v):
                out[k] = sorted(str((doc["index"].get(str(x)) or {}).get("name")) for x in v)
            elif k in ("span", "docs", "links"):
                continue
            else:
                out[k] = _vfree(v, doc)
        return out
    if isinstance(value, list):
        return [_vfree(v, doc) for v in value]
    return value


def shared_span_items(doc):
    """Item paths (`crate/a/Name`) whose span another item shares (macro-generated families)."""
    by_span = {}
    for item in doc["index"].values():
        sp = item.get("span")
        if item.get("crate_id") == 0 and sp:
            by_span.setdefault((sp["filename"], tuple(sp["begin"]), tuple(sp["end"])),
                               []).append(item["id"])
    out = set()
    for ids in by_span.values():
        if len(ids) < 2:
            continue
        for i in ids:
            e = doc["paths"].get(str(i))
            if e is not None and e["crate_id"] == 0:
                out.add("/".join(e["path"]))
    return out


def raw_tables(doc, crate_slot):
    """From raw rustdoc JSON: impl interface digest, slots entering impl hashes, html roots."""
    impls, hash_slots = [], set()
    for item in doc["index"].values():
        inner = item.get("inner") or {}
        if "impl" not in inner:
            continue
        crates = set()
        _type_crates(inner["impl"].get("for"), doc, crates)
        for c in crates:
            if c in TOOLCHAIN_CRATES:
                continue
            hash_slots.add(crate_slot.get(c, "?"))
        if item.get("crate_id") == 0:
            impls.append(common.canonical(_vfree(inner["impl"], doc)))
    roots = {c.get("name"): c.get("html_root_url") for c in doc["external_crates"].values()}
    return common.digest(sorted(impls)), sorted(hash_slots), roots


def target_name(page):
    """The item name a rustdoc page (or fragment) documents; None for source ranges."""
    if page.startswith("src:"):
        return None
    base, _, frag = page.partition("#")
    if "." in frag:
        return frag.split(".", 1)[1]
    segs = base.split("/")
    if not segs[-1].endswith(".html"):
        return None
    if segs[-1] == "index.html":
        return segs[-2] if len(segs) > 1 else None
    return segs[-1][:-len(".html")].partition(".")[2]


def edge_class(line_text, col, length, target):
    """Witness class of a reference site, read from the release's own source.

    't' type-dependent (method call, field access, type-relative path) or
    unreadable; 'a' the site text does not name the target (an alias, or a span
    shared by several macro-generated items, whose link rustdoc picks by
    crate-graph order); 'm' a primitive page, whose location (core or std)
    depends on whether std is in the crate graph; 'p' path-resolved.
    """
    if line_text is None:
        return "t"
    owner, _, page = target.partition("|")
    if owner == "url":
        page = DOCS_RS.match(target)[4] if DOCS_RS.match(target) else page
    before = line_text[:col].rstrip()
    if before.endswith(".") and not before.endswith(".."):
        return "t"
    if before.endswith("::") and (ASSOC.search(page) or page.startswith("src:")):
        return "t"
    name = target_name(page)
    if name is not None and line_text[col:col + length] != name:
        return "a"
    if "primitive." in page.partition("#")[0]:
        return "m"
    return "p"


def url_item(page):
    """(crate::path::Name, kind) of a rustdoc page `a/b/struct.Name.html[#...]`."""
    page = page.partition("#")[0]
    segs = page.split("/")
    last = segs[-1]
    if not last.endswith(".html"):
        return None
    if last == "index.html":
        return "::".join(segs[:-1]), "module"
    kind, _, name = last[:-len(".html")].partition(".")
    if kind not in URL_KIND:
        return None
    return "::".join(segs[:-1] + [name]), URL_KIND[kind]


# ------------------------------------------------------------------ producer build

def producer_releases():
    plan = json.loads((ROOT / "producer" / "plan.json").read_text())
    return sorted(plan["releases"]), [p[0] for p in plan["profiles"]]


DELTA_FACTS = OUT / "produce" / "facts"
TARGETS = ("aarch64-apple-darwin", "x86_64-unknown-linux-gnu")


def parse_pid(pid):
    """(base, feature or None, target) of a profile id like `default+serde-<target>`."""
    for t in TARGETS:
        if pid.endswith("-" + t):
            base, _, feat = pid[:-len(t) - 1].partition("+")
            return base, feat or None, t
    return pid, None, None


def _profile_inputs(rid, pid):
    upath = ROOT / "producer" / "facts" / rid / pid / "units.json"
    rpath = ROOT / "producer" / "runs" / rid / pid / "run.json"
    if not upath.is_file():
        base = PAIRWISE / "facts" if pid.startswith("pw~") else DELTA_FACTS
        upath = base / rid / pid / "units.json"
        rpath = base / rid / pid / "run.json"
    if not (upath.is_file() and rpath.is_file()):
        return None
    run = json.loads(rpath.read_text())
    if run.get("status") != "ok":
        return None
    rows = json.loads(upath.read_text())["units"]
    mine = [r for r in rows if r["tool"] == "rustdoc" and r.get("release_facts")
            and r.get("release_identity") == rid]
    if len(mine) != 1:
        return None
    return run, rows, mine[0], upath.parent


def build_release(rid, pids):
    """One release's shard (all producer profiles merged), written to build/rust/shards."""
    name, version = split_release(rid)
    vocab = vocabulary(name, version)
    counter = Counter()
    shard = {"release": rid, "vocabulary": vocab, "html_root": html_root(name, version),
             "surely_std": surely_std(name, version),
             "monotone": monotone(name, version),
             "profiles": {}, "declarations": {}, "exports": {}, "unresolved_exports": {},
             "references": {}, "macro_files": {}, "macro_prov": {}}
    own_nodes = {}
    src_dir = None
    shared_items = set()
    if (DELTA_FACTS / rid).is_dir():
        pids = list(pids) + sorted(os.listdir(DELTA_FACTS / rid))
    if (PAIRWISE / "facts" / rid).is_dir():
        # Round 3: pairwise binding tables are profiles of R with one dependency swapped.
        pids = list(pids) + sorted(t for t in os.listdir(PAIRWISE / "facts" / rid)
                                   if (PAIRWISE / "facts" / rid / t / "run.json").is_file())
    for pid in pids:
        got = _profile_inputs(rid, pid)
        if got is None:
            continue
        run, rows, row, fdir = got
        if vocab is None:
            continue
        rustc = (run.get("toolchain") or {}).get("rustc")
        by_key = {r["key"]: r for r in rows}
        cls, cls_rec = class_key(row["material"], vocab, rustc)
        slots = closure_slots(by_key, row["key"], rustc, vocabulary)
        crate_slot = {e[3]: s for s, e in slots.items() if e is not None}
        crate_slot[row["crate"]] = slot_of(name, version)
        crate_of_slot = {v: k for k, v in crate_slot.items()}
        facts = common.zload(fdir / row["release_facts"])
        doc = _raw_json(rid, pid)
        macro_def = {}
        if doc is not None:
            impl_digest, hash_slots, roots = raw_tables(doc, crate_slot)
            std_loaded = any(c.get("name") == "std" for c in doc["external_crates"].values())
            # Round 3: every toolchain crate in the crate graph (alloc's blanket impls
            # appear in impl lists once alloc is loaded anywhere in the graph).
            sysroot = sorted({c.get("name") for c in doc["external_crates"].values()
                              if rust_graph.toolchain_crate(c)})
            shared_items.update(f"{slot_of(name, version)}|{p}" for p in shared_span_items(doc))
            from . import rust_slices
            g = rust_slices.own_graph(doc)
            own_nodes[pid] = {k: v[0] for k, v in g.nodes.items()}
            # Round 3: the crate that defines each macro R can name (a derive
            # re-exported by a runtime crate is defined by its proc-macro crate).
            for e in doc["paths"].values():
                if e["kind"] in ("macro", "proc_derive", "proc_attribute") and e["crate_id"] != 0:
                    ext = doc["external_crates"].get(str(e["crate_id"])) or {}
                    macro_def[("::".join(e["path"]), e["kind"])] = ext.get("name")
        else:
            impl_digest, hash_slots, roots, std_loaded = None, ["?"], {}, None
            sysroot = None
        items = {k: common.digest(iface_part(v))
                 for k, v in (facts.get("declarations") or {}).items()}
        iface = sorted(f"{k}={d}" for k, d in items.items())
        exp = sorted(f"{k}={slotify(common.canonical(v))}"
                     for k, v in (facts.get("exports") or {}).items())
        base, feat, tgt = parse_pid(pid)
        table = None
        if pid.startswith("pw~"):
            _, dep, of = pid.split("~", 2)
            table = {"of": of, "dependency": dep}
            base, feat = "pairwise", None
        proc_closures = {}
        for r in closure(by_key, row["key"]):
            if "proc-macro" in (r.get("crate_types") or ()):
                proc_closures[r.get("crate")] = proc_closure_digest(by_key, r["key"], rustc,
                                                                    vocabulary)
        shard["profiles"][pid] = {
            "base": base, "feature": feat, "target": tgt,
            "class": cls, "class_record": cls_rec, "toolchain": rustc, "closure": slots,
            "impl_hash_slots": hash_slots, "std_loaded": std_loaded, "sysroot": sysroot,
            "iface_items": items,
            "iface_digest": None if impl_digest is None else
            common.digest([iface, exp, impl_digest]),
            "versions": {s: split_release(e[0])[1] for s, e in slots.items() if e},
            "proc_closures": proc_closures,
            "table": table,
        }
        for key, fact in (facts.get("declarations") or {}).items():
            _merge(shard["declarations"], key, _decl_value(fact, counter), pid)
        for key, fact in (facts.get("exports") or {}).items():
            _merge(shard["exports"], key, slotify(common.canonical(fact)), pid)
        unr = Counter(slotify(common.canonical(u)) for u in facts.get("unresolved_exports") or ())
        _merge(shard["unresolved_exports"], "*", sorted(unr.elements()), pid)
        if src_dir is None:
            src = (row["material"].get("sources") or [None])[0]
            if src and src.startswith("$REGISTRY/"):
                src_dir = os.path.join(os.path.dirname(src_root()),
                                       os.path.dirname(src[len("$REGISTRY/"):]))
        by_site = {}
        for ref in facts.get("references") or ():
            target = ref["target"]
            m = DOCS_RS.match(target)
            if m:
                cslot = crate_slot.get(m[2].replace("-", "_")) or crate_slot.get(m[2])
                root = roots.get(m[2].replace("-", "_")) or roots.get(m[2])
                root = root if root is None or root.endswith("/") else root + "/"
                if cslot and root == m[1]:
                    st = f"url|@root:{cslot}|{m[4]}"
                else:
                    st = "url!" + target  # not attributable to a release's html_root_url
            else:
                st = slotify(target)
            text = _line(src_dir, ref["file"], ref["line"])
            ec = edge_class(text, ref["col"], ref["len"], target)
            by_site.setdefault(common.site_of(ref), []).append(f"{ec}{st}")
            page = target.partition("|")[2]
            if MACRO_PAGE.search(page.partition("#")[0]):
                owner = st.partition("|")[0]
                if owner.startswith("url"):
                    owner = st.partition("@root:")[2].partition("|")[0] or "url"
                shard["macro_files"].setdefault(slotify(owner), set()).add(ref["file"])
                # Expansion provenance: the crate defining the invoked macro.
                if owner.startswith("url"):
                    pg = st.partition("@root:")[2].partition("|")[2]
                else:
                    pg = page
                it = url_item(pg)
                dc = macro_def.get(it) if it else None
                if dc is None:
                    dc = crate_of_slot.get(slotify(owner), slotify(owner))
                shard["macro_prov"].setdefault(ref["file"], set()).add(dc)
        for site, targets in by_site.items():
            _merge(shard["references"], site, sorted(targets), pid)
    shard["macro_files"] = {k: sorted(v) for k, v in shard["macro_files"].items()}
    shard["macro_prov"] = {k: sorted(v) for k, v in shard["macro_prov"].items()}
    shared_span(shard, shared_items)
    for part in common.PARTS:
        shard[part] = {k: [[v, sorted(p)] for v, p in vals] for k, vals in shard[part].items()}
    shard["additive"] = additivity(shard)
    # Slots each profile's facts name: all parts, and the public interface only.
    for pid, prof in shard["profiles"].items():
        allm, ifm = set(), set()
        for part in common.PARTS:
            for vals in shard[part].values():
                for v, ps in vals:
                    if pid in ps:
                        if part == "references":
                            # strip each target's witness-class character (round 3 fix:
                            # round 2 read `pname@~1` as a slot named `pname`)
                            text = "\n".join(t[1:] for t in v)
                        else:
                            text = v if isinstance(v, str) else common.canonical(v)
                        found = {f"{m[1]}@~{m[2]}" for m in SLOT.finditer(text)}
                        allm |= found
                        if part in ("declarations", "exports"):
                            ifm |= found
        prof["mentions"] = sorted(allm)
        prof["mentions_iface"] = sorted(ifm)
    shard["normalized"] = dict(counter)
    if not shard["profiles"]:
        return rid, None, counter
    # Round 3: consumer-side interface graph (node digests per profile).
    pids_ = sorted(own_nodes)
    nodes = {}
    for i, p in enumerate(pids_):
        for k, d in own_nodes[p].items():
            vals = nodes.setdefault(k, [])
            for v in vals:
                if v[0] == d:
                    v[1].append(i)
                    break
            else:
                vals.append([d, [i]])
    common.zsave(GRAPHS / f"{rid}.json.zst", {"pids": pids_, "nodes": nodes})
    size = common.zsave(SHARDS / f"{rid}.json.zst", intern_profile_sets(shard))
    return rid, {"profiles": len(shard["profiles"]), "bytes": size,
                 "facts": {p: len(shard[p]) for p in common.PARTS}}, counter


def intern_profile_sets(shard):
    """Store each distinct profile set once (round 3).

    A value's profile set is written as an index into `pidsets`. Most values of
    a release occur under the same few sets, so the shard no longer repeats
    every profile name per value (round 2 shards with ~7,600 profiles made the
    binder parse them per value)."""
    sets, index = [], {}
    out = dict(shard)
    for part in common.PARTS:
        tab = {}
        for k, vals in shard[part].items():
            row = []
            for v, ps in vals:
                key = tuple(sorted(ps))
                if key not in index:
                    index[key] = len(sets)
                    sets.append(list(key))
                row.append([v, index[key]])
            tab[k] = row
        out[part] = tab
    out["pidsets"] = sets
    return out


def load_shard(path):
    """A shard with every value's profile set as a shared frozenset."""
    sh = common.zload(path)
    sets = [frozenset(x) for x in sh.pop("pidsets", None) or ()]
    for part in common.PARTS:
        for vals in sh[part].values():
            for v in vals:
                v[1] = sets[v[1]] if isinstance(v[1], int) else frozenset(v[1])
    return sh


_LINES = {}


def _line(src_dir, file, line):
    if src_dir is None or file.startswith("$"):
        return None
    path = os.path.join(src_dir, file)
    if path not in _LINES:
        if len(_LINES) > 2000:
            _LINES.clear()
        t = _read(path)
        _LINES[path] = None if t is None else t.split("\n")
    lines = _LINES[path]
    if lines is None or line - 1 >= len(lines):
        return None
    return lines[line - 1]


def _merge(table, key, value, pid):
    vals = table.setdefault(key, [])
    for v in vals:
        if v[0] == value:
            v[1].add(pid)
            return
    vals.append((value, {pid}))


def build_clients():
    """Client configurations: what a consumer knows before binding (no facts)."""
    out = {}
    for f in sorted(glob.glob(str(ROOT / "facts" / "*" / "*" / "units.json"))):
        d = json.loads(open(f).read())
        run = json.loads((ROOT / "runs" / d["project"] / d["config"] / "run.json").read_text())
        keep = ("key", "tool", "crate", "package", "release_identity", "externs", "extern_names",
                "crate_types", "target")
        rows = []
        for r in d["units"]:
            row = {k: r.get(k) for k in keep}
            m = r.get("material") or {}
            row["material"] = {k: m.get(k) for k in
                               ("cfgs", "env", "out_dir_digest", "env_deps", "crate_name",
                                "crate_types", "edition", "codegen", "other_args", "sources",
                                "target")}
            row["documented"] = bool(r["tool"] == "rustdoc" and r.get("release_facts"))
            rows.append(row)
        cid = f"{d['project']}/{d['config']}"
        client = {"config": cid, "rustc": (run.get("toolchain") or {}).get("rustc"),
                  "units": rows}
        common.zsave(CLIENTS / f"{d['project']}__{d['config']}.json.zst", client)
        out[cid] = len(rows)
    return out


def build(workers, log=print):
    require()
    from . import rust_produce
    # Round 2: producer-side feature-delta extraction (resumable per release and
    # target; about 2 CPU-hours cold, see README).
    produced = rust_produce.produce(max(1, workers), jobs=2, log=log)
    rids, pids = producer_releases()
    vocab_table = {}
    stats, counter = {}, Counter()
    with ProcessPoolExecutor(max_workers=workers, initializer=_nice) as pool:
        futs = [pool.submit(build_release, rid, pids) for rid in rids]
        for i, fut in enumerate(futs, 1):
            rid, st, c = fut.result()
            counter.update(c)
            if st is not None:
                stats[rid] = st
            if i % 100 == 0 or i == len(futs):
                log(f"rust shards {i}/{len(futs)}")
    # Published vocabulary and html roots for every release on disk that some
    # shard's closure names (clients project their dependencies' classes with it).
    names = set()
    for rid in stats:
        sh = load_shard(SHARDS / f"{rid}.json.zst")
        for p in sh["profiles"].values():
            names.update(e[0] for e in p["closure"].values() if e)
        names.add(rid)
    for f in sorted(glob.glob(str(ROOT / "facts" / "*" / "*" / "units.json"))):
        for r in json.loads(open(f).read())["units"]:
            pkg = r.get("package") or {}
            if pkg.get("kind") == "registry":
                names.add(f"{pkg['name']}@{pkg['version']}")
    for rid in sorted(names):
        n, v = split_release(rid)
        vocab_table[rid] = {"vocabulary": vocabulary(n, v), "html_root": html_root(n, v)}
    common.zsave(TABLES / "releases.json.zst", vocab_table)
    clients = build_clients()
    # Round 3: interface slices for every (release, profile) a configuration binds
    # with an effective change (registry work; resumable per release).
    from . import rust_slices
    want = demand()
    log(f"rust slices: {sum(len(v) for v in want.values())} profiles of {len(want)} releases")
    with ProcessPoolExecutor(max_workers=workers, initializer=_nice) as pool:
        futs = [pool.submit(rust_slices.slice_release, rid, sorted(pids))
                for rid, pids in sorted(want.items())]
        for i, fut in enumerate(futs, 1):
            fut.result()
            if i % 25 == 0 or i == len(futs):
                log(f"rust slices {i}/{len(futs)} releases")
    produced["slices_demanded"] = sum(len(v) for v in want.values())
    # Round 3: pairwise binding tables for the changes witnesses leave, one per
    # (R, profile, D, D's witness class); then R's shard again (tables are
    # profiles) and the tables' own slices.
    from . import rust_pairwise
    groups, reasons, multi = rust_pairwise.demand(client_files())
    log(f"rust pairwise: {len(groups)} tables demanded")
    with ProcessPoolExecutor(max_workers=workers, initializer=_nice) as pool:
        futs = [pool.submit(rust_pairwise.produce_table, rid, pid, dn, dp, sorted(vs)[-1])
                for (rid, pid, dn, dp, _), vs in sorted(groups.items())]
        for i, fut in enumerate(futs, 1):
            fut.result()
            if i % 25 == 0 or i == len(futs):
                log(f"rust pairwise {i}/{len(futs)}")
    again = sorted({k[0] for k in groups})
    with ProcessPoolExecutor(max_workers=workers, initializer=_nice) as pool:
        for rid, st, c in pool.map(build_release, again, [pids] * len(again)):
            if st is not None:
                stats[rid] = st
    tw = {}
    for rid in again:
        sh = load_shard(SHARDS / f"{rid}.json.zst")
        tw[rid] = sorted(p for p in sh["profiles"] if p.startswith("pw~"))
    with ProcessPoolExecutor(max_workers=workers, initializer=_nice) as pool:
        list(pool.map(rust_slices.slice_release, list(tw), [tw[r] for r in tw]))
    produced.update(rust_slices.summary())
    produced.update(rust_pairwise.summary())
    produced.update({"pairwise_tables_demanded": len(groups),
                     "pairwise_versions_demanded": sum(len(v) for v in groups.values()),
                     "pairwise_not_demanded": reasons, "units_multi_effective": multi})
    return {**produced, "shards": len(stats),
            "shard_bytes": sum(s["bytes"] for s in stats.values()),
            "profiles": sum(s["profiles"] for s in stats.values()),
            "normalized": dict(counter), "release_table_entries": len(vocab_table),
            "clients": len(clients)}


def demand():
    """{release: profiles} that some configuration binds with an effective change.

    A dry run of the client's profile choice (shards and client inputs only, no
    slices): which slices the corpus needs. The slices themselves depend only on
    the release and profile (consumer-independent)."""
    want = {}
    for f in client_files():
        b = Binder(common.zload(f), use_slices=False)
        for r in b.units():
            res = b.bind_unit(r)
            if res.get("changed_effective") and res.get("extra", {}).get("pids"):
                want.setdefault(res["release"], set()).update(res["extra"]["pids"])
    return want


def _nice():
    try:
        os.nice(5)
    except OSError:
        pass


NESTED = re.compile(r"\|(?:[^|]*/)?([^/|#]+)/(?:variant|assoc_const|method|structfield|"
                    r"associatedtype|associatedconstant|tymethod)\.[^/|#]+\.html")


def _item_dir(target):
    """`crate/a/Item` for a target naming Item's own page or a member page nested under it."""
    owner, _, page = target.partition("|")
    page = page.partition("#")[0]
    segs = page.split("/")
    if len(segs) >= 2 and not segs[-2].endswith(".html") and "." in segs[-1] \
            and NESTED.search("|" + page):
        return owner + "|" + "/".join(segs[:-1])
    kind, _, name = segs[-1][:-len(".html")].partition(".") if segs[-1].endswith(".html") \
        else ("", "", "")
    return owner + "|" + "/".join(segs[:-1] + [name]) if name else None


def shared_span(shard, shared_items=()):
    """Mark graph-order-dependent sites as class 's' (shared span), from producer evidence.

    rustdoc renders members of some macro-generated items (libc_enum!, bitflags!)
    as nested pages (`Item/variant.X.html`) whose spans coincide with the item's;
    which of them a site links to follows crate-graph order. Every site whose
    target is such an item or one of its nested members, in any profile, is
    graph-order dependent.
    """
    nested = set(shared_items)
    for vals in shard["references"].values():
        for v, _ in vals:
            for t in v:
                if NESTED.search(t[1:]):
                    d = _item_dir(t[1:])
                    if d:
                        nested.add(slotify(d))
    if not nested:
        return
    for site, vals in shard["references"].items():
        hit = any(_item_dir(t[1:]) in nested for v, _ in vals for t in v)
        if hit:
            shard["references"][site] = [(sorted("s" + t[1:] for t in v), ps)
                                         for v, ps in vals]


def compose(vals, base, deltas):
    """A fact under base + several single-feature deltas: (value, None), (None, None) for
    absent, or (None, cause). Pairwise non-interaction is assumed per fact: at most one
    distinct changed value across the deltas is accepted."""
    def at(pid):
        return next((v for v, ps in vals if pid in ps), None)
    vb = at(base)
    changed = {}
    for d in deltas:
        vd = at(d)
        if vd != vb:
            changed[common.canonical(vd)] = vd
    if not changed:
        return vb, None
    if len(changed) == 1:
        return next(iter(changed.values())), None
    return None, "feature interaction (several deltas change this fact)"


def additivity(shard):
    """Producer-side check, per (base, target): composing every single-feature delta
    reproduces the `all` profile wherever the composition asserts a fact."""
    out = {}
    profs = shard["profiles"]
    for t in TARGETS:
        allp = f"all-{t}"
        for base in ("default", "none"):
            bp = f"{base}-{t}"
            deltas = [p for p, v in profs.items() if v.get("base") == base
                      and v.get("feature") and v.get("target") == t]
            if bp not in profs:
                continue
            rec = {"deltas": len(deltas), "violations": 0, "checked": allp in profs}
            if allp in profs:
                for part in common.PARTS:
                    for key, vals in shard[part].items():
                        v, cause = compose(vals, bp, deltas)
                        if cause or v is None:
                            continue
                        va = next((x for x, ps in vals if allp in ps), None)
                        if va != v:
                            rec["violations"] += 1
            rec["verified"] = rec["checked"] and rec["violations"] == 0
            out[bp] = rec
    return out


# ------------------------------------------------------------------ client: binder

class Binder:
    """Binds one client configuration. Reads only shards, tables and the client config."""

    def __init__(self, client, use_slices=True):
        self.client = client
        self.use_slices = use_slices
        self._slices = {}
        self._graphs = {}
        self._proc = {}
        self.dep_pids = {}
        self.rustc = client["rustc"]
        self.rows = {r["key"]: r for r in client["units"]}
        self.releases = common.zload(TABLES / "releases.json.zst")
        self.shards = {}
        self.status = {}  # (release, class) -> (complete, pid, iface_digest)
        self.results = {}
        self._units = [r for r in client["units"] if r["documented"]
                       and (r.get("package") or {}).get("kind") == "registry"]
        self.by_rid = {}
        for r in self._units:
            self.by_rid.setdefault(r["release_identity"], []).append(r)

    def shard(self, rid):
        if rid not in self.shards:
            p = SHARDS / f"{rid}.json.zst"
            self.shards[rid] = load_shard(p) if p.is_file() else None
        return self.shards[rid]

    def slices(self, rid):
        if rid not in self._slices:
            p = SLICES / f"{rid}.json.zst"
            self._slices[rid] = common.zload(p) if p.is_file() else {}
        return self._slices[rid]

    def own_digest(self, rid, pid, key):
        """Node digest of `key` in a dependency release's own published graph."""
        if rid not in self._graphs:
            p = GRAPHS / f"{rid}.json.zst"
            g = common.zload(p) if p.is_file() else None
            self._graphs[rid] = None if g is None else (
                {pp: i for i, pp in enumerate(g["pids"])}, g["nodes"])
        g = self._graphs[rid]
        if g is None or pid not in g[0]:
            return None
        i = g[0][pid]
        for d, ps in g[1].get(key, ()):
            if i in ps:
                return d
        return "absent"

    def _witness(self, eff, shard, pids, cslots, row=None):
        """Effective changes a reached-item witness shows R cannot observe.

        Per changed crate D, for every profile used: D is not reached by R's
        interface slice (R names nothing that leads to D), or the node digests of
        the slice's keys in the consumer's bound D equal the producer's. Proc
        macros never qualify; nor does a crate the slice marks unwitnessed, a
        crate name with two versions in the consumer's closure, or a consumer
        dependency not bound to one profile. Returns (dropped, sliced, causes)."""
        sl = self.slices(shard["release"]) if self.use_slices else {}
        recs = [sl.get(p) for p in pids]
        if not recs or any(r is None or r["stats"].get("status") != "ok" for r in recs):
            return set(), False, {}
        names = Counter(e[3] for e in cslots.values() if e)
        dropped, why = set(), {}
        if eff and not self._sysroot_ok(shard, pids, cslots, row):
            return set(), True, {s: "toolchain crates in the graph not witnessed equal"
                                 for s in eff}
        for s in sorted(eff):
            c = cslots.get(s)
            ps = [shard["profiles"][p]["closure"].get(s) for p in pids]
            ent = c or next((x for x in ps if x), None)
            if ent is None:
                continue
            crate = ent[3]
            if (c and c[2]) or any(x and x[2] for x in ps):
                why[s] = "proc-macro"
                continue
            if names[crate] > 1:
                why[s] = "crate name with several versions"
                continue
            ok = True
            for rec in recs:
                if crate in rec["unwitnessed"]:
                    ok, why[s] = False, "unwitnessed"
                    break
                if crate not in rec["crates"]:
                    continue
                if c is None:
                    ok, why[s] = False, "reached crate absent from the consumer"
                    break
                digest, keys = rec["crates"][crate]
                done, cpid, _ = self._dep_status(c[0], c[1])
                if not cpid:
                    ok, why[s] = False, "consumer's release not bound to one profile"
                    break
                if rust_graph.slice_digest(keys, lambda k: self.own_digest(c[0], cpid, k)) \
                        != digest:
                    ok, why[s] = False, "slice differs"
                    break
            if ok:
                dropped.add(s)
                why[s] = "witnessed equal" if any(crate in r["crates"] for r in recs) \
                    else "not reached"
        return dropped, True, why

    def _graph_slots(self, row):
        """Slots of the crates loaded into R's crate graph: reachable through
        --extern edges without passing a proc macro (rustc loads a proc-macro
        crate, not its dependencies; nor does the macro load proc_macro for R)."""
        out, seen, stack = set(), set(), [row["key"]]
        while stack:
            r = self.rows.get(stack.pop())
            for k in (r or {}).get("externs") or ():
                d = self.rows.get(k)
                if d is None or k in seen:
                    continue
                seen.add(k)
                if "proc-macro" in (d.get("crate_types") or ()):
                    continue
                pkg = d.get("package") or {}
                if pkg.get("kind") == "registry":
                    out.add(slot_of(pkg["name"], pkg["version"]))
                stack.append(k)
        return out

    def _sysroot_ok(self, shard, pids, cslots, row=None):
        """The consumer's crate graph loads exactly the producer's toolchain crates.

        A release's published `sysroot` covers its own whole graph. The union over
        the consumer's bound dependencies is contained in the consumer's graph,
        which adds only R's own loads (contained in the producer's set): equality
        of that union with the producer's set witnesses equal graphs."""
        want = {tuple(shard["profiles"][p].get("sysroot") or ()) for p in pids}
        if len(want) != 1 or not next(iter(want)):
            return False
        got = set()
        keep = self._graph_slots(row) if row is not None else set(cslots)
        for s_, e in cslots.items():
            if s_ not in keep:
                continue
            if e is None:
                return False
            pid = self._dep_status(e[0], e[1])[1] if e[1] is not None else None
            sh = self.shard(e[0])
            if sh is None:
                return False
            if pid and sh["profiles"][pid].get("sysroot") is not None:
                got |= set(sh["profiles"][pid]["sysroot"])
                continue
            used = self.dep_pids.get((e[0], e[1]))
            if used and all(sh["profiles"][p].get("sysroot") is not None for p in used):
                # Bound by delta composition: what the composed profiles load.
                for p in used:
                    got |= set(sh["profiles"][p]["sysroot"])
                continue
            # Not bound to one profile: the release's set, if every published
            # profile of it (all features, both targets) has the same one.
            sets = {tuple(v.get("sysroot") or ("?",)) for v in sh["profiles"].values()}
            if len(sets) != 1 or ("?",) in sets:
                return False
            got |= set(next(iter(sets)))
        want = set(next(iter(want)))
        if got == want:
            return True
        # R's own loads are at least the producer's set less what the producer-side
        # dependencies load (recorded by the slice run).
        sl = self.slices(shard["release"]) if self.use_slices else {}
        dsys = {tuple((sl.get(p) or {}).get("deps_sysroot") or ("?",)) for p in pids}
        if len(dsys) == 1 and ("?",) not in dsys and got <= want and \
                got | (want - set(next(iter(dsys)))) == want:
            return True
        # R itself loads std (and everything std loads): the producer's set less
        # what only a dependency can add (proc_macro, test) is loaded by R anyway.
        return bool(shard.get("surely_std")) and "std" in want and got <= want and \
            not ((want - got) & {"proc_macro", "test"})

    def _macro_bad(self, shard, pids, cslots, eff_w):
        """Files whose macro expansions may differ: a macro's defining crate is an
        effective change, or a proc macro's release, class or own closure differs
        (expansion provenance)."""
        pslots = {}
        for p in pids:
            pslots.update(shard["profiles"][p]["closure"])
        eff_crates = {(cslots.get(s) or pslots.get(s) or [None] * 4)[3] for s in eff_w}
        cby = {e[3]: e for e in cslots.values() if e}
        pby = {e[3]: e for e in pslots.values() if e}
        bad_crates = set()
        for crate in {c for cs in shard.get("macro_prov", {}).values() for c in cs}:
            if crate in eff_crates:
                bad_crates.add(crate)
                continue
            c, p = cby.get(crate), pby.get(crate)
            if not ((c and c[2]) or (p and p[2])):
                continue
            if c is None or p is None or c[:2] != p[:2]:
                bad_crates.add(crate)
                continue
            want = {shard["profiles"][pp].get("proc_closures", {}).get(crate) for pp in pids}
            if len(want) != 1 or self._proc_digest(crate, cslots) not in want:
                bad_crates.add(crate)
        return {f for f, cs in shard.get("macro_prov", {}).items() if bad_crates & set(cs)}

    def _proc_digest(self, crate, cslots):
        if crate not in self._proc:
            keys = [r["key"] for r in self.client["units"] if r.get("crate") == crate
                    and "proc-macro" in (r.get("crate_types") or ())]
            self._proc[crate] = proc_closure_digest(self.rows, keys[0], self.rustc, self.vocab) \
                if len(keys) == 1 else None
        return self._proc[crate]

    def vocab(self, name, version):
        e = self.releases.get(f"{name}@{version}")
        return None if e is None or e["vocabulary"] is None else tuple(e["vocabulary"])

    def units(self):
        return self._units

    def unit_class(self, r):
        vocab = self.vocab(*split_release(r["release_identity"]))
        return None if vocab is None else class_key(r["material"], vocab, self.rustc)[0]

    def bind_all(self):
        out = {}
        for r in self.units():
            out[r["key"]] = self.bind_unit(r)
        return out

    def _dep_status(self, rid, cls):
        """Status of a dependency in this configuration, binding it first if needed."""
        k = (rid, cls)
        if k in self.status:
            return self.status[k]
        self.status[k] = (False, None, None)  # cycle guard
        for r in self.by_rid.get(rid, ()):
            if self.unit_class(r) == cls:
                self.bind_unit(r)
                break
        return self.status[k]

    def bind_unit(self, row):
        if row["key"] not in self.results:
            self.results[row["key"]] = self._bind_unit(row)
        return self.results[row["key"]]

    def _changes(self, cslots, pslots, ignore=()):
        changed, effective = [], []
        for s in sorted(set(cslots) | set(pslots)):
            if s in ignore:
                continue
            c, p = cslots.get(s), pslots.get(s)
            if c is not None and p is not None and c[0] == p[0] and c[1] == p[1] \
                    and c[1] is not None:
                continue
            changed.append(s)
            if not self._equivalent(c, p):
                effective.append(s)
        return changed, effective

    def _choose(self, row, shard, cls, cslots):
        """(mode, pids, reference pid, changed, effective) or a unit-level cause.

        mode 'class': a profile in the unit's own condition class; among several,
        the one whose closure differs least. mode 'sandwich': the consumer's
        projected features lie between the `default` and `all` profiles of its
        target, every other class input equals both, and the release's feature
        predicates are monotone; only facts equal under both profiles bind.
        """
        best = None
        cands = []
        for pid, prof in sorted(shard["profiles"].items()):
            if prof["class"] != cls:
                continue
            ch, eff = self._changes(cslots, prof["closure"])
            cands.append([(len(eff), len(ch)), ("class", [pid], pid, ch, eff)])
        if len(cands) > 1 and self.use_slices and any(e for (_, c) in cands for e in [c[4]]):
            # Round 3: rank by the changes left after reached-item witnesses (a
            # pairwise table removes one; a profile without a slice keeps all).
            for c in cands:
                dropped, sliced, _ = self._witness(set(c[1][4]), shard, c[1][1], cslots, row)
                c[0] = (len(set(c[1][4]) - dropped),) + c[0]
        for rank, choice in cands:
            if best is None or rank < best[0]:
                best = (rank, choice)
        if best:
            return best[1]
        rec = class_key(row["material"], self.vocab(*split_release(row["release_identity"])),
                        self.rustc)[1]
        target = rec["target"]
        got = self._compose_choice(shard, rec, cslots)
        if not isinstance(got, str):
            return got
        delta_cause = got
        lo, hi = shard["profiles"].get(f"default-{target}"), shard["profiles"].get(f"all-{target}")
        if lo is None or hi is None:
            return delta_cause
        same = all(lo["class_record"][k] == rec[k] == hi["class_record"][k]
                   for k in rec if k != "features")
        f, flo, fhi = set(rec["features"]), set(lo["class_record"]["features"]), \
            set(hi["class_record"]["features"])
        if not same or not (flo <= f <= fhi) or not shard.get("monotone"):
            return delta_cause
        # Optional dependencies enabled only under `all` and not by the consumer
        # cannot affect facts equal under both profiles (monotone presence).
        only_hi = {s for s in hi["closure"] if s not in lo["closure"] and s not in cslots}
        ch, eff = self._changes(cslots, hi["closure"], ignore=only_hi)
        missing_lo = [s for s in lo["closure"] if s not in cslots]
        if missing_lo:
            return "condition class not produced (consumer lacks a dependency of `default`)"
        return ("sandwich", [f"default-{target}", f"all-{target}"], f"all-{target}", ch, eff)

    def _compose_choice(self, shard, rec, cslots):
        """mode 'delta': the base profile (default, else none) plus one single-feature
        delta per consumer feature not in the base, on a release whose composition the
        producer verified against `all`."""
        target, feats = rec["target"], set(rec["features"])
        causes = []
        for base in ("default", "none"):
            bp = f"{base}-{target}"
            b = shard["profiles"].get(bp)
            if b is None:
                causes.append(f"no {base} profile")
                continue
            bf = set(b["class_record"]["features"])
            if not bf <= feats:
                causes.append(f"features not a superset of {base}")
                continue
            add = shard.get("additive", {}).get(bp) or {}
            if not add.get("verified"):
                causes.append("composition not verified against all" if add.get("checked")
                              else "no all profile to verify the composition")
                continue
            used, union = [bp], set(bf)
            ok = True
            for f in sorted(feats - bf):
                dp = f"{base}+{f[len(FEATURE):-1]}-{target}"
                d = shard["profiles"].get(dp)
                if d is None:
                    ok = False
                    causes.append("feature delta not produced")
                    break
                used.append(dp)
                union |= set(d["class_record"]["features"])
            if not ok:
                continue
            if union != feats:
                causes.append("feature set not composable from single-feature deltas")
                continue
            if any(shard["profiles"][p]["class_record"][k] != rec[k] for p in used
                   for k in rec if k != "features"):
                causes.append("other condition inputs differ")
                continue
            ch, eff = set(), set()
            for p in used:
                c, e = self._changes(cslots, shard["profiles"][p]["closure"],
                                     ignore={s for s in shard["profiles"][p]["closure"]
                                             if s not in cslots and p != bp})
                ch |= set(c)
                eff |= set(e)
            return ("delta", used, bp, sorted(ch), sorted(eff))
        return "condition class not produced (" + (causes[0] if causes else "none") + ")"

    def _bind_unit(self, row):
        rid = row["release_identity"]
        name, version = split_release(rid)
        res = {"release": rid, "parts": {}, "unit_cause": None, "profile": None,
               "changed": [], "changed_effective": [], "extra": {}}
        shard = self.shard(rid)
        vocab = self.vocab(name, version)
        if shard is None or vocab is None:
            res["unit_cause"] = "release not produced"
            return res
        cls = class_key(row["material"], vocab, self.rustc)[0]
        k = (rid, cls)
        cslots = closure_slots(self.rows, row["key"], self.rustc, self.vocab)
        got = self._choose(row, shard, cls, cslots)
        if isinstance(got, str):
            res["unit_cause"] = got
            self.status[k] = (False, None, None)
            return res
        mode, pids, pid, changed, effective = got
        if mode == "delta":
            self.dep_pids[k] = list(pids)
        prof = shard["profiles"][pid]
        pslots = prof["closure"]
        res["profile"] = "+".join(pids)
        res["extra"]["mode"] = mode
        versions = {s: split_release(e[0])[1] for s, e in cslots.items() if e}
        versions[slot_of(name, version)] = version
        res["changed"], res["changed_effective"] = changed, effective
        version_changed = set()
        for p in pids:
            ps_ = shard["profiles"][p]["closure"]
            version_changed |= {s for s in ps_ if ps_.get(s) and cslots.get(s)
                                and ps_[s][0] != cslots[s][0]}
        version_changed |= {s for s in pslots if not cslots.get(s)}
        hash_slots = set()
        for p in pids:
            hash_slots.update(shard["profiles"][p]["impl_hash_slots"])
        hash_risk = ("?" in hash_slots and bool(version_changed)) or \
            bool(version_changed & hash_slots)
        roots = {}
        for s, e in cslots.items():
            if e:
                roots[s] = (self.releases.get(e[0]) or {}).get("html_root")
        roots[slot_of(name, version)] = (self.releases.get(rid) or {}).get("html_root")
        res["extra"]["pids"] = list(pids)
        eff0 = set(effective)
        dropped, sliced, why = self._witness(eff0, shard, pids, cslots, row)
        eff = eff0 - dropped
        res["extra"]["witness"] = why
        res["extra"]["effective_after_witness"] = sorted(eff)
        if sliced:
            eff_rel = eff  # unreached changes are already dropped
        else:
            reach = self._reach(shard, pids, cslots)
            eff_rel = eff if reach is None else eff & reach
        res["extra"]["effective_unreachable"] = sorted(eff - eff_rel)
        ctx = {"versions": versions, "roots": roots, "eff": eff, "changed": bool(changed),
               "macro_eff": set(), "std_shadow": False, "eff_rel": eff_rel,
               "macro_bad": self._macro_bad(shard, pids, cslots, eff) if changed else set(),
               "primitive_ok": self._primitive_ok(
                   changed, cslots, pslots,
                   prof.get("std_loaded") if len({shard["profiles"][p].get("std_loaded")
                                                   for p in pids}) == 1 else None)}
        for s in eff:
            ctx["macro_eff"].update(shard["macro_files"].get(s, ()))
            e = cslots.get(s) or pslots.get(s)
            if e and e[3] in TOOLCHAIN_CRATES:
                ctx["std_shadow"] = True
        item_cause = None
        if eff:
            item_cause = "dependency interface changed (" + \
                ("proc-macro " if any((cslots.get(s) or pslots.get(s) or [0, 0, False])[2]
                                      for s in eff) else "") + "not equivalent)"
        sandwich = mode in ("sandwich", "delta")
        pidset = set(pids)

        def pick(vals):
            """The stored value for this binding, or (None, cause)."""
            if mode == "delta":
                return compose(vals, pids[0], pids[1:])
            hit = [v for v, ps in vals if pidset & set(ps)]
            if not hit:
                return None, None
            if sandwich:
                both = [v for v, ps in vals if pidset <= set(ps)]
                if len(both) != 1:
                    return None, "condition-dependent fact (consumer features between profiles)"
                return both[0], None
            return hit[0], None

        def items(part, render, extra_check=None):
            bound, unbound, complete = {}, {}, item_cause is None and not sandwich
            for key, vals in shard[part].items():
                stored, cause = pick(vals)
                if stored is None and cause is None:
                    continue
                if cause:
                    unbound[key] = cause
                    complete = False
                    continue
                if item_cause:
                    unbound[key] = item_cause
                    continue
                if extra_check:
                    cause = extra_check(stored)
                    if cause:
                        unbound[key] = cause
                        complete = False
                        continue
                value, missing = render(stored, versions)
                if value is None:
                    unbound[key] = "slot not in closure"
                    complete = False
                    continue
                bound[key] = value
            return {"bound": bound, "unbound": unbound, "complete": complete}

        def hash_check(stored):
            text = stored if isinstance(stored, str) else stored["t"]
            if hash_risk and ":for:" in text:
                return "impl member hash over a changed dependency version"
            return None
        res["parts"]["declarations"] = items("declarations", render_decl, hash_check)
        res["parts"]["exports"] = items("exports", substitute)
        d, e = res["parts"]["declarations"], res["parts"]["exports"]
        self.status[k] = (d["complete"] and e["complete"], pid if not sandwich else None,
                          prof["iface_digest"])
        # Unresolved exports: one multiset per binding.
        stored, cause = pick(shard["unresolved_exports"].get("*", []))
        bound, unbound, complete = {}, {}, item_cause is None and not sandwich
        if cause or item_cause:
            unbound["*"] = cause or item_cause
            complete = False
        else:
            vals = Counter()
            for x in stored or ():
                v, missing = substitute(x, versions)
                if v is None:
                    unbound["*"] = "slot not in closure"
                    complete = False
                else:
                    vals[v] += 1
            bound["*"] = vals
        res["parts"]["unresolved_exports"] = {"bound": bound, "unbound": unbound,
                                              "complete": complete}
        # References, grouped by site.
        bound, unbound, complete = {}, {}, not sandwich
        for site, vals in shard["references"].items():
            stored, cause = pick(vals)
            if stored is None and cause is None:
                continue
            if cause:
                unbound[site] = cause
                complete = False
                continue
            file = site.split(":", 1)[0]
            got_ = Counter()
            for t in stored:
                v, cause = self._bind_ref(t[1:], t[0], file, ctx)
                if v is None:
                    unbound[site] = cause
                    complete = False
                else:
                    got_[v] += 1
            if got_:
                bound[site] = got_
        res["parts"]["references"] = {"bound": bound, "unbound": unbound, "complete": complete}
        return res

    def _reach(self, shard, pids, cslots):
        """Slots whose items can reach R's expressions: what R's facts name, then what the
        bound public interfaces of those name, transitively. None when a crate on the
        way is not bound (its interface is unknown).

        By the orphan rule a crate's impls involve its own types or traits, so a
        crate outside this set cannot add a method candidate R resolves against."""
        frontier = set()
        for p in pids:
            frontier |= set(shard["profiles"][p].get("mentions") or ())
        seen = set()
        while frontier:
            s = frontier.pop()
            if s in seen:
                continue
            seen.add(s)
            e = cslots.get(s)
            if e is None:
                if s in cslots:
                    return None
                continue  # not a dependency in this closure (R itself, or absent)
            if e[1] is None:
                return None
            done, pid, _ = self._dep_status(e[0], e[1])
            sh = self.shard(e[0]) if pid else None
            if sh is None:
                return None
            frontier |= set(sh["profiles"][pid].get("mentions_iface") or ()) - seen
        return seen

    def _primitive_ok(self, changed, cslots, pslots, prod_std=None):
        """Whether std is in the consumer's crate graph exactly when it was in the producer's.

        Primitive pages link to std when std is loaded anywhere in the graph. A
        crate's published `std_loaded` covers its own graph. Consumer side: any
        bound closure crate with std loaded puts std in the graph; if the
        producer's graph had no std, the release itself does not load it, so the
        consumer's graph has none when every closure crate is bound without std.
        """
        if not changed:
            return True
        if prod_std is None:
            return False
        flags = []
        for s, e in cslots.items():
            if e is None or e[1] is None:
                flags.append(None)
                continue
            done, pid, _ = self._dep_status(e[0], e[1])
            sh = self.shard(e[0]) if pid else None
            flags.append(sh["profiles"][pid].get("std_loaded") if sh else None)
        if any(f is True for f in flags):
            return prod_std is True
        if prod_std is False and all(f is False for f in flags):
            return True
        return False

    def _equivalent(self, c, p):
        """A changed dependency whose interface, as this release sees it, is unchanged.

        Both sides must be produced: the consumer's dependency bound completely
        from a profile, the producer's dependency release produced under a class
        equal to the one it had in the producer's build. Proc macros never
        qualify (their behaviour is not in an interface).
        """
        if c is None or p is None or c[1] is None or p[1] is None or c[2] or p[2]:
            return False
        done, _, cdig = self._dep_status(c[0], c[1])
        if not done or cdig is None:
            return False
        psh = self.shard(p[0])
        if psh is None:
            return False
        pdig = next((v["iface_digest"] for v in psh["profiles"].values() if v["class"] == p[1]),
                    None)
        return pdig is not None and pdig == cdig

    def _bind_ref(self, target, ec, file, ctx):
        versions, roots, eff = ctx["versions"], ctx["roots"], ctx["eff"]
        if target.startswith("url!"):
            if ctx["changed"]:
                return None, "html_root_url link not attributable to a release"
            return target[4:], None
        if target.startswith("url|@root:"):
            slot, _, rest = target[len("url|@root:"):].partition("|")
            root = roots.get(slot)
            if root is None:
                return None, "html_root_url of the bound release unknown"
            value = f"url|{root}{rest}"
            owner = slot
        else:
            value, missing = substitute(target, versions)
            if value is None:
                return None, "slot not in closure"
            owner = target.partition("|")[0]
        if ec == "s" and ctx["changed"]:
            return None, "span shared by macro-generated items, closure differs"
        if ec == "m" and not ctx["primitive_ok"]:
            return None, "primitive page location (std in graph) not witnessed"
        if file in ctx["macro_bad"]:
            return None, "site in a file whose macro expansion provenance changed"
        if not eff:
            return value, None
        if ec == "a" and owner in eff:
            return None, "site text does not name the target (alias), target crate changed"
        if ec == "t" and ctx["eff_rel"]:
            return None, "type-dependent edge, dependency interface changed"
        if file in ctx["macro_eff"]:
            return None, "site in a file invoking a changed dependency's macro"
        if owner == "toolchain" and ctx["std_shadow"]:
            return None, "a changed dependency is named like a toolchain crate"
        if owner in eff:
            ok = self._route_witness(owner, target, versions)
            if not ok:
                return None, "path witness failed or unavailable"
        return value, None

    def _route_witness(self, slot, target, versions):
        """The target item exists in the bound dependency and its name is unambiguous there."""
        page = target.partition("|")[2] if not target.startswith("url|@root:") else \
            target.partition("@root:")[2].partition("|")[2]
        it = url_item(page)
        if it is None:
            return False
        path, kind = it
        name, _, _ = slot.partition("@~")
        rid = f"{name}@{versions.get(slot)}"
        st = None
        for r in self.by_rid.get(rid, ()):
            st = self.status.get((rid, self.unit_class(r)))
            break
        if not st or not st[0]:
            return False
        sh = self.shard(rid)
        pid = st[1]
        if not any(pid in ps for _, ps in sh["declarations"].get(f"{path}|{kind}", ())):
            return False
        leaf = path.rsplit("::", 1)[-1]
        want = f"|{path}|{kind}"
        for key, vals in sh["exports"].items():
            if key.split("|", 1)[0].rsplit("::", 1)[-1] != leaf:
                continue
            for v, ps in vals:
                if pid in ps and want not in v:
                    return False
        return True


# ------------------------------------------------------------------ local facts (ground truth)

def local_facts(client_id):
    """{unit key: facts} of a configuration, in release-identity form (00's facts)."""
    project, config = client_id.split("/")
    d = json.loads((ROOT / "facts" / project / config / "units.json").read_text())
    out = {}
    for r in d["units"]:
        if r["tool"] == "rustdoc" and r.get("release_facts") \
                and (r.get("package") or {}).get("kind") == "registry":
            out[r["key"]] = ROOT / "facts" / project / config / r["release_facts"]
    return out


def compare_unit(bound, facts_path):
    facts = common.zload(facts_path)
    absent = "not in the producer facts of this class" if bound.get("profile") else \
        (bound.get("unit_cause") or "unbound")
    out = {}
    parts = bound["parts"]
    if not parts:
        cause = bound["unit_cause"]
        parts = {p: {"bound": {}, "unbound": {}, "complete": False} for p in common.PARTS}
        absent = cause
    local = {k: local_decl(v) for k, v in (facts.get("declarations") or {}).items()}
    p = parts["declarations"]
    out["declarations"] = common.compare_keyed(p["bound"], p["unbound"], local, p["complete"],
                                               absent)
    local = {k: common.canonical(v) for k, v in (facts.get("exports") or {}).items()}
    p = parts["exports"]
    out["exports"] = common.compare_keyed(p["bound"], p["unbound"], local, p["complete"], absent)
    local = {"*": Counter(common.canonical(u) for u in facts.get("unresolved_exports") or ())}
    if not local["*"]:
        local = {}
    p = parts["unresolved_exports"]
    out["unresolved_exports"] = common.compare_multiset(
        {k: v for k, v in p["bound"].items() if v}, p["unbound"], local, p["complete"], absent)
    if facts.get("references") is not None:
        p = parts["references"]
        out["references"] = common.compare_multiset(p["bound"], p["unbound"],
                                                    common.ref_groups(facts["references"]),
                                                    p["complete"], absent)
    return out


def client_files():
    return sorted(CLIENTS.glob("*.json.zst"))


def extra_metrics(rows):
    """Binding modes, changed dependencies, witnesses, and pairwise binding tables.

    A pairwise table is keyed (release R, producer profile, dependency D, D's
    witness class). Every changed dependency left effective after the
    reached-item witness names one; the facts it would supply are the unit's
    facts left unbound because of D (round 3 builds them: rust_pairwise)."""
    modes, eff_slots, tables, unbound = Counter(), Counter(), set(), Counter()
    wit, before, after, used, multi = Counter(), 0, 0, Counter(), 0
    for r in rows:
        for u in r["units"]:
            ex = u.get("extra") or {}
            mode = ex.get("mode")
            modes[mode or (u["unit_cause"] or "none")] += 1
            if (u.get("profile") or "").startswith("pw~"):
                used[u["profile"].split("~")[1].rpartition("@")[0]] += 1
            for v in (ex.get("witness") or {}).values():
                wit[v] += 1
            before += bool(u.get("changed_effective"))
            eff = ex.get("effective_after_witness")
            if eff is None:
                eff = u.get("changed_effective") or []
            after += bool(eff)
            multi += len(eff) > 1
            for s in eff:
                eff_slots[s.partition("@~")[0]] += 1
                tables.add((u["release"], u["profile"], s))
            if eff:
                for p, res in u["parts"].items():
                    for c, n in res["unbound"].items():
                        if "dependency" in c or "type-dependent" in c or "macro" in c \
                                or "witness" in c or "target crate changed" in c:
                            unbound[p] += n
    return {"units_by_mode": dict(modes.most_common()),
            "units_with_effective_change": before,
            "units_with_effective_change_after_witness": after,
            "units_with_several_after_witness": multi,
            "witness_outcomes": dict(wit.most_common()),
            "effective_changed_dependencies_top": dict(eff_slots.most_common(15)),
            "pairwise_tables_still_needed": len(tables),
            "facts_waiting_on_pairwise_tables": dict(unbound),
            "units_bound_through_pairwise_tables": dict(used.most_common())}
