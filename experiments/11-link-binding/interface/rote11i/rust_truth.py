"""Ground truth for the consumer's own crates: 00's rustdoc output, read-only.

References: rustdoc --generate-link-to-definition source pages of the
consumer's own crate (parsed like rote00.facts.references). A link into a
dependency is `rote-extern://<artifact>/<crate-relative item URL>`; the
artifact names the dependency's compiled unit, mapped to its release through
00's invocation records.

Declarations: the own crate's rustdoc JSON (bins are documented with private
items): every named item with a span in the crate's own files.
"""

import html
import json
import os
import re
from compression import zstd

ANCHOR = re.compile(r'<a href=#\d+ id=\d+ data-nosnippet>\d+</a>')
TOKEN = re.compile(r'<a href="([^"]*)">|</a>|<[^>]+>|[^<]+')
EXTERN_LINK = re.compile(r'^rote-extern://(?P<artifact>[^/]+)/(?P<url>.*)$')
STD_LINK = re.compile(r'^https://doc\.rust-lang\.org/nightly/(?P<url>.*)$')


def normalize_url(url):
    """Canonical item URL: trait required/provided methods share one anchor."""
    return url.replace("#tymethod.", "#method.")


def references(html_root):
    """[(file, line(1-based), col(chars), len, href)] for every link in the crate's pages."""
    out = []
    pages = 0
    if not os.path.isdir(html_root):
        return out, pages
    for dirpath, _dirs, files in os.walk(html_root):
        for fn in sorted(files):
            if not fn.endswith(".html"):
                continue
            pages += 1
            page = os.path.join(dirpath, fn)
            rel = os.path.relpath(page, html_root)[:-len(".html")]
            with open(page, encoding="utf-8") as handle:
                text = handle.read()
            start, end = text.find("<code>"), text.rfind("</code>")
            if start < 0 or end < 0:
                continue
            body = text[start + len("<code>"):end]
            for line_no, line in enumerate(body.split("\n"), start=1):
                line = ANCHOR.sub("", line, count=1)
                col, pending = 0, None
                for m in TOKEN.finditer(line):
                    tok = m.group(0)
                    if m.group(1) is not None:
                        pending = (m.group(1), col)
                    elif tok == "</a>":
                        if pending:
                            out.append((rel, line_no, pending[1], col - pending[1], pending[0]))
                        pending = None
                    elif tok.startswith("<"):
                        continue
                    else:
                        col += len(html.unescape(tok))
    return out, pages


DOCS_RS = re.compile(r'^https://docs\.rs/(?P<pkg>[^/]+)/(?P<version>[^/]+)/(?P<url>(?P<crate>[^/]+)/.*)$')


def own_reexports(json_path):
    """Own crate doc pages of re-exported foreign items -> (crate name, crate-relative URL).

    rustdoc inlines `pub use dep::Item` in the own crate's docs and links uses of
    `Item` to that inlined page (`own/quantity/type.Time.html`), although the
    item is the dependency's. Read from the own crate's rustdoc JSON (truth side).
    """
    out = {}
    if json_path is None or not os.path.isfile(json_path):
        return out
    with open(json_path, "rb") as handle:
        doc = json.loads(zstd.decompress(handle.read()))
    idx, paths, ext = doc["index"], doc["paths"], doc.get("external_crates", {})
    crate = idx[str(doc["root"])]["name"]
    for mid, m in idx.items():
        if m.get("crate_id") != 0 or "module" not in m["inner"]:
            continue
        mentry = paths.get(mid)
        mpath = mentry["path"] if mentry else ([crate] if m["inner"]["module"].get("is_crate") else None)
        if mpath is None:
            continue
        for child in m["inner"]["module"]["items"]:
            u = idx.get(str(child), {}).get("inner", {}).get("use")
            if not u or u.get("is_glob") or u.get("id") is None:
                continue
            e = paths.get(str(u["id"]))
            if e is None or e["crate_id"] == 0:
                continue
            kind_prefix = _PREFIX.get(e["kind"])
            if not kind_prefix:
                continue
            page = "/".join(mpath) + f"/{kind_prefix}.{u['name']}.html"
            target = "/".join(e["path"][:-1]) + f"/{kind_prefix}.{e['path'][-1]}.html"
            out[page] = (ext.get(str(e["crate_id"]), {}).get("name", e["path"][0]), target)
    return out


_PREFIX = {"struct": "struct", "enum": "enum", "union": "union", "trait": "trait", "function": "fn",
           "type_alias": "type", "constant": "constant", "static": "static", "macro": "macro"}


def classify_target(href, artifacts, crate_releases=None):
    """('dependency', release, url) | ('toolchain', None, url) | ('own', None, href) | ('other', None, href).

    Crates that set `html_root_url` (anyhow, log, ...) are linked as
    docs.rs URLs instead of `rote-extern://`; the item URL after the version is
    the same crate-relative URL, and the crate maps to the closure's release
    of that crate (by version when several are locked).
    """
    m = DOCS_RS.match(href)
    if m and crate_releases is not None:
        rels = crate_releases.get(m["crate"].replace("-", "_"), set())
        exact = [r for r in rels if r.endswith("@" + m["version"])]
        pick = exact[0] if exact else (sorted(rels)[0] if len(rels) == 1 else None)
        if pick:
            return ("dependency", pick, normalize_url(m["url"]))
        return ("dependency", "unknown:" + m["crate"], normalize_url(m["url"]))
    m = EXTERN_LINK.match(href)
    if m:
        stem = m["artifact"].rsplit(".", 1)[0]
        release = artifacts.get(stem)
        return ("dependency", release or "unknown:" + stem, normalize_url(m["url"]))
    m = STD_LINK.match(href)
    if m:
        return ("toolchain", None, normalize_url(m["url"]))
    if href.startswith(("http://", "https://")):
        return ("other", None, href)
    return ("own", None, href)


def ref_kind(url, prev_char):
    """Reference kind for the breakdown, from the target URL and the source text before it."""
    frag = url.split("#", 1)[1] if "#" in url else ""
    page = url.split("#", 1)[0].rsplit("/", 1)[-1]
    dotted = prev_char == "."
    if frag.startswith("method."):
        return "method call (type-dependent)" if dotted else "associated fn via path"
    if frag.startswith("structfield.") or ".field." in frag:
        return "field access (type-dependent)" if dotted else "field in pattern/literal"
    if frag.startswith(("associatedtype.", "associatedconstant.")):
        return "associated item via path"
    if frag.startswith("variant."):
        return "enum variant"
    if page.startswith("macro."):
        return "macro_rules! macro"
    if page.startswith(("derive.", "attr.")):
        return "proc macro (derive/attribute)"
    if page == "index.html":
        return "crate/module path segment"
    if page.startswith(("trait.", "struct.", "enum.", "union.", "type.", "traitalias.")):
        return "type/trait path"
    if page.startswith(("fn.", "constant.", "static.")):
        return "fn/const/static path"
    return "other"


DECL_KINDS = {"module", "struct", "enum", "union", "trait", "function", "constant", "static",
              "type_alias", "variant", "struct_field", "macro", "assoc_const", "assoc_type",
              "trait_alias"}


def declarations(json_path, src_root, cwd):
    """[(file relative to src_root, name, kind, begin_line, end_line)] of the own crate.

    Span file names are relative to the rustdoc invocation's cwd (or absolute).
    """
    if json_path is None or not os.path.isfile(json_path):
        return []
    with open(json_path, "rb") as handle:
        doc = json.loads(zstd.decompress(handle.read()))
    out = []
    root = os.path.realpath(src_root)
    # Items generated by derive macros (#[automatically_derived] impls) have no
    # name token in the source; they are not declarations an indexer can see.
    derived = set()
    for it in doc["index"].values():
        if it.get("crate_id") == 0 and "impl" in it["inner"] and any(
                "automatically_derived" in (a if isinstance(a, str) else json.dumps(a))
                for a in it.get("attrs", [])):
            derived.update(str(x) for x in it["inner"]["impl"]["items"])
    for iid, it in doc["index"].items():
        if it.get("crate_id") != 0 or not it.get("name") or not it.get("span") or iid in derived:
            continue
        kind = next(iter(it["inner"]))
        if kind not in DECL_KINDS:
            continue
        if kind == "struct_field" and it["name"].isdigit():
            continue  # tuple fields have no name token
        if kind == "module" and it["inner"]["module"].get("is_crate"):
            continue
        fn = os.path.realpath(os.path.join(cwd, it["span"]["filename"]))
        if not fn.startswith(root + os.sep):
            continue
        out.append((os.path.relpath(fn, root), it["name"], kind,
                    it["span"]["begin"][0], it["span"]["end"][0]))
    return out
