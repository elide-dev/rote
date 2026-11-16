"""Derive canonical, machine-independent facts per unit from one extracted run.

For every documented unit this writes three fact sets:
  * declarations: public items with a crate path, kind, normalized span, docs,
    and a canonical signature (rustdoc ids replaced by stable paths);
  * exports: public names reachable from the crate root, with re-exports and
    globs expanded where rustdoc resolved them (unresolved ones are recorded);
  * references: compiler-resolved source links (file, line, column, target).

Facts contain no absolute paths, rustdoc-internal ids, or Cargo hashes; units
with equal exact-context keys must therefore produce byte-identical facts.
"""

import glob
import hashlib
import html
import json
import os
import re
import subprocess
import sys
from compression import zstd

from . import keys, manifest, paths, projection

FACTS = paths.BUILD / "facts"
RELEASE_SCHEME = "release-identity-v1"
ANCHOR = re.compile(r'<a href=#\d+ id=\d+ data-nosnippet>\d+</a>')
TOKEN = re.compile(r'<a href="([^"]*)">|</a>|<[^>]+>|[^<]+')
LOCAL_LINK = re.compile(r'^(?P<file>[^#]*\.html)?#(?P<a>\d+)(?:-(?P<b>\d+))?$')
EXTERN_LINK = re.compile(r'^rote-extern://(?P<artifact>[^/]+)/(?P<url>.*)$')
STD_LINK = re.compile(r'^https://doc\.rust-lang\.org/nightly/(?P<url>.*)$')


def canonical_bytes(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(obj):
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


# ---------------------------------------------------------------- rustdoc JSON

class Doc:
    def __init__(self, data, norm, extern_keys):
        self.data = data
        self.index = data["index"]
        self.paths = data["paths"]
        self.norm = norm
        self.crates = {"0": None}
        for cid, crate in data["external_crates"].items():
            # Exactness: an external crate is identified by the artifact it was
            # compiled against, when that artifact came from this closure.
            artifact = crate.get("path") or ""
            self.crates[str(cid)] = extern_keys.get(artifact) or f"crate:{crate['name']}"

    def path_name(self, item_id):
        entry = self.paths.get(str(item_id))
        if entry is None:
            item = self.index.get(str(item_id))
            if item is not None:
                return f"local-unpathed:{item.get('name')}:{_kind(item)}"
            return "unknown"
        crate = self.crates.get(str(entry["crate_id"]), f"crate#{entry['crate_id']}")
        prefix = "self" if crate is None else crate
        return f"{prefix}|{'::'.join(entry['path'])}|{entry['kind']}"

    def canon(self, value, key=None):
        """Replace numeric item ids with stable names; normalize paths."""
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k in ("id", "trait_id", "parent") and isinstance(v, int):
                    out[k] = self.path_name(v)
                elif k == "crate_id" and isinstance(v, int):
                    out[k] = self.crates.get(str(v)) or "self"
                elif k in ("items", "impls", "implementations", "fields", "variants",
                           "blanket_impls", "synthetic_impls") \
                        and isinstance(v, list) and all(isinstance(x, int) for x in v):
                    out[k] = sorted(self.member_name(x) for x in v)
                elif k == "links" and isinstance(v, dict):
                    out[k] = {lk: self.path_name(lv) for lk, lv in v.items()}
                else:
                    out[k] = self.canon(v, k)
            return out
        if isinstance(value, list):
            return [self.canon(v) for v in value]
        if isinstance(value, str) and ("/" in value):
            return self.norm(value)
        return value

    def member_name(self, item_id):
        item = self.index.get(str(item_id))
        if item is None:
            return self.path_name(item_id)
        name = item.get("name")
        kind = _kind(item)
        if kind == "impl":
            inner = item["inner"]["impl"]
            trait = inner.get("trait")
            trait_name = self.path_name(trait["id"]) if trait else "inherent"
            for_hash = digest(self.canon(inner.get("for")))[:16]
            return f"impl:{trait_name}:for:{for_hash}"
        return f"{kind}:{name}"

    def span(self, item):
        span = item.get("span")
        if not span:
            return None
        return {"file": self.norm(span["filename"]), "begin": span["begin"], "end": span["end"]}


def _kind(item):
    inner = item.get("inner") or {}
    return next(iter(inner)) if isinstance(inner, dict) and inner else "unknown"


def declarations(doc):
    out = {}
    for item_id, entry in doc.paths.items():
        if entry["crate_id"] != 0:
            continue
        item = doc.index.get(item_id)
        if item is None or item.get("visibility") != "public":
            continue
        path = "::".join(entry["path"])
        fact = {
            "path": path,
            "kind": entry["kind"],
            "span": doc.span(item),
            "docs": item.get("docs"),
            "deprecation": item.get("deprecation"),
            "attrs": doc.canon(item.get("attrs")),
            "signature": doc.canon(item.get("inner")),
            "links": {k: doc.path_name(v) for k, v in (item.get("links") or {}).items()},
        }
        out[f"{path}|{entry['kind']}"] = fact
    return out


def exports(doc):
    """Public names reachable from the crate root."""
    names = {}
    unresolved = []
    root = doc.index[str(doc.data["root"])]
    crate = root["name"]

    def walk(module_id, prefix, seen):
        if module_id in seen:
            return
        seen = seen | {module_id}
        module = doc.index.get(str(module_id))
        if module is None:
            return
        for child_id in module["inner"]["module"]["items"]:
            child = doc.index.get(str(child_id))
            if child is None or child.get("visibility") != "public":
                continue
            kind = _kind(child)
            if kind == "use":
                use = child["inner"]["use"]
                target = use.get("id")
                if use.get("is_glob"):
                    target_item = doc.index.get(str(target)) if target is not None else None
                    if target_item is not None and _kind(target_item) == "module":
                        walk(target, prefix, seen)
                    else:
                        unresolved.append({"at": "::".join(prefix), "glob": use["source"]})
                    continue
                if target is None:
                    unresolved.append({"at": "::".join(prefix), "use": use["source"]})
                    continue
                target_item = doc.index.get(str(target))
                target_kind = _kind(target_item) if target_item else \
                    doc.paths.get(str(target), {}).get("kind", "unknown")
                path = "::".join([*prefix, use["name"]])
                names[f"{path}|{target_kind}"] = {"path": path, "kind": target_kind,
                                                  "target": doc.path_name(target)}
                if target_item is not None and target_kind == "module":
                    walk(target, [*prefix, use["name"]], seen)
                continue
            name = child.get("name")
            if name is None:
                continue  # impls and other unnamed items are not names
            path = "::".join([*prefix, name])
            names[f"{path}|{kind}"] = {"path": path, "kind": kind,
                                       "target": doc.path_name(child_id)}
            if kind == "module":
                walk(child_id, [*prefix, name], seen)

    walk(doc.data["root"], [crate], frozenset())
    return names, sorted(unresolved, key=lambda u: json.dumps(u, sort_keys=True))


def local_targets(doc):
    """Map (file, first line, last line) of public pathed items to a doc URL target."""
    out = {}
    for item_id, entry in doc.paths.items():
        if entry["crate_id"] != 0:
            continue
        item = doc.index.get(item_id)
        if item is None or not item.get("span"):
            continue
        span = item["span"]
        url = "/".join(entry["path"][:-1]) + f"/{entry['kind']}.{entry['path'][-1]}.html"
        out[(doc.norm(span["filename"]), span["begin"][0], span["end"][0])] = url
    return out


# ---------------------------------------------------------------- references

def references(html_root, crate_name, self_key, extern_keys, local_map, norm, src_dir):
    """Parse compiler-resolved links in rendered source pages."""
    src_root = os.path.join(html_root, "src", crate_name)
    occurrences = []
    if not os.path.isdir(src_root):
        return occurrences, {"pages": 0}
    pages = 0
    for page in sorted(glob.glob(os.path.join(src_root, "**", "*.html"), recursive=True)):
        pages += 1
        raw_rel = os.path.relpath(page, src_root)[:-len(".html")]
        rel = source_name(raw_rel, norm)
        with open(page, encoding="utf-8") as handle:
            text = handle.read()
        start = text.find("<code>")
        end = text.rfind("</code>")
        if start < 0 or end < 0:
            continue
        body = text[start + len("<code>"):end]
        for line_no, line in enumerate(body.split("\n"), start=1):
            line = ANCHOR.sub("", line, count=1)
            col = 0
            pending = None
            for m in TOKEN.finditer(line):
                tok = m.group(0)
                if m.group(1) is not None:
                    pending = (m.group(1), col)
                elif tok == "</a>":
                    if pending:
                        href, c0 = pending
                        target = _target(href, raw_rel, crate_name, self_key, extern_keys,
                                         local_map, norm, src_dir)
                        occurrences.append({"file": rel, "line": line_no, "col": c0,
                                            "len": col - c0, "target": target})
                    pending = None
                elif tok.startswith("<"):
                    continue
                else:
                    col += len(html.unescape(tok))
    return occurrences, {"pages": pages}


def source_name(rel, norm):
    """Name a rendered source file without machine paths.

    Files outside the package (generated code in OUT_DIR) are rendered under
    their absolute path with the leading slash removed.
    """
    absolute = "/" + rel
    normalized = norm(absolute)
    return normalized if normalized != absolute else rel


def _target(href, raw_rel, crate_name, self_key, extern_keys, local_map, norm, src_dir):
    """Canonical target of one source link.

    Exact targets name the defining unit's key: `<rustc key>|<doc url>` or
    `<rustc key>|src:<file>#<lines>` (locals and unpathed items). Inexact ones
    are labeled: `toolchain|`, `crate:<name>|` (a documented crate that is not
    a direct extern), and `url|` (html_root_url links such as docs.rs, which
    name a version but not an exact context).
    """
    m = EXTERN_LINK.match(href)
    if m:
        key = extern_keys.get(m["artifact"], "unproduced:" + m["artifact"])
        return f"{key}|{m['url']}"
    m = STD_LINK.match(href)
    if m:
        return f"toolchain|{m['url']}"
    m = LOCAL_LINK.match(href)
    if m:
        page = m["file"] or os.path.basename(raw_rel) + ".html"  # "#N": same page
        raw = os.path.normpath(os.path.join(os.path.dirname(raw_rel), page))[:-5]
        target_file = source_name(raw, norm)
        first = int(m["a"])
        last = int(m["b"] or m["a"])
        span_file = target_file if target_file.startswith("$") else f"{src_dir}/{target_file}"
        url = local_map.get((span_file, first, last))
        if url:
            return f"{self_key}|{url}"
        return f"{self_key}|src:{target_file}#{first}-{last}"
    if href.startswith(("http://", "https://")):
        return f"url|{href}"
    if not href.startswith("#") and ":" not in href:
        # Relative documentation URL, resolved from src/<crate>/<page dir>.
        url = os.path.normpath(os.path.join("src", crate_name, os.path.dirname(raw_rel), href))
        first = url.split("/", 1)[0]
        if first == crate_name:
            return f"{self_key}|{url}"
        return f"crate:{first}|{url}"
    return f"other|{href}"


# ---------------------------------------------------------------- per run

def _read_json_zst(path):
    with open(path, "rb") as handle:
        return json.loads(zstd.decompress(handle.read()))


def load_run(project, config):
    return load_run_dir(paths.RUNS / project.id / config.id, paths.PROJECTS / project.id,
                        project.id)


def load_run_dir(run_dir, project_dir, project_id):
    """Parse and key one extracted run (a consumer configuration or a producer run)."""
    run = json.loads((run_dir / "run.json").read_text())
    base_env = run["rustdoc"]["base_env"]
    pairs = json.loads(base_env.get("ROTE00_NORMALIZE", "[]"))
    norm = keys.normalizer([(a, b) for a, b in pairs])
    checksums = keys.lock_checksums(str(project_dir))
    host = "aarch64-apple-darwin"
    records = []
    for f in sorted(glob.glob(str(run_dir / "invocations" / "*.json"))):
        with open(f) as handle:
            records.append(json.load(handle))
    units = [keys.parse(r, norm, checksums, project_id, host, base_env) for r in records]
    units = [u for u in units if u.crate_name and u.crate_name != "___"]
    env_deps = json.loads((run_dir / "env-deps.json").read_text())
    unmatched = keys.attach_env_deps(units, env_deps, norm)
    producers = keys.compute(units, run["toolchain"]["rustc"])
    return run_dir, run, norm, units, producers, unmatched


def env_dep_audit(unmatched, norm):
    """Env reads recorded in dep-info that no keyed unit accounts for."""
    return [{"dep_info": norm(f), "var": line.partition("=")[0]}
            for f, lines in sorted(unmatched.items()) for line in lines]


def target_cfgs(run, triples):
    """`rustc --print cfg` lines per triple: recorded at extraction, else queried."""
    recorded = run.get("target_cfgs") or {}
    out = {t: recorded[t] for t in triples if t in recorded}
    missing = [t for t in triples if t not in out]
    if missing:
        from . import toolchain
        rustc = toolchain.require().rustc
        for t in missing:
            out[t] = subprocess.run([rustc, "--print", "cfg", "--target", t], capture_output=True,
                                    text=True, check=True).stdout.splitlines()
    return out


def package_dir_of(units):
    """Registry package -> its unpacked source directory, from CARGO_MANIFEST_DIR."""
    dirs = {}
    for u in units:
        if u.package.get("kind") == "registry" and u.record["env"].get("CARGO_MANIFEST_DIR"):
            dirs[(u.package["name"], u.package["version"])] = u.record["env"]["CARGO_MANIFEST_DIR"]
    return lambda package: dirs.get((package.get("name"), package.get("version")))


def release_identity(package, crate):
    """Name of a unit that does not depend on any context: its release identity.

    Registry packages are `name@version` (crates.io versions are immutable and
    the checksum is checked at admission). Everything else is labeled by kind.
    """
    if package.get("kind") == "registry":
        return f"{package['name']}@{package['version']}"
    return f"{package.get('kind')}:{crate}"


def release_parts(data, unit_norm, abs_ident, occ, key_ident):
    """Facts with every exact key replaced by the keyed unit's release identity.

    Declarations and exports are re-derived from the rustdoc JSON (so hashed
    member names hash identity-named types); references are rewritten token by
    token. evaluation-v2's producer-backfill store names units this way.
    """
    idoc = Doc(data, unit_norm, abs_ident)
    names, unresolved = exports(idoc)
    return {"declarations": declarations(idoc), "exports": names,
            "unresolved_exports": unresolved,
            "references": None if occ is None else projection.rewrite(occ, key_ident)}


def extract_run(project, config):
    return extract_run_dir(paths.RUNS / project.id / config.id, paths.PROJECTS / project.id,
                           project.id, config.id, config.target,
                           FACTS / project.id / config.id)


def extract_run_dir(run_dir, project_dir, project_id, config_id, target, out_dir):
    run_dir, run, norm, units, producers, unmatched = load_run_dir(run_dir, project_dir,
                                                                   project_id)
    artifact_keys = {os.path.basename(p): u.key for p, u in producers.items()}
    abs_keys = dict((p, u.key) for p, u in producers.items())
    abs_ident = {p: release_identity(u.package, u.crate_name) for p, u in producers.items()}
    key_ident = {u.key: release_identity(u.package, u.crate_name) for u in units}
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    rustc_by_ident = {}
    for u in units:
        if u.tool == "rustc":
            rustc_by_ident.setdefault(keys.unit_ident(u), []).append(u)
    for u in units:
        rec = u.record
        rows.append({"unit": u.id, "tool": u.tool, "crate": u.crate_name, "package": u.package,
                     "key": u.key, "target": u.material["target"],
                     "crate_types": u.material["crate_types"],
                     "exit": rec["exit"], "wall_s": rec["wall_s"],
                     "cpu_s": rec["user_s"] + rec["sys_s"], "maxrss_bytes": rec["maxrss_bytes"],
                     "externs": [abs_keys.get(p, "builtin" if p is None else "unproduced")
                                 for _, p in u.externs],
                     "extern_names": [name for name, _ in u.externs],
                     "out_dir_bytes": rec.get("out_dir_bytes"),
                     "material": u.material})
    # Interface projection (evaluation-v2): projected keys for every unit.
    projector = projection.Projector(target_cfgs(run, sorted({r["target"] for r in rows})),
                                     package_dir_of(units), run["toolchain"]["rustc"])
    rustc_pk, doc_pk = projector.keys(rows)
    abs_pk = {p: rustc_pk[k] for p, k in abs_keys.items()}
    for u, row in zip(units, rows):
        rec = u.record
        row["projected_key"] = (rustc_pk if u.tool == "rustc" else doc_pk)[u.key]
        if u.tool == "rustdoc" and rec.get("doc_out"):
            refs = rec.get("refs") or {}
            row["refs_exit"] = refs.get("exit")
            row["refs_cpu_s"] = (refs.get("user_s") or 0) + (refs.get("sys_s") or 0)
            row["refs_wall_s"] = refs.get("wall_s")
            row["refs_maxrss_bytes"] = refs.get("maxrss_bytes")
            json_files = glob.glob(os.path.join(run_dir, "rustdoc-json", u.id, "*.json.zst"))
            if rec["exit"] != 0 or len(json_files) != 1:
                row["facts"] = None
                row["facts_error"] = "rustdoc failed or produced no JSON"
                continue
            data = _read_json_zst(json_files[0])
            # The rustc unit for this crate: same identity and the same extern
            # artifacts. Its key names link targets inside this crate, matching
            # how dependents name them through rote-extern:// links.
            ext = {abs_keys.get(p, p) for _, p in u.externs if p}
            matches = [m for m in rustc_by_ident.get(keys.unit_ident(u), [])
                       if {abs_keys.get(p, p) for _, p in m.externs if p} == ext]
            if len(matches) != 1 and u.package.get("kind") == "private":
                matches = [u]  # consumer binaries have no rustc check unit; never looked up
            if not matches:
                # A producer documents its release with --no-deps, so no rustc
                # unit compiles it; its doc key names its local targets. Only
                # release-identity facts of such units are compared.
                matches = [u]
            if len({m.key for m in matches}) != 1:
                raise SystemExit(f"{project_id}/{config_id}: {u.crate_name} matches "
                                 f"{len(matches)} rustc units; cannot name local targets")
            self_key = matches[0].key
            # Generated files live in this unit's OUT_DIR, whose path embeds
            # Cargo's per-build hash; name them relative to it.
            out_dir_env = rec["env"].get("OUT_DIR")
            unit_norm = norm if not out_dir_env else \
                (lambda t, o=out_dir_env: norm(t.replace(o, "$OUT_DIR")))
            doc = Doc(data, unit_norm, abs_keys)
            # rustdoc renders source pages relative to the crate root's directory.
            src_dir = os.path.dirname(u.material["sources"][0])
            decl = declarations(doc)
            names, unresolved = exports(doc)
            occ, ref_stats = ([], {"pages": 0})
            if refs.get("exit") == 0:
                occ, ref_stats = references(refs["out"], u.crate_name, self_key, artifact_keys,
                                            local_targets(doc), unit_norm, src_dir)
            facts = {"declarations": decl, "exports": names, "unresolved_exports": unresolved,
                     "references": occ if refs.get("exit") == 0 else None}
            blob = canonical_bytes(facts)
            name = f"{u.key}.json.zst"
            (out_dir / name).write_bytes(zstd.compress(blob, level=19))
            row["self_key"] = self_key
            row["facts"] = name
            row["facts_digest"] = hashlib.sha256(blob).hexdigest()
            row["facts_part_digests"] = {k: digest(v) for k, v in facts.items()}
            row["facts_bytes"] = len(blob)
            row["facts_zst_bytes"] = (out_dir / name).stat().st_size
            row["counts"] = {"declarations": len(decl), "exports": len(names),
                             "unresolved_exports": len(unresolved),
                             "references": len(occ), "pages": ref_stats["pages"]}
            row["rustdoc_json_bytes"] = len(json.dumps(data))
            # Projected declaration and export parts, derived from the same
            # rustdoc JSON with external crates named by projected key.
            pdoc = Doc(data, unit_norm, abs_pk)
            pnames, _ = exports(pdoc)
            pfacts = {"declarations": declarations(pdoc), "exports": pnames}
            pblob = canonical_bytes(pfacts)
            pname = f"{u.key}.iface.json.zst"
            (out_dir / pname).write_bytes(zstd.compress(pblob, level=19))
            row["projected_scheme"] = projection.SCHEME
            row["projected_self_key"] = rustc_pk.get(self_key) or doc_pk[self_key]
            row["projected_facts"] = pname
            row["projected_part_digests"] = {k: digest(v) for k, v in pfacts.items()}
            row["projected_zst_bytes"] = (out_dir / pname).stat().st_size
            # Release-identity facts (evaluation-v2 producer backfill).
            rfacts = release_parts(data, unit_norm, abs_ident, facts["references"], key_ident)
            rblob = canonical_bytes(rfacts)
            rname = f"{u.key}.release.json.zst"
            (out_dir / rname).write_bytes(zstd.compress(rblob, level=19))
            row["release_scheme"] = RELEASE_SCHEME
            row["release_identity"] = release_identity(u.package, u.crate_name)
            row["release_facts"] = rname
            row["release_digest"] = hashlib.sha256(rblob).hexdigest()
            row["release_part_digests"] = {k: digest(v) for k, v in rfacts.items()}
            row["release_zst_bytes"] = (out_dir / rname).stat().st_size
    audit = env_dep_audit(unmatched, norm)
    summary = {"project": project_id, "config": config_id, "target": target,
               "cargo": {k: run["rustdoc"][k] for k in ("exit", "wall_s", "user_s", "sys_s",
                                                       "maxrss_bytes")},
               "projection_scheme": projection.SCHEME,
               "env_dep_findings": audit, "units": rows}
    (out_dir / "units.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    return summary


def main(only=None):
    corpus = manifest.load_corpus()
    for project, config in corpus.runs():
        key = f"{project.id}/{config.id}"
        if only and project.id not in only and key not in only:
            continue
        if not (paths.RUNS / project.id / config.id / "run.json").is_file():
            print(f"facts {key}: not extracted", file=sys.stderr)
            continue
        summary = extract_run(project, config)
        docs = [u for u in summary["units"] if u["tool"] == "rustdoc"]
        ok = sum(1 for u in docs if u.get("facts"))
        print(f"facts {key}: {ok}/{len(docs)} documented units; "
              f"{len(summary['env_dep_findings'])} env-dep findings", flush=True)
