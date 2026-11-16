"""Rust: the consumer's own crates indexed against producer stub crates only.

build  verify the pinned toolchain; producer side: one stub crate + interface
       table per (release, producer profile) the corpus' closures need, cut
       from 00's producer rustdoc JSON; producer CPU per release recorded
check  fixture: a hand-written rustdoc-JSON crate -> stub -> rust-analyzer
       resolves a path, an inherent method, a trait method and a field to the
       expected rustdoc URLs; plus an audit self-test through rust-analyzer
run    per 00 configuration (offline): client project = the consumer's own
       sources + verified stubs + rust-project.json from Cargo's unit graph;
       `rust-analyzer scip` sandboxed (00's build/ and the producer store
       denied) and audited; compare with 00's link-to-definition ground truth;
       expansion probe (analysis only); rmeta applicability (rust_rmeta)
"""

import hashlib
import re
import json
import os
import shutil
import subprocess
import time
from collections import Counter, defaultdict
from compression import zstd
from pathlib import Path

from . import harness, paths
from . import rust_plan as rp
from . import rust_rmeta, rust_scip, rust_stubs, rust_truth

BUILD = paths.ECO_BUILD["rust"]
STORE = BUILD / "producer"           # producer artifact store (denied to the client)
ARTIFACTS = STORE / "artifacts"
MANIFEST = STORE / "manifest.json"
CLIENT = BUILD / "client"
SYSROOT_CRATES = rust_stubs.SYSROOT_CRATES


# ------------------------------------------------------------------ toolchain

class Toolchain:
    def __init__(self):
        env = os.environ
        self.rustup_home = env.get("RUSTUP_HOME") or os.path.join(os.path.expanduser("~"), ".rustup")
        self.env = harness.tool_env(RUSTUP_HOME=self.rustup_home, RUSTUP_TOOLCHAIN=rp.TOOLCHAIN,
                                    CARGO_NET_OFFLINE="true", CARGO_HOME=BUILD / "cargo-home-empty")
        self.sysroot = Path(self.rustup_home) / "toolchains" / f"{rp.TOOLCHAIN}-aarch64-apple-darwin"
        self.ra = self.sysroot / "bin" / "rust-analyzer"
        self.rustc = self.sysroot / "bin" / "rustc"
        self.src = self.sysroot / "lib" / "rustlib" / "src" / "rust" / "library"
        self.html = self.sysroot / "share" / "doc" / "rust" / "html"

    def verify(self):
        for p, what in ((self.rustc, "rustc"), (self.ra, "rust-analyzer component"),
                        (self.src / "std" / "src" / "lib.rs", "rust-src component"),
                        (self.html / "std" / "index.html", "rust-docs component")):
            if not p.exists():
                raise SystemExit(f"toolchain {rp.TOOLCHAIN}: missing {what}; "
                                 f"rustup toolchain install {rp.TOOLCHAIN} --component rust-analyzer "
                                 "--component rust-src --component rust-docs")
        rv = subprocess.run([str(self.rustc), "-vV"], capture_output=True, text=True, env=self.env,
                            check=True).stdout
        ra = subprocess.run([str(self.ra), "--version"], capture_output=True, text=True, env=self.env,
                            check=True).stdout.strip()
        commit = next(l.split(": ")[1] for l in rv.splitlines() if l.startswith("commit-hash"))
        if not commit.startswith("a30aa9064"):
            raise SystemExit(f"rustc commit {commit} is not 00's pinned nightly-2026-10-09 (a30aa9064)")
        if "a30aa9064" not in ra:
            raise SystemExit(f"rust-analyzer {ra!r} is not the pinned toolchain's")
        (BUILD / "cargo-home-empty").mkdir(parents=True, exist_ok=True)
        return {"rustc": rv.splitlines()[0], "commit": commit, "rust_analyzer": ra}


def _inputs():
    cs = rp.configs()
    if not cs or not (rp.PRODUCER / "plan.json").is_file():
        raise SystemExit("experiment 00's Rust runs and producer backfill are missing; run: "
                         + paths.MAKE_00["rust"])
    return cs


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ producer

def build():
    tc = Toolchain()
    ident = tc.verify()
    cs = _inputs()
    needed = {}
    for project, config in cs:
        pl = rp.plan(project, config)
        for c in pl["graph"].values():
            if c["kind"] != "registry":
                continue
            choice = rp.choose_profile(c["release"], pl["target"], c["features"])
            if choice:
                needed[(c["release"], choice["profile"])] = (choice["path"], c["crate"])
    std = rust_stubs.StdPaths(str(tc.html))
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.is_file() else {}
    if manifest.get("_toolchain") != ident or manifest.get("_generator") != _generator_digest():
        manifest = {"_toolchain": ident, "_generator": _generator_digest()}
    made = 0
    for (release, profile), (path, crate) in sorted(needed.items()):
        k = f"{release}/{profile}"
        if k in manifest and (ARTIFACTS / release / profile / "lib.rs").is_file():
            continue
        t0, w0 = time.process_time(), time.perf_counter()
        with open(path, "rb") as handle:
            doc = json.loads(zstd.decompress(handle.read()))
        crate_name = doc["index"][str(doc["root"])]["name"]
        text, table, stats, pm = rust_stubs.generate(doc, crate_name, std)
        lib = text.encode()
        tab = json.dumps(table, sort_keys=True, separators=(",", ":")).encode()
        packed = zstd.compress(json.dumps({"lib.rs": text, "table": table}, sort_keys=True).encode(), 19)
        cpu = time.process_time() - t0
        out = ARTIFACTS / release / profile
        out.mkdir(parents=True, exist_ok=True)
        (out / "lib.rs").write_bytes(lib)
        (out / "table.json").write_bytes(tab)
        (out / "artifact.json.zst").write_bytes(packed)
        manifest[k] = {"release": release, "profile": profile, "crate": crate_name,
                       "lib_sha256": _sha(lib), "table_sha256": _sha(tab),
                       "artifact_sha256": _sha(packed), "lib_bytes": len(lib), "table_bytes": len(tab),
                       "artifact_zst_bytes": len(packed), "generate_cpu_s": cpu,
                       "generate_wall_s": time.perf_counter() - w0,
                       "rustdoc_cpu_s": rp.producer_rustdoc_cost(release, profile),
                       "stats": stats, "proc_macro": pm}
        made += 1
    harness.write_json(MANIFEST, manifest)
    print(f"rust producer: {len(needed)} stub artifacts needed, {made} generated", flush=True)


def _generator_digest():
    return _sha((Path(rust_stubs.__file__)).read_bytes())[:16]


# ------------------------------------------------------------------ client project

OWN_ENV_DROP = {"CARGO_HOME", "CARGO_MAKEFLAGS", "CARGO_TARGET_DIR", "CARGO_TERM_COLOR", "CARGO_INCREMENTAL",
                "CARGO", "CARGO_MANIFEST_PATH"}
AMBIENT = {"TERM", "SHELL", "TMPDIR", "SDKROOT", "USER", "PATH", "LANG", "HOME", "LOGNAME", "PWD", "SHLVL",
           "__CF_USER_TEXT_ENCODING", "RUSTUP_TOOLCHAIN", "RUSTUP_HOME", "RUSTC_WRAPPER", "RUSTC",
           "RUSTDOC", "OLDPWD", "_", "TERM_PROGRAM", "COLORTERM"}


def _own_env(env, own_dir, out_dir):
    out = {}
    for k, v in env.items():
        if k in AMBIENT or k.startswith(("ROTE00_", "RUSTC_", "LC_", "DYLD_")) or k in OWN_ENV_DROP:
            continue
        if k == "OUT_DIR":
            v = str(out_dir)
        elif k == "CARGO_MANIFEST_DIR":
            v = str(own_dir)
        out[k] = v
    return out


def client_project(pl, tc, cdir, manifest, with_own=True, dylibs=None):
    """Write the client project; return (crate index info, fetched bytes, missing releases)."""
    if cdir.exists():
        shutil.rmtree(cdir)
    cdir.mkdir(parents=True)
    own_dir = cdir / "own"
    fetch_t0 = time.process_time()
    if with_own:
        shutil.copytree(pl["project_dir"], own_dir, symlinks=False,
                        ignore=shutil.ignore_patterns("target", "target-*", ".git"))
    else:
        own_dir.mkdir()
    graph = pl["graph"]
    keys = sorted(graph)
    index = {k: i for i, k in enumerate(keys)}
    crates = []
    fetched = 0
    missing = []
    selection = {}
    tables = {}
    own_by_crate = {o["crate"]: o for o in pl["own"]}
    dep_release = {}
    for k in keys:
        c = graph[k]
        deps = []
        for ext, dk in sorted(c["deps"].items()):
            if dk not in index:
                continue
            name = ext if c["kind"] == "private" else graph[dk]["crate"]
            deps.append({"crate": index[dk], "name": name})
        dep_release[c["release"]] = {graph[dk]["crate"]: graph[dk]["release"] for dk in c["deps"].values()
                                     if dk in graph}
        if c["kind"] == "private":
            o = own_by_crate.get(c["crate"])
            if not with_own:
                root = own_dir / f"{c['crate']}_{index[k]}.rs"
                # Stand-in that makes rust-analyzer collect every direct dependency's
                # name tree (glob imports), with no own code to index.
                body = "".join(f"#[allow(unused_imports)] pub use ::{d['name']}::*;\n" for d in deps)
                root.write_text(body + ("fn main() {}\n" if "bin" in c["kinds"] else ""))
                crates.append({"display_name": c["crate"], "root_module": str(root), "edition": c["edition"],
                               "deps": deps, "cfg": [], "is_workspace_member": True})
                continue
            src_rel = os.path.relpath(c["src_path"], pl["project_dir"])
            out_dir = cdir / "own-out" / f"{c['crate']}_{index[k]}"
            out_dir.mkdir(parents=True, exist_ok=True)
            env = {}
            cfgs = []
            if o is not None:
                src_out = o["env"].get("OUT_DIR")
                if src_out and os.path.isdir(src_out):
                    shutil.copytree(src_out, out_dir, dirs_exist_ok=True)
                env = _own_env(o["env"], own_dir, out_dir)
                cfgs = o["cfgs"]
            else:
                cfgs = [f'feature="{f}"' for f in c["features"]]
            crates.append({"display_name": c["crate"], "root_module": str(own_dir / src_rel),
                           "edition": c["edition"], "deps": deps, "is_workspace_member": True,
                           "cfg": sorted(set(cfgs) | set(pl["target_cfgs"])), "env": env,
                           "version": c["version"],
                           "source": {"include_dirs": [str(own_dir), str(out_dir)], "exclude_dirs": []}})
            continue
        choice = rp.choose_profile(c["release"], pl["target"], c["features"])
        sdir = cdir / "stubs" / c["release"] / "src"
        sdir.mkdir(parents=True)
        entry = manifest.get(f"{c['release']}/{choice['profile']}") if choice else None
        if entry is None:
            (sdir / "lib.rs").write_text("// no producer interface artifact for this release\n")
            missing.append(c["release"])
            selection[c["release"]] = None
        else:
            art = ARTIFACTS / c["release"] / choice["profile"] / "artifact.json.zst"
            data = art.read_bytes()
            if _sha(data) != entry["artifact_sha256"]:
                raise RuntimeError(f"artifact digest mismatch for {c['release']}")
            fetched += len(data)
            obj = json.loads(zstd.decompress(data))
            (sdir / "lib.rs").write_text(obj["lib.rs"])
            tables[c["release"]] = obj["table"]
            selection[c["release"]] = {"profile": choice["profile"], "target_match": choice["target_match"],
                                       "missing_features": choice["missing"]}
        ed = c["edition"] if c["edition"] in ("2018", "2021", "2024") else "2018"
        cr = {"display_name": c["crate"], "root_module": str(sdir / "lib.rs"), "edition": ed,
              "deps": deps, "cfg": [], "is_workspace_member": False, "version": c["version"],
              "is_proc_macro": c["proc_macro"],
              "source": {"include_dirs": [str(sdir)], "exclude_dirs": []}}
        if c["proc_macro"] and dylibs and dylibs.get(c["release"]):
            cr["proc_macro_dylib_path"] = dylibs[c["release"]]
        crates.append(cr)
    project = {"sysroot": str(tc.sysroot), "sysroot_src": str(tc.src), "crates": crates}
    (cdir / "rust-project.json").write_text(json.dumps(project, indent=1))
    fetch_cpu = time.process_time() - fetch_t0
    names = {(c["crate"], c["version"]): c["release"] for c in graph.values() if c["kind"] == "registry"}
    own_names = {(c["crate"], c["version"]) for c in graph.values() if c["kind"] == "private"}
    return {"index": index, "fetched_bytes": fetched, "missing": missing, "selection": selection,
            "tables": tables, "names": names, "own_names": own_names, "dep_release": dep_release,
            "fetch_cpu_s": fetch_cpu}


def deny_roots():
    return [paths.EXP00 / "build", STORE]


def run_ra(tc, cdir, log, deny=True, audit=True):
    out = cdir / "index.scip"
    # Index the client's own crates only (stub and sysroot crates are libraries).
    r = harness.measured([tc.ra, "scip", ".", "--output", out, "--exclude-vendored-libraries"],
                         cwd=cdir, env=tc.env, deny=deny_roots() if deny else (), audit=audit, log=log,
                         timeout=1800)
    if r["exit"] != 0 or not out.is_file():
        raise RuntimeError(f"rust-analyzer scip failed in {cdir}: {r['stderr'][-2000:]}")
    r["scip_bytes"] = out.stat().st_size
    return r


# ------------------------------------------------------------------ symbol -> (release, url)

def client_target(sym, info):
    p = rust_scip.parse_symbol(sym)
    if p is None:
        return ("local", None, None)
    package, version, descs = p
    if package in SYSROOT_CRATES and "rust-lang" in version:
        return ("toolchain", package, None)
    if (package, version) in info["own_names"]:
        return ("own", None, None)
    release = info["names"].get((package, version))
    if release is None:
        return ("unknown", package, sym)
    table = info["tables"].get(release)
    if table is None:
        return ("dependency-unmapped", release, sym)
    url = map_symbol(descs, table, release, info)
    if url is None:
        return ("dependency-unmapped", release, sym)
    if url[0] == "toolchain":
        # A dependency's impl of a std trait: the call names the std trait method.
        return ("toolchain", None, url[1])
    return ("dependency",) + url


def _strip_generics(name):
    """`std::path::Path`, `Options<'a>`, `&mut T` -> the bare type name."""
    base = name.split("<", 1)[0].strip().lstrip("&").strip()
    if base.startswith("mut "):
        base = base[4:]
    return base.rsplit("::", 1)[-1]


def map_symbol(descs, table, release, info):
    """(release, url) for SCIP descriptors, through the producer interface table."""
    crate = table["crate"]
    items = table["items"]
    mods, owner, impl, last = [], None, None, None
    for i, (name, suffix) in enumerate(descs):
        if suffix == "/":
            if i == 0 and name == "crate":
                continue
            mods.append(name)
        elif suffix == "impl":
            impl = name
        elif suffix == "#" and i < len(descs) - 1 and impl is None:
            owner = name
        else:
            last = (name, suffix)
    if last is None and owner is None and impl is None:
        if not mods:
            return (release, f"{crate}/index.html")
        e = items.get("::".join([crate, *mods]))
        return (release, e["url"]) if e else None
    if impl is not None and last is not None:
        self_name = _strip_generics(impl[0])
        member = last[0]
        if len(impl) > 1:
            trait = _strip_generics(impl[1])
            mod = "::".join([crate, *mods])
            for rec in table["impls"]:
                if rec.get("trait") == trait and rec["module"] == mod and _strip_generics(rec["self"]) == self_name:
                    tcrate, tpath = rec["trait_crate"], rec["trait_path"]
                    frag = {"().": "method", "#": "associatedtype", ".": "associatedconstant"}.get(last[1], "method")
                    url = rust_stubs.url_of(tpath, "trait") + f"#{frag}.{member}"
                    if tcrate in SYSROOT_CRATES:
                        return ("toolchain", url)
                    if tcrate == crate:
                        return (release, url)
                    rel = info["dep_release"].get(release, {}).get(tcrate)
                    return (rel, url) if rel else None
            return None
        fn = "()" if last[1] == "()." else ""
        e = items.get("::".join([crate, *mods, self_name, member]) + fn)
        return (release, e["url"]) if e else None
    if owner is not None and last is not None:
        fn = "()" if last[1] == "()." else ""
        e = items.get("::".join([crate, *mods, owner, last[0]]) + fn)
        return (release, e["url"]) if e else None
    name = last[0] if last else owner
    fn = "()" if last and last[1] == "()." else ""
    e = items.get("::".join([crate, *mods, name]) + fn)
    if e is None and last and last[1] in ("!", ":"):
        e = items.get("::".join([crate, name]))
    return (release, e["url"]) if e else None


# ------------------------------------------------------------------ comparison

def _byte_col(line_text, char_col):
    return len(line_text[:char_col].encode("utf-8"))


def _own_trait_impls(docs, info):
    """Own `impl Trait for T` blocks -> the trait's SCIP symbol.

    rust-analyzer names a method call that it resolves into the consumer's own
    trait impl by that impl (`impl#[T][Trait]m().`); rustc/rustdoc name it by
    the trait method. The impl's trait is the closest preceding occurrence of a
    type symbol named `Trait` before the impl member's definition (the impl
    header). Client-side information only.
    """
    out = {}
    for d in docs:
        occs = sorted(d["occurrences"], key=lambda o: (o["range"][0], o["range"][1]))
        for i, o in enumerate(occs):
            if not o["roles"] & rust_scip.DEFINITION_ROLE or not o["symbol"].endswith(")."):
                continue
            head = o["symbol"].rpartition("]")[0] + "]"
            if head in out:
                continue
            p = rust_scip.parse_symbol(o["symbol"])
            if not p or (p[0], p[1]) not in info["own_names"]:
                continue
            impl = next((x for x in p[2] if x[1] == "impl"), None)
            if impl is None or len(impl[0]) < 2:
                continue
            trait = _strip_generics(impl[0][1])
            for other in reversed(occs[max(0, i - 400):i]):
                if other["range"][0] < o["range"][0] - 40:
                    break
                q = rust_scip.parse_symbol(other["symbol"])
                if q and q[2] and q[2][-1] == (trait, "#"):
                    out[head] = other["symbol"]
                    break
    return out


def _namespace(page):
    if page.startswith(("derive.", "macro.", "attr.")):
        return "macro"
    if page.startswith(("fn.", "constant.", "static.")):
        return "value"
    return "type"


def _import_candidates(tgt, text, info):
    """Every (release, url) a `use` of the client's target binds, from re-export tables."""
    name = text.rstrip("!").rsplit("::", 1)[-1]
    out = {(tgt[1], tgt[2])}
    # Same-named items of the target's own module in other namespaces
    # (nu_ansi_term::display: `type AnsiStrings` and `fn AnsiStrings`).
    own = info["tables"].get(tgt[1])
    if own:
        for key, e in own["items"].items():
            if e["url"] == tgt[2]:
                base = key[:-2] if key.endswith("()") else key
                for k in (base, base + "()"):
                    if k in own["items"]:
                        out.add((tgt[1], own["items"][k]["url"]))
    for rel, table in info["tables"].items():
        deps = info["dep_release"].get(rel, {})
        for key, targets in table.get("reexports", {}).items():
            if key.rsplit("::", 1)[-1] != name:
                continue
            named = set()
            for crate, url in targets:
                r = rel if crate == table["crate"] else deps.get(crate)
                if r:
                    named.add((r, url))
            if (tgt[1], tgt[2]) in named:
                out |= named
    return out


def _multi_namespace(a, b):
    """Two item URLs naming the same name in different namespaces (`use` imports all of them)."""
    if "#" in a or "#" in b:
        return False
    pa, pb = a.rsplit("/", 1)[-1], b.rsplit("/", 1)[-1]
    na, nb = pa.split(".", 1)[-1], pb.split(".", 1)[-1]
    return na == nb and _namespace(pa) != _namespace(pb)


def _in_use(lines, line):
    """Is 1-based `line` inside a `use` item (scanning back to its start)?"""
    for i in range(line - 1, max(-1, line - 400), -1):
        t = lines[i].strip()
        if re.match(r"^(pub(\([a-z ]+\))? )?use[ {]", t):
            return True
        if (t.endswith(";") and i != line - 1) or t.startswith(("fn ", "impl", "struct ", "enum ", "#[", "mod ")):
            return False
    return False


def _in_derive(ltext, col):
    """Is column `col` inside a `#[derive(...)]` attribute on this line?"""
    head = ltext[:col]
    i = head.rfind("derive(")
    return i >= 0 and "#[" in head[:i] and ")]" not in head[i:]


def compare(pl, info, cdir, docs):
    occ = {}
    occ_cols = defaultdict(set)
    occ_end = {}
    defs = defaultdict(list)
    # A method call that rust-analyzer resolves to a trait impl's method in the
    # consumer's own code is named, like rustc does, by the trait method it
    # implements (SCIP implementation relationship).
    implements = _own_trait_impls(docs, info)
    for d in docs:
        for o in d["occurrences"]:
            r = o["range"]
            if o["roles"] & rust_scip.DEFINITION_ROLE:
                p = rust_scip.parse_symbol(o["symbol"])
                if p and p[2]:
                    nm = p[2][-1][0]
                    defs[(d["path"], nm if isinstance(nm, str) else "")].append(r[0] + 1)
                continue
            sym = o["symbol"]
            p = rust_scip.parse_symbol(sym)
            if p and (p[0], p[1]) in info["own_names"] and sym.endswith(")."):
                head, _, member = sym.rpartition("]")
                trait = implements.get(head + "]")
                if trait:
                    sym = trait + member
            occ.setdefault((d["path"], r[0], r[1]), []).append(sym)
            occ_cols[(d["path"], r[0])].add(r[1])
            occ_end[(d["path"], r[0], r[1])] = (r[2], r[3])
    res = Counter()
    kinds = defaultdict(Counter)
    wrong_examples, unbound_examples, nondep_examples = [], [], []
    nondep_kinds = Counter()
    other = Counter()
    decl = Counter()
    lines_cache = {}
    crate_releases = defaultdict(set)
    for c in pl["graph"].values():
        if c["kind"] == "registry":
            crate_releases[c["crate"]].add(c["release"])
    for o in pl["own"]:
        src_dir = os.path.dirname(o["src_rel"])
        reexp = rust_truth.own_reexports(o["json"])
        refs, pages = rust_truth.references(o["html"])
        res["pages"] += pages
        for rel, line, col, ln, href in refs:
            cls, release, url = rust_truth.classify_target(href, pl["artifacts"], crate_releases)
            if cls == "own" and ".rs.html" not in href and not href.startswith("#"):
                # A link to the own crate's inlined page of a re-exported dependency item.
                page = os.path.normpath(os.path.join("src", o["crate"], os.path.dirname(rel), href.split("#")[0]))
                page = page.split("/", 1)[1] if page.startswith("src/") else page
                hit = reexp.get(page) or reexp.get(page.split("/", 1)[-1])
                if hit and len(crate_releases.get(hit[0], ())) == 1:
                    cls, release, url = "dependency", next(iter(crate_releases[hit[0]])), hit[1]
                    res["truth_via_own_reexport"] += 1
            file_rel = os.path.normpath(os.path.join(src_dir, rel))
            spath = cdir / "own" / file_rel
            if file_rel.startswith("..") or not spath.is_file():
                # Pages rendered from the own build script's OUT_DIR (generated own
                # code; 00 deleted its target dirs, so the client has no copy).
                other["generated own code (OUT_DIR), not compared"] += 1
                if cls == "dependency":
                    res["excluded_generated_dep_refs"] += 1
                continue
            if spath not in lines_cache:
                lines_cache[spath] = spath.read_text(encoding="utf-8", errors="replace").split("\n")
            ltext = lines_cache[spath][line - 1] if line - 1 < len(lines_cache[spath]) else ""
            bcol = _byte_col(ltext, col)
            # A link may span a whole path (`ignore::WalkState`); the client names each
            # segment, and the link's target is the last one.
            ecol = _byte_col(ltext, col + ln)
            starts = [b for b in occ_cols.get((f"own/{file_rel}", line - 1), ()) if bcol <= b < ecol]
            last = (f"own/{file_rel}", line - 1, max(starts)) if starts else None
            # Only an occurrence ending where the link ends names the link's target.
            ends = {(line - 1, ecol)}
            if ltext[col:col + ln].endswith("!"):
                ends.add((line - 1, ecol - 1))  # macro calls: the link includes the `!`
            syms = occ.get(last, []) if last and occ_end.get(last) in ends else []
            tgt = None
            for s in syms:
                t = client_target(s, info)
                if t[0] != "local" or tgt is None:
                    tgt = t
                if t[0] not in ("local",):
                    break
            if cls != "dependency":
                if tgt is not None and tgt[0] == "dependency" and \
                        any(client_target(x, info)[0] == "local" for x in syms):
                    # Field shorthand (`Style { foreground, .. }`): the token is both the
                    # local binding and the dependency field; the client answers both.
                    tgt = ("local+field", None, None)
                key = f"{cls}: " + ("no client target" if tgt is None else f"client {tgt[0]}")
                other[key] += 1
                if tgt is not None and tgt[0] in ("dependency", "dependency-unmapped"):
                    res["wrong_nondep"] += 1
                    nondep_kinds[f"{cls} truth, client dependency"] += 1
                if tgt is not None and tgt[0] in ("dependency", "dependency-unmapped") \
                        and len(nondep_examples) < 2000:
                    nondep_examples.append({"file": file_rel, "line": line, "col": col,
                                            "text": ltext[col:col + ln], "truth": [cls, url],
                                            "client": list(tgt)})
                continue
            prev = ltext[:col].rstrip()[-1:] if ltext[:col].rstrip() else ""
            kind = rust_truth.ref_kind(url, prev)
            res["truth_dep"] += 1
            if release.startswith("unknown:"):
                res["truth_unknown_release"] += 1
            if tgt is not None and _in_derive(ltext, col) and not (
                    tgt[0] == "dependency" and tgt[2].rsplit("/", 1)[-1].startswith(("derive.", "macro.", "attr."))):
                # Client policy: dependency proc macros are not expanded, so a derive
                # path whose macro rust-analyzer could not load is left unbound
                # instead of falling back to a same-named type or trait.
                res["derive_refused"] += 1
                tgt = None
            if tgt is None or tgt[0] in ("local",):
                verdict = "unbound"
            elif tgt[0] == "dependency-unmapped":
                verdict = "unbound"
                res["unbound_unnamed"] += 1
            elif tgt[0] == "dependency" and tgt[1] == release and tgt[2] == url:
                verdict = "bound"
            elif tgt[0] == "dependency" and _in_use(lines_cache[spath], line) and \
                    (release, url) in _import_candidates(tgt, ltext[col:col + ln], info):
                # Client rule: a `use` binds every namespace of the imported name, so
                # the client's answer for an import token is the set of items the
                # producer's re-export table lists under that name next to the
                # client's target (e.g. serde::Serialize = trait + derive).
                verdict = "bound"
                res["bound_import_all_namespaces"] += 1
            else:
                verdict = "wrong"
                if len(wrong_examples) < 40:
                    wrong_examples.append({"file": file_rel, "line": line, "col": col,
                                           "text": ltext[col:col + ln], "truth": [release, url],
                                           "client": list(tgt)})
            if verdict == "unbound" and len(unbound_examples) < 4000:
                unbound_examples.append({"file": file_rel, "line": line, "col": col,
                                         "text": ltext[col:col + ln], "truth": [release, url], "kind": kind,
                                         "client": list(tgt) if tgt else None})
            res[verdict] += 1
            kinds[kind][verdict] += 1
            kinds[kind]["truth"] += 1
        # Declarations
        src_root = Path(o["cwd"]) / src_dir
        for f, name, k, b, e in rust_truth.declarations(o["json"], src_root, o["cwd"]):
            decl["truth"] += 1
            rel = os.path.normpath(os.path.join(src_dir, f))
            lines = defs.get((f"own/{rel}", name), [])
            if any(b <= ln_ <= e for ln_ in lines):
                decl["equal"] += 1
            else:
                decl["missing"] += 1
    decl["client_definitions"] = sum(len(v) for k, v in defs.items() if k[0].startswith("own/"))
    return {"references": dict(res), "by_kind": {k: dict(v) for k, v in kinds.items()},
            "other_targets": dict(other), "declarations": dict(decl),
            "wrong_examples": wrong_examples, "unbound_examples": unbound_examples,
            "nondep_examples": nondep_examples, "nondep_kinds": dict(nondep_kinds)}


# ------------------------------------------------------------------ baseline

def baseline(pl):
    dep_cpu = own_cpu = 0.0
    for u in pl["units"]:
        kind = u["package"].get("kind")
        c = (u.get("cpu_s") or 0) + (u.get("refs_cpu_s") or 0)
        if kind == "private":
            own_cpu += c
        elif u["tool"] == "rustc" or kind in ("registry", "refused"):
            # dependency rmeta builds, proc-macro/build-script compiles (rustc units)
            if u["tool"] == "rustc":
                dep_cpu += u.get("cpu_s") or 0
    bs = rp.build_script_wall(pl["run_dir"]) or 0.0
    plan_cpu = 0.0
    ugr = pl["run"].get("unit_graph") or {}
    plan_cpu = (ugr.get("user_s") or 0) + (ugr.get("sys_s") or 0)
    return {"dependency_cpu_s": dep_cpu + bs, "dependency_rustc_cpu_s": dep_cpu,
            "build_script_run_wall_s": bs, "own_cpu_s": own_cpu, "planning_cpu_s": plan_cpu,
            "cpu_s": dep_cpu + bs + own_cpu, "wall_s": pl["run"]["rustdoc"].get("wall_s")}


def proc_macro_dylibs(pl):
    """Built proc-macro dylibs from 00's run (expansion probe only; runs dependency code)."""
    out = {}
    for d in pl["invocations"].values():
        args = d.get("args", [])
        if d.get("tool") != "rustc" or "proc-macro" not in rp._arg(args, "--crate-type"):
            continue
        env = d.get("env", {})
        crate = rp._arg(args, "--crate-name")[0]
        extra = next((c.split("=", 1)[1] for c in rp._arg(args, "-C") if c.startswith("extra-filename=")), "")
        outdir = (rp._arg(args, "--out-dir") or [None])[0]
        if outdir:
            p = Path(outdir) / f"lib{crate}{extra}.dylib"
            if p.is_file():
                out[f"{env.get('CARGO_PKG_NAME')}@{env.get('CARGO_PKG_VERSION')}"] = str(p)
    return out


# ------------------------------------------------------------------ run

def run_config(tc, manifest, project, config, sysroot_cost):
    pl = rp.plan(project, config)
    cdir = CLIENT / project / config
    info = client_project(pl, tc, cdir, manifest)
    log = cdir.parent / f"{config}.openlog"
    ra = run_ra(tc, cdir, log)
    audit = harness.classify_openlog(log, deny_roots(), {
        "own": cdir / "own", "own-out": cdir / "own-out", "stubs": cdir / "stubs",
        "client": cdir, "toolchain": tc.sysroot})
    docs = rust_scip.read_index((cdir / "index.scip").read_bytes())
    cmp_ = compare(pl, info, cdir, docs)
    # Interface load cost: same graph, own crates empty (stubs + sysroot only).
    edir = CLIENT / project / f"{config}.iface-only"
    client_project(pl, tc, edir, manifest, with_own=False)
    ra_iface = run_ra(tc, edir, edir.parent / f"{config}.iface-only.openlog")
    shutil.rmtree(edir, ignore_errors=True)
    # Expansion probe (analysis only): the same project with 00's built proc-macro dylibs.
    probe = None
    dylibs = proc_macro_dylibs(pl)
    if dylibs:
        pdir = CLIENT / project / f"{config}.probe"
        pinfo = client_project(pl, tc, pdir, manifest, dylibs=dylibs)
        run_ra(tc, pdir, None, deny=False, audit=False)
        pdocs = rust_scip.read_index((pdir / "index.scip").read_bytes())
        probe = compare(pl, pinfo, pdir, pdocs)
        shutil.rmtree(pdir, ignore_errors=True)
    base = baseline(pl)
    for p in (cdir / "own", cdir / "own-out"):
        shutil.rmtree(p, ignore_errors=True)
    refs = cmp_["references"]
    needs_expansion = None
    if probe is not None:
        cl = {(e["file"], e["line"], e["col"]) for e in cmp_["unbound_examples"]}
        pl_unb = {(e["file"], e["line"], e["col"]) for e in probe["unbound_examples"]}
        needs_expansion = len(cl - pl_unb)
    pm_releases = sorted(c["release"] for c in pl["graph"].values() if c["proc_macro"])
    return {"project": project, "config": config, "target": pl["target"],
            "crates": len(pl["graph"]), "own_crates": [o["crate"] for o in pl["own"]],
            "missing_artifacts": info["missing"], "selection": info["selection"],
            "fetched_bytes": info["fetched_bytes"],
            "client": {"cpu_s": ra["cpu_s"] + info["fetch_cpu_s"], "wall_s": ra["wall_s"],
                       "ra_cpu_s": ra["cpu_s"], "fetch_verify_cpu_s": info["fetch_cpu_s"],
                       "iface_only_cpu_s": ra_iface["cpu_s"], "iface_only_wall_s": ra_iface["wall_s"],
                       "sysroot_only_cpu_s": sysroot_cost.get(pl["target"]),
                       "scip_bytes": ra["scip_bytes"]},
            "audit": audit, "baseline": base, "comparison": cmp_,
            "probe": None if probe is None else {"references": probe["references"],
                                                 "by_kind": probe["by_kind"],
                                                 "wrong_examples": probe["wrong_examples"][:10]},
            "needs_expansion": needs_expansion, "proc_macro_crates": pm_releases}


def sysroot_only(tc, target):
    """rust-analyzer cost for an empty crate with only the toolchain sysroot."""
    d = CLIENT / f"_sysroot-{target}"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    (d / "main.rs").write_text("fn main() { let v: Vec<u8> = Vec::new(); let _ = v.len(); }\n")
    (d / "rust-project.json").write_text(json.dumps({
        "sysroot": str(tc.sysroot), "sysroot_src": str(tc.src),
        "crates": [{"display_name": "empty", "root_module": str(d / "main.rs"), "edition": "2021",
                    "deps": [], "cfg": [], "is_workspace_member": True}]}))
    r = run_ra(tc, d, d / "openlog")
    docs = rust_scip.read_index((d / "index.scip").read_bytes())
    std_ok = any("library/alloc" in o["symbol"] for doc in docs for o in doc["occurrences"])
    shutil.rmtree(d, ignore_errors=True)
    return r["cpu_s"], std_ok


def run(out_dir):
    tc = Toolchain()
    ident = tc.verify()
    cs = _inputs()
    if not MANIFEST.is_file():
        raise SystemExit("producer stubs missing: run `make build`")
    manifest = json.loads(MANIFEST.read_text())
    only = os.environ.get("ROTE11_RUST_ONLY")
    if only:
        cs = [c for c in cs if f"{c[0]}/{c[1]}" in only.split(",")]
    sysroot_cost = {}
    std_loaded = True
    for target in sorted({json.loads((rp.RUNS / p / c / "run.json").read_text())["target"] for p, c in cs}):
        cost, ok = sysroot_only(tc, target)
        sysroot_cost[target] = cost
        std_loaded &= ok
    if not std_loaded:
        raise RuntimeError("rust-analyzer did not load the toolchain sysroot (no alloc symbols)")
    rows = []
    for project, config in cs:
        print(f"  rust {project}/{config}", flush=True)
        rows.append(run_config(tc, manifest, project, config, sysroot_cost))
        harness.write_json(out_dir / "rust-configs.partial.json", rows)
    rmeta = rust_rmeta.analyze(cs)
    producer = _producer_summary(manifest, rows)
    summary = _summary(rows, producer)
    res = {"summary": summary, "toolchain": ident, "configs": rows, "rmeta": rmeta,
           "producer": producer, "sysroot_only_cpu_s": sysroot_cost}
    (out_dir / "rust-configs.partial.json").unlink(missing_ok=True)
    res["markdown"] = _markdown(res)
    return res


def _producer_summary(manifest, rows):
    used = set()
    for r in rows:
        for rel, sel in r["selection"].items():
            if sel:
                used.add(f"{rel}/{sel['profile']}")
    entries = [v for k, v in manifest.items() if not k.startswith("_") and k in used]
    per_release = defaultdict(float)
    per_release_rd = defaultdict(float)
    for e in entries:
        per_release[e["release"]] += e["generate_cpu_s"]
        per_release_rd[e["release"]] += e["rustdoc_cpu_s"] or 0
    return {"artifacts": len(entries), "releases": len(per_release),
            "generate_cpu_s_total": sum(per_release.values()),
            "generate_cpu_s_median": harness.median(list(per_release.values())),
            "rustdoc_json_cpu_s_median": harness.median(list(per_release_rd.values())),
            "rustdoc_json_cpu_s_total": sum(per_release_rd.values()),
            "lib_bytes_total": sum(e["lib_bytes"] for e in entries),
            "artifact_zst_bytes_total": sum(e["artifact_zst_bytes"] for e in entries),
            "artifact_zst_bytes_median": harness.median([e["artifact_zst_bytes"] for e in entries]),
            "unrenderable_types": sum(e["stats"]["unrenderable"] for e in entries)}


def _summary(rows, producer):
    tot = Counter()
    decl = Counter()
    opened = probed = 0
    for r in rows:
        tot.update(r["comparison"]["references"])
        decl.update(r["comparison"]["declarations"])
        opened += r["audit"]["dependency_opened"]
        probed += r["audit"]["dependency_probed"]
    truth = tot.get("truth_dep", 0)
    return {
        "route": "producer stub crates (from rustdoc JSON) + rust-analyzer SCIP; rmeta reuse analysed",
        "configs": len(rows),
        "declarations": {"truth": decl.get("truth", 0), "equal": decl.get("equal", 0),
                         "missing": decl.get("missing", 0), "extra": None},
        "references": {"truth_dep": truth, "bound": tot.get("bound", 0), "bound_no_item": 0,
                       "unbound": tot.get("unbound", 0), "wrong": tot.get("wrong", 0),
                       "wrong_nondep": tot.get("wrong_nondep", 0),
                       "bound_import_all_namespaces": tot.get("bound_import_all_namespaces", 0),
                       "bound_fraction": (tot.get("bound", 0) / truth) if truth else None},
        "client": {"cpu_s_median": harness.median([r["client"]["cpu_s"] for r in rows]),
                   "wall_s_median": harness.median([r["client"]["wall_s"] for r in rows]),
                   "artifact_bytes_median": harness.median([r["fetched_bytes"] for r in rows]),
                   "parse_cpu_s_median": harness.median([r["client"]["iface_only_cpu_s"] for r in rows])},
        "baseline": {"cpu_s_median": harness.median([r["baseline"]["cpu_s"] for r in rows]),
                     "wall_s_median": harness.median([r["baseline"]["wall_s"] for r in rows]),
                     "dependency_cpu_s_median": harness.median([r["baseline"]["dependency_cpu_s"] for r in rows])},
        "producer": {"releases": producer["releases"], "cpu_s_total": producer["generate_cpu_s_total"],
                     "per_release_cpu_s_median": producer["generate_cpu_s_median"],
                     "artifact_bytes_total": producer["artifact_zst_bytes_total"]},
        "dependency_files_opened": opened,
        "dependency_files_probed": probed,
    }


def _f(x, d=2):
    return "–" if x is None else (f"{x:.{d}f}" if isinstance(x, float) else str(x))


def _markdown(res):
    s = res["summary"]
    rows = res["configs"]
    L = ["## Rust", "",
         "**Route (b), prototyped:** the producer cuts a *stub crate* per release and profile from "
         "its own rustdoc JSON (module tree at definition paths, public items with signatures, the "
         "crate's impls, `macro_rules!` text, proc-macro declarations; `loop {}` bodies) plus an "
         "interface table (stub item → rustdoc URL). The client builds `rust-project.json` from "
         "Cargo's unit graph (lockfile + manifests), fetches and verifies the stubs, and runs "
         "`rust-analyzer scip` over its own crates with 00's whole `build/` (registry sources, "
         "target dirs, producer runs) and the producer store denied by `sandbox-exec` and every "
         "open audited. The stubs are producer-generated Rust text that rust-analyzer parses: "
         "interface text, not dependency source, but still parsing (cost below). The toolchain "
         "sysroot (rust-src) is loaded as allowed toolchain input.", ""]
    L += ["| configuration | dep refs (truth) | bound | unbound | wrong | bound % | own decls equal | "
          "client CPU s | iface-only CPU s | baseline CPU s (deps) | fetched KiB | deps opened |",
          "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in rows:
        c = r["comparison"]["references"]
        d = r["comparison"]["declarations"]
        t = c.get("truth_dep", 0)
        L.append(f"| {r['project']}/{r['config']} | {t} | {c.get('bound', 0)} | {c.get('unbound', 0)} | "
                 f"{c.get('wrong', 0)} | {_f(100 * c.get('bound', 0) / t if t else None, 1)} | "
                 f"{d.get('equal', 0)}/{d.get('truth', 0)} | {_f(r['client']['cpu_s'])} | "
                 f"{_f(r['client']['iface_only_cpu_s'])} | {_f(r['baseline']['cpu_s'])} "
                 f"({_f(r['baseline']['dependency_cpu_s'])}) | {r['fetched_bytes'] // 1024} | "
                 f"{r['audit']['dependency_opened'] + r['audit']['dependency_probed']} |")
    kinds = defaultdict(Counter)
    pkinds = defaultdict(Counter)
    for r in rows:
        for k, v in r["comparison"]["by_kind"].items():
            kinds[k].update(v)
        if r["probe"]:
            for k, v in r["probe"]["by_kind"].items():
                pkinds[k].update(v)
    L += ["", "**By reference kind** (all configurations; *type-dependent* = the token follows `.`):", "",
          "| kind | truth | bound | unbound | wrong |",
          "| --- | ---: | ---: | ---: | ---: |"]
    for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]["truth"]):
        L.append(f"| {k} | {v['truth']} | {v['bound']} | {v['unbound']} | {v['wrong']} |")
    ne = [r["needs_expansion"] for r in rows if r["needs_expansion"] is not None]
    tot = Counter()
    for r in rows:
        tot.update(r["comparison"]["references"])
    pm_uses = kinds["proc macro (derive/attribute)"]["truth"]
    L += ["", f"- **Proc macros.** Configurations with a dependency proc-macro crate in the closure: "
          f"{sum(1 for r in rows if r['proc_macro_crates'])}/{len(rows)}; own-code uses of dependency "
          f"derive/attribute macros (truth links): {pm_uses}. The client never expands them (unsupported); "
          f"derive names resolve to the stub's macro declaration. Derive paths the client refused to bind "
          f"to a non-macro: {tot.get('derive_refused', 0)}. "
          f"**Imports of multi-namespace names** (`use serde::Serialize` = trait + derive; nu_ansi_term "
          f"`AnsiStrings` = type alias + fn): rustdoc links one namespace, rust-analyzer another. Client "
          f"rule (no ground truth): an import token's answer is every item the producer's re-export table "
          f"lists under that name next to the client's target. {tot.get('bound_import_all_namespaces', 0)} "
          f"dependency references are bound only through this rule; with a single-target rule they would "
          f"all count as **wrong** ({tot.get('bound_import_all_namespaces', 0)}). "
          + (f"References bound only with expansion (probe): {sum(ne)} over {len(ne)} configurations."
             if ne else "References that bind only after expansion: **unmeasured** — 00 deleted its target "
             "directories after extraction, so no built proc-macro dylibs exist for an expansion probe; "
             "derive-generated impls (e.g. `Parser::parse` via `#[derive(Parser)]`) are absent from the "
             "client's view and their uses show up as unbound method calls above.")]
    other = Counter()
    for r in rows:
        other.update(r["comparison"]["other_targets"])
    nd = [e for r in rows for e in r["comparison"]["nondep_examples"]]
    nd_causes = Counter()
    for e in nd:
        nd_causes[(e["truth"][0], e["client"][1] if len(e["client"]) > 1 else "?")] += 1
    L += ["", f"- **Wrong (non-dependency truth): {tot.get('wrong_nondep', 0)}** — ground truth targets own "
          f"code or std, the client names a dependency item. By (truth class, client release): "
          + ", ".join(f"{k[0]} → {k[1]}: {v}" for k, v in nd_causes.most_common(8))
          + ". Examples: " + "; ".join(f"`{e['text']}` {e['file']}:{e['line']} truth `{e['truth'][1]}` "
                                       f"client `{e['client'][2] if len(e['client']) > 2 else e['client']}`"
                                       for e in nd[:6]) + "." if nd else
          f"- **Wrong (non-dependency truth): 0** — no reference whose ground truth is own code or std "
          f"is named as a dependency item by the client (std-trait methods implemented by a dependency are "
          f"named by the std trait method; field shorthands answer both the local and the field)."]
    L.append("- Non-dependency truth links (own code, toolchain), client agreement category: "
             + ", ".join(f"{k} {v}" for k, v in sorted(other.items(), key=lambda kv: -kv[1])[:8]))
    wr = [e for r in rows for e in r["comparison"]["wrong_examples"]]
    if wr:
        L += ["", f"**Wrong bindings ({s['references']['wrong']}), examples:**", ""]
        for e in wr[:12]:
            L.append(f"- `{e['text']}` {e['file']}:{e['line']} truth `{e['truth'][0]} {e['truth'][1]}` "
                     f"client `{' '.join(str(x) for x in e['client'])}`")
    p = res["producer"]
    L += ["", f"**Producer.** {p['artifacts']} stub artifacts for {p['releases']} releases. Generation "
          f"from rustdoc JSON: {_f(p['generate_cpu_s_total'], 1)} CPU s total, median "
          f"{_f(p['generate_cpu_s_median'], 3)} s per release; on top of the rustdoc JSON run itself "
          f"(00's producer, median {_f(p['rustdoc_json_cpu_s_median'], 2)} CPU s per release-profile used). "
          f"Stub source {p['lib_bytes_total'] // 1024} KiB in total; published artifacts (stub + table, "
          f"zstd) {p['artifact_zst_bytes_total'] // 1024} KiB, median {_f(p['artifact_zst_bytes_median'], 0)} "
          f"bytes. Types rustdoc JSON could not render: {p['unrenderable_types']}.",
          "", f"**Client cost.** rust-analyzer over own code + stubs: median "
          f"{_f(s['client']['cpu_s_median'])} CPU s / {_f(s['client']['wall_s_median'])} s wall; the same "
          f"graph with empty own crates (stub + sysroot load) {_f(s['client']['parse_cpu_s_median'])} CPU s; "
          f"sysroot alone {', '.join(f'{k} {_f(v)}' for k, v in res['sysroot_only_cpu_s'].items())} CPU s. "
          f"Baseline (00: rustc metadata builds of every dependency, proc macros and build scripts, plus "
          f"the own crate's rustdoc) median {_f(s['baseline']['cpu_s_median'])} CPU s, of which dependencies "
          f"{_f(s['baseline']['dependency_cpu_s_median'])}.",
          "", f"**Not compared:** dependency references inside the own crates' build-script-generated "
          f"code (OUT_DIR pages; tokei's `language_type.rs`): "
          f"{sum(r['comparison']['references'].get('excluded_generated_dep_refs', 0) for r in rows)}. "
          "00 removed its target directories, so neither the generated file nor the own build script's "
          "outputs exist for the client; running the consumer's own build script would require compiling "
          "its build-dependencies, which this client does not do. Truth references from own code into "
          "those generated items are own-code links the client cannot resolve (not dependency references).",
          "", f"**Dependency files opened:** {s['dependency_files_opened']} opened, "
          f"{s['dependency_files_probed']} probed, over {len(rows)} client runs."]
    L += ["", rust_rmeta.markdown(res["rmeta"])]
    return "\n".join(L)


# ------------------------------------------------------------------ check

FIXTURE = Path(__file__).resolve().parents[1] / "rust" / "fixture"


def check():
    tc = Toolchain()
    tc.verify()
    doc = json.loads((FIXTURE / "dep.rustdoc.json").read_text())
    std = rust_stubs.StdPaths(str(tc.html))
    text, table, stats, _pm = rust_stubs.generate(doc, "dep", std)
    work = BUILD / "check"
    if work.exists():
        shutil.rmtree(work)
    (work / "dep" / "src").mkdir(parents=True)
    (work / "dep" / "src" / "lib.rs").write_text(text)
    (work / "app").mkdir()
    shutil.copy(FIXTURE / "app.rs", work / "app" / "main.rs")
    (work / "rust-project.json").write_text(json.dumps({
        "sysroot": str(tc.sysroot), "sysroot_src": str(tc.src), "crates": [
            {"display_name": "dep", "root_module": str(work / "dep" / "src" / "lib.rs"), "edition": "2021",
             "deps": [], "cfg": [], "is_workspace_member": False, "version": "1.0.0",
             "source": {"include_dirs": [str(work / "dep" / "src")], "exclude_dirs": []}},
            {"display_name": "app", "root_module": str(work / "app" / "main.rs"), "edition": "2021",
             "deps": [{"crate": 0, "name": "dep"}], "cfg": [], "is_workspace_member": True}]}))
    # Audit self-test: the fixture's "dependency source" is denied; the stub is not.
    fake_dep = work / "registry-src"
    fake_dep.mkdir()
    (fake_dep / "lib.rs").write_text("pub struct Secret;\n")
    out = work / "index.scip"
    r = harness.measured([tc.ra, "scip", ".", "--output", out], cwd=work, env=tc.env,
                         deny=[fake_dep], audit=True, log=work / "openlog")
    assert r["exit"] == 0, r["stderr"][-2000:]
    a = harness.classify_openlog(work / "openlog", [fake_dep])
    assert a["dependency_opened"] == 0 and a["dependency_probed"] == 0, a
    docs = rust_scip.read_index(out.read_bytes())
    info = {"own_names": {("app", ".")}, "names": {("dep", "1.0.0"): "dep@1.0.0"},
            "tables": {"dep@1.0.0": table}, "dep_release": {}}
    expected = json.loads((FIXTURE / "expected.json").read_text())
    app = next(d for d in docs if d["path"].endswith("app/main.rs"))
    src = (work / "app" / "main.rs").read_text().split("\n")
    got = {}
    for o in app["occurrences"]:
        if o["roles"] & rust_scip.DEFINITION_ROLE:
            continue
        line, col = o["range"][0], o["range"][1]
        tok = src[line][col:o["range"][3]]
        t = client_target(o["symbol"], info)
        if t[0] == "dependency":
            got[f"{line + 1}:{tok}"] = t[2]
        elif t[0] == "toolchain":
            got[f"{line + 1}:{tok}"] = "toolchain:" + (t[2] or "")
    bad = {k: (v, got.get(k)) for k, v in expected.items() if got.get(k) != v}
    if bad:
        raise SystemExit(f"rust fixture check failed: {json.dumps(bad, indent=1)}\nstub:\n{text}")
    # Negative audit check: a client that reads the denied file must be caught.
    neg = work / "neg"
    neg.mkdir()
    (neg / "main.rs").write_text("fn main() {}\n")
    (neg / "rust-project.json").write_text(json.dumps({
        "sysroot": str(tc.sysroot), "sysroot_src": str(tc.src), "crates": [
            {"display_name": "secret", "root_module": str(fake_dep / "lib.rs"), "edition": "2021",
             "deps": [], "cfg": [], "is_workspace_member": False, "version": "1.0.0",
             "source": {"include_dirs": [str(fake_dep)], "exclude_dirs": []}},
            {"display_name": "app", "root_module": str(neg / "main.rs"), "edition": "2021",
             "deps": [{"crate": 0, "name": "secret"}], "cfg": [], "is_workspace_member": True}]}))
    harness.measured([tc.ra, "scip", ".", "--output", neg / "neg.scip"],
                     cwd=neg, env=tc.env, deny=[fake_dep], audit=True, log=work / "neg.openlog")
    a = harness.classify_openlog(work / "neg.openlog", [fake_dep])
    if a["dependency_opened"] + a["dependency_probed"] == 0:
        raise SystemExit("rust audit self-test failed: a client reading a denied dependency was not caught")
    print(f"rust check: {len(expected)} fixture references resolve as expected; audit self-test ok "
          f"(negative run: {a['dependency_opened'] + a['dependency_probed']} dependency accesses caught)",
          flush=True)
    shutil.rmtree(work, ignore_errors=True)
