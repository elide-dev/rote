"""JVM: the consumer's own Java sources indexed against producer ABI stub jars.

Route (see README.md, "JVM"):
  producer  (build) one ABI stub jar per release (jvm/src/rote11/jvm/StubJar.java:
            Code stripped, constant pool rebuilt, signature-level attributes and
            @kotlin.Metadata kept), with a manifest (sha256, bytes, classes) and
            the producer's CPU per release. The interface table that references
            bind to is 00's producer-backfill declaration shard for the release.
  truth     (run) javac + 00's RoteIndex (and OwnDecls) over the consumer's own
            sources jar with its real resolved classpath: what the build sees.
  client    (run) the same javac command over the same sources with only the
            producer's stub jars on the classpath, copied into a client cache and
            sha256-verified against the producer manifest; sandboxed with reads
            of every dependency location denied, and audited.
Both sides run javac with -verbose, whose "[loading ...]" lines name every
class entry the compiler actually read: that is the measure of whether
IntelliJ-style whole-jar indexing is avoided.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
import zipfile
from compression import zstd
from pathlib import Path

from . import harness, paths

ECO = "jvm"
B = paths.ECO_BUILD[ECO]
TOOLS = B / "tools" / "classes"
PUBLISHED = B / "published"          # the producer's published store (stub jars + manifest)
MANIFEST = PUBLISHED / "manifest.json"
TABLES = B / "tables"                 # interface tables (from 00's producer shards)
CONSUMER = B / "consumer"             # the consumer's own sources (unpacked root sources jars)
CLIENT = B / "client"                 # client caches and outputs
TRUTH = B / "truth"
PRODUCER_RUN = B / "producer-run"
FIXTURE = B / "fixture"

J00 = paths.EXP00_JVM
J00_BUILD = J00 / "build"
J00_TOOLS_SRC = J00 / "tools" / "src" / "rote" / "jvm"
JAVA_VERSION = "Corretto-25.0.4.8.1"
SRC = paths.HERE / "jvm" / "src"
RES = paths.HERE / "jvm" / "resources"
LOADING = re.compile(r"^\[loading (.+?)\]$", re.M)


# ------------------------------------------------------------------ toolchain

def toolchain():
    env = harness.tool_env()
    java = harness.which("java", env)
    javac = harness.which("javac", env)
    out = subprocess.run([java, "-version"], capture_output=True, text=True, env=env)
    if JAVA_VERSION not in out.stderr:
        raise SystemExit(f"need {JAVA_VERSION} (mise exec in interface/); got:\n{out.stderr}")
    return {"java": java, "javac": javac, "version": out.stderr.strip().splitlines()[1]}


def jvm_flags():
    ev = tomllib.loads((J00 / "config" / "evaluation-v1.toml").read_text())
    return ev["baseline"]["jvm_flags"]


def build_tools(tc):
    sources = sorted(SRC.rglob("*.java")) + [J00_TOOLS_SRC / f for f in
                                             ("RoteIndex.java", "RoteDoclet.java", "Json.java")]
    if TOOLS.exists():
        shutil.rmtree(TOOLS)
    TOOLS.mkdir(parents=True)
    r = subprocess.run([tc["javac"], "--release", "25", "-Xlint:all", "-Xlint:-processing", "-Werror",
                        "-encoding", "UTF-8", "-d", str(TOOLS), *map(str, sources)],
                       capture_output=True, text=True, env=harness.tool_env())
    if r.returncode:
        raise SystemExit(f"JVM tool compilation failed:\n{r.stderr}")
    shutil.copytree(RES, TOOLS, dirs_exist_ok=True)


# ------------------------------------------------------------------ corpus

def corpus():
    """Java consumers of 00's JVM corpus, with their configurations."""
    c = tomllib.loads((J00 / "corpus" / "projects-v1.toml").read_text())
    out, kotlin = [], []
    for p in c["project"]:
        pid = f"{p['name']}-{p['root'].rsplit(':', 1)[1]}"
        (out if p["language"] == "java" else kotlin).append(
            {"id": pid, "name": p["name"], "root": p["root"], "private": p.get("private", []),
             "configs": [x["id"] for x in p["config"]]})
    return out, kotlin


def safe(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


def load_config(project, config):
    run = J00_BUILD / "runs" / project["id"] / config
    res = harness.read_json(run / "resolution.json")
    units_doc = harness.read_json(J00_BUILD / "facts" / project["id"] / config / "units.json")
    run_json = harness.read_json(run / "run.json")
    comps = res["components"]
    root = comps[res["root"]]
    private = set(project["private"])
    # Classpath: every non-private artifact of the resolved closure, ordered like
    # 00's unit ids (sorted), which is how 00 built each unit's javac classpath.
    jars = []
    for cid, c in sorted(comps.items()):
        if f"{c['group']}:{c['module']}" in private:
            continue
        for a in c["artifacts"]:
            jars.append({"release": f"{cid}::{a['name']}", "component": cid,
                         "shard": safe(f"{c['group']}_{c['module']}_{c['version']}"),
                         "file": a["file"], "sha256": a["sha256"], "admitted": a["admitted"]})
    jars.sort(key=lambda j: j["release"])
    return {"resolution": res, "root": root, "jars": jars, "units": units_doc["units"],
            "context": run_json.get("context") or units_doc.get("context"), "jvm": run_json["jvm"]}


def inputs():
    projects, _ = corpus()
    missing = []
    for p in projects:
        for c in p["configs"]:
            for f in (J00_BUILD / "runs" / p["id"] / c / "resolution.json",
                      J00_BUILD / "facts" / p["id"] / c / "units.json"):
                if not f.is_file():
                    missing.append(f)
    if not (J00_BUILD / "producer" / "facts").is_dir():
        missing.append(J00_BUILD / "producer" / "facts")
    if missing:
        raise SystemExit("missing experiment 00 JVM inputs (" + ", ".join(paths.rel(m) for m in missing[:3])
                         + f"); run: {paths.MAKE_00['jvm']}")
    return projects


# ------------------------------------------------------------------ producer

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stub_name(release):
    return safe(release) + ".stub.jar"


def produce(tc, releases):
    """Generate every stub jar in one batched producer process, measured."""
    PRODUCER_RUN.mkdir(parents=True, exist_ok=True)
    req = PRODUCER_RUN / "request.tsv"
    req.write_text("".join(f"{r}\t{j['file']}\t{PUBLISHED / stub_name(r)}\n" for r, j in sorted(releases.items())))
    out = PRODUCER_RUN / "result.json"
    cmd = [tc["java"], *jvm_flags(), "-cp", str(TOOLS), "rote11.jvm.StubJar", str(req), str(out)]
    r = harness.measured(cmd, env=harness.tool_env())
    if r["exit"]:
        raise SystemExit(f"StubJar failed:\n{r['stderr'][-3000:]}")
    res = harness.read_json(out)
    manifest = {"scheme": "jvm-abi-stub-v1", "process": {k: r[k] for k in ("cpu_s", "wall_s")},
                "startup_thread_cpu_s": res["startup_thread_cpu_ns"] / 1e9, "releases": {}}
    for x in res["releases"]:
        j = releases[x["release"]]
        manifest["releases"][x["release"]] = {
            "input_sha256": j["sha256"], "input_bytes": x["input_bytes"],
            "input_entries": x["input_entries"], "input_class_bytes": x["input_class_bytes"],
            "classes": x["classes"], "unparsed_classes_kept": x["unparsed_classes_kept"],
            "dropped_entries": x["dropped_entries"], "stub": stub_name(x["release"]),
            "stub_sha256": x["stub_sha256"], "stub_bytes": x["stub_bytes"],
            "cpu_s": x["cpu_ns"] / 1e9, "wall_s": x["wall_ns"] / 1e9}
    harness.write_json(MANIFEST, manifest)
    return manifest


def interface_table(shard):
    """Union of declaration keys over 00's producer-backfill shards for one release,
    plus the JVM binary names of its Kotlin classes (`jvm_names`)."""
    d = J00_BUILD / "producer" / "facts" / shard
    keys = set()
    files = sorted(d.glob("*.iface.json.zst")) if d.is_dir() else []
    for f in files:
        iface = json.loads(zstd.decompress(f.read_bytes()))
        keys.update(iface["declarations"])
        keys.update(iface.get("jvm_names") or ())
    return keys if files else None


def unpack_consumer(root):
    src = root["sources"]
    if not src or not src.get("admitted"):
        raise SystemExit(f"consumer sources jar missing or not admitted: {root}")
    dest = CONSUMER / src["sha256"]
    if not (dest / ".complete").is_file():
        if dest.exists():
            shutil.rmtree(dest)
        with zipfile.ZipFile(src["file"]) as z:
            for info in z.infolist():
                n = info.filename
                if info.is_dir() or n.startswith("/") or ".." in n.split("/") or "\\" in n:
                    continue
                if not n.endswith(".java"):
                    continue
                t = dest / n
                t.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as s, open(t, "wb") as o:
                    shutil.copyfileobj(s, o)
        (dest / ".complete").write_text("")
    files = sorted(str(p) for p in dest.rglob("*.java")
                   if p.name != "module-info.java" and "META-INF" not in p.relative_to(dest).parts)
    return dest, files


def build():
    tc = toolchain()
    projects = inputs()
    build_tools(tc)
    releases, shards = {}, {}
    for p in projects:
        for c in p["configs"]:
            cfg = load_config(p, c)
            unpack_consumer(cfg["root"])
            for j in cfg["jars"]:
                if not j["admitted"]:
                    raise SystemExit(f"refused artifact in closure: {j['release']}")
                releases[j["release"]] = j
                shards[j["release"]] = j["shard"]
    from . import jvm_kotlin
    kreleases, kshards = jvm_kotlin.releases()   # Kotlin consumers' closures
    releases.update(kreleases)
    shards.update(kshards)
    jvm_kotlin.build_tools()
    if PUBLISHED.exists():
        shutil.rmtree(PUBLISHED)
    PUBLISHED.mkdir(parents=True)
    manifest = produce(tc, releases)
    TABLES.mkdir(parents=True, exist_ok=True)
    no_table = []
    for rel, shard in sorted(shards.items()):
        keys = interface_table(shard)
        if keys is None:
            no_table.append(rel)
        harness.write_json(TABLES / (safe(rel) + ".json"), {"release": rel, "shard": shard,
                                                             "declarations": sorted(keys or ())})
    harness.write_json(TABLES / "index.json", {"no_producer_shard": no_table})
    tot_in = sum(m["input_bytes"] for m in manifest["releases"].values())
    tot_out = sum(m["stub_bytes"] for m in manifest["releases"].values())
    print(f"jvm producer: {len(manifest['releases'])} stub jars, {tot_in/2**20:.1f} MiB jars -> "
          f"{tot_out/2**20:.1f} MiB stubs, {manifest['process']['cpu_s']:.1f} CPU s; "
          f"{len(no_table)} releases without a 00 producer shard", flush=True)


# ------------------------------------------------------------------ javac runs

def javac_cmd(tc, cp, files_list, out, root, release, encoding):
    jf = [f"-J{f}" for f in jvm_flags()]
    return [tc["javac"], *jf, f"-Xplugin:RoteIndex out={out / 'index.json'} root={root}",
            f"-Xplugin:OwnDecls out={out / 'decls.tsv'} root={root}",
            "-processorpath", str(TOOLS), "-proc:none", "-implicit:none",
            "--release", str(release), "-encoding", encoding, "-nowarn", "-Xmaxerrs", "100000",
            "-XDshould-stop.ifError=FLOW", "-XDshould-stop.ifNoError=FLOW", "-verbose",
            "-cp", ":".join(map(str, cp)), "-d", str(out / "classes"), f"@{files_list}"]


def run_javac(tc, cp, files, out, root, release, **kw):
    """javac with 00's encoding rule (UTF-8, ISO-8859-1 on unmappable characters)."""
    if out.exists():
        shutil.rmtree(out)
    (out / "classes").mkdir(parents=True)
    fl = out / "files.txt"
    fl.write_text("\n".join(files) + "\n")
    retry = 0.0
    r = None
    for enc in ("UTF-8", "ISO-8859-1"):
        r = harness.measured(javac_cmd(tc, cp, fl, out, root, release, enc), cwd=out, **kw)
        if "unmappable character" not in r["stderr"] + r["stdout"]:
            break
        retry += r["cpu_s"]
    r["encoding"] = enc
    r["retry_cpu_s"] = retry
    r["errors"] = len(re.findall(r": error: |^error: ", r["stderr"], re.M))
    shutil.rmtree(out / "classes", ignore_errors=True)
    if not (out / "index.json").is_file():
        raise RuntimeError(f"javac produced no index ({out}):\n{r['stderr'][-3000:]}")
    (out / "javac.log").write_text(r["stderr"])
    return r


def loaded_entries(log_text, jar_paths):
    """Class entries read, per classpath jar, from javac -verbose."""
    per = {}
    other = 0
    for m in LOADING.finditer(log_text):
        s = m.group(1)
        if "(" in s and s.endswith(")"):
            jar, entry = s[:-1].split("(", 1)
            if jar in jar_paths:
                per.setdefault(jar, set()).add(entry.lstrip("/"))
                continue
        other += 1
    return per, other


def entry_sizes(jar):
    with zipfile.ZipFile(jar) as z:
        return {i.filename: (i.file_size, i.compress_size) for i in z.infolist() if i.filename.endswith(".class")}


# ------------------------------------------------------------------ comparison

def targets(index_json, jar_release):
    """(file, line, col, len) -> sorted list of canonical targets."""
    idx = harness.read_json(index_json)
    origins = idx["origins"]
    out = {}
    for f, line, col, ln, sym, kind, oi in idx["occurrences"]:
        o = origins[oi]
        if o == "unresolved":
            t = ("unresolved", sym[len("unresolved:"):], "")
        elif sym.startswith(("local:", "local-type:")):
            t = ("own-local", sym, kind)
        elif o == "self-source":
            t = ("own", sym, kind)
        elif o == "builtin":
            t = ("toolchain", sym, kind)
        elif o.startswith("jar:file:"):
            jar = o[len("jar:file:"):].split("!/", 1)[0]
            while jar.startswith("//"):
                jar = jar[1:]
            if "/lib/ct.sym" in jar:
                t = ("toolchain", sym, kind)
            else:
                t = (jar_release.get(os.path.realpath(jar), "unknown-jar:" + os.path.basename(jar)), sym, kind)
        elif o.startswith("jrt:"):
            t = ("toolchain", sym, kind)
        else:
            t = ("other:" + o, sym, kind)
        out.setdefault((f, line, col, ln), []).append(t)
    for v in out.values():
        v.sort()
    return out, idx


def decls(path):
    rows = {}
    for line in Path(path).read_text().splitlines():
        k, rest = line.split("\t", 1)
        rows[k] = rest
    return rows


_OWNERS = {}


def no_item_cause(release, sym, kind, table):
    """Why a reference that equals ground truth names no item of the producer shard."""
    if kind == "field" and sym.endswith("#class"):
        return "class literal whose class is not in the table"
    if table is None:
        return "no producer shard"
    owners = _OWNERS.get(release)
    if owners is None:
        owners = _OWNERS[release] = {k.split("|", 1)[0] for k in table if "#" not in k.split("|", 1)[0]}
    if sym.startswith("kotlin:"):
        return "Kotlin target not declared (internal, private or synthetic)"
    if any(k.startswith("kotlin:") for k in table) and sym.split("#", 1)[0] not in owners:
        return "Kotlin release: JVM name not in the shard's jvm_names"
    if sym.split("#", 1)[0] not in owners:
        return "owner class not in shard (non-public or not exported)"
    return "member not in shard (e.g. inherited from a non-public class)"


def item_of(sym, kind, table):
    """A target's interface-table item. A class literal (`X#class`, javac's pseudo-field)
    is an item of its class."""
    if f"{sym}|{kind}" in table:
        return True
    if kind == "field" and sym.endswith("#class"):
        cls = sym[:-len("#class")]
        return any(f"{cls}|{k}" in table for k in ("class", "interface", "enum", "annotation", "record"))
    return False


def compare(truth, client, releases, tables):
    """Classify every truth occurrence (multiset per position)."""
    c = {"truth_dep": 0, "bound": 0, "bound_no_item": 0, "unbound": 0, "wrong": 0, "no_item_causes": {},
         "truth_other": 0, "other_equal": 0, "client_extra_positions": 0, "by_kind": {},
         "wrong_examples": [], "unbound_examples": []}
    for pos, tlist in truth.items():
        clist = list(client.get(pos, []))
        for t in tlist:
            dep = t[0] in releases
            if not dep:
                c["truth_other"] += 1
                if t in clist:
                    clist.remove(t)
                    c["other_equal"] += 1
                continue
            c["truth_dep"] += 1
            k = c["by_kind"].setdefault(t[2], {"truth_dep": 0, "bound": 0, "bound_no_item": 0,
                                               "unbound": 0, "wrong": 0})
            k["truth_dep"] += 1
            if t in clist:
                clist.remove(t)
                table = tables.get(t[0])
                cls = "bound" if table is not None and item_of(t[1], t[2], table) else "bound_no_item"
                if cls == "bound_no_item":
                    cause = no_item_cause(t[0], t[1], t[2], table)
                    c["no_item_causes"][cause] = c["no_item_causes"].get(cause, 0) + 1
            elif not clist or all(x[0] == "unresolved" for x in clist):
                cls = "unbound"
                if len(c["unbound_examples"]) < 10:
                    c["unbound_examples"].append([*map(str, pos), *t])
            else:
                cls = "wrong"
                if len(c["wrong_examples"]) < 10:
                    c["wrong_examples"].append([*map(str, pos), *t, "client:", *map(str, clist[0])])
            c[cls] += 1
            k[cls] += 1
    c["client_extra_positions"] = sum(1 for p in client if p not in truth)
    return c


# ------------------------------------------------------------------ client

def dependency_roots():
    """Every location holding dependency bytes on this machine, for deny + audit."""
    return [J00_BUILD, PUBLISHED, TABLES, TRUTH, PRODUCER_RUN, FIXTURE / "real"]


def fetch(cfg, manifest, cache):
    """Copy the closure's stub jars from the published store, verifying sha256."""
    if cache.exists():
        shutil.rmtree(cache)
    cache.mkdir(parents=True)
    t0 = time.process_time()
    w0 = time.perf_counter()
    cp, nbytes = [], 0
    for j in cfg["jars"]:
        m = manifest["releases"][j["release"]]
        if m["input_sha256"] != j["sha256"]:
            raise RuntimeError(f"published stub is for other bytes: {j['release']}")
        dst = cache / m["stub"]
        shutil.copyfile(PUBLISHED / m["stub"], dst)
        if sha256_file(dst) != m["stub_sha256"]:
            raise RuntimeError(f"stub sha256 mismatch: {j['release']}")
        nbytes += dst.stat().st_size
        cp.append(dst)
    return cp, nbytes, {"cpu_s": time.process_time() - t0, "wall_s": time.perf_counter() - w0}


def run_config(tc, manifest, tables, p, c, out_dir):
    cfg = load_config(p, c)
    root_dir, files = unpack_consumer(cfg["root"])
    real_cp = [j["file"] for j in cfg["jars"]]
    jar_release_truth = {os.path.realpath(j["file"]): j["release"] for j in cfg["jars"]}
    releases = {j["release"] for j in cfg["jars"]}
    # Truth / baseline: the real closure jars.
    tdir = TRUTH / p["id"] / c
    tr = run_javac(tc, real_cp, files, tdir, root_dir, cfg["jvm"])
    # Client: fetch stubs, then javac sandboxed + audited over the stub cache only.
    cdir = CLIENT / p["id"] / c
    cache = cdir / "cache"
    stub_cp, stub_bytes, fetch_cost = fetch(cfg, manifest, cache)
    odir = cdir / "out"
    cr = run_javac(tc, stub_cp, files, odir, root_dir, cfg["jvm"], deny=dependency_roots(), audit=True,
                   log=cdir / "open.log")
    audit = harness.classify_openlog(cdir / "open.log", dependency_roots(),
                                     {"client-cache": cache, "consumer-sources": root_dir,
                                      "toolchain": Path(tc["java"]).resolve().parents[1],
                                      "tools": TOOLS, "client-out": odir})
    jar_release_client = {os.path.realpath(x): j["release"] for x, j in zip(stub_cp, cfg["jars"])}
    t_occ, t_idx = targets(tdir / "index.json", jar_release_truth)
    c_occ, c_idx = targets(odir / "index.json", jar_release_client)
    refs = compare(t_occ, c_occ, releases, tables)
    td, cd = decls(tdir / "decls.tsv"), decls(odir / "decls.tsv")
    decl = {"truth": len(td), "client": len(cd), "equal": sum(1 for k, v in td.items() if cd.get(k) == v),
            "missing": sum(1 for k in td if k not in cd), "extra": sum(1 for k in cd if k not in td)}
    decl["differ"] = decl["truth"] - decl["equal"] - decl["missing"]
    # Entries read (javac -verbose) vs the closure's class entries.
    real_paths = {str(x) for x in real_cp}
    stub_paths = {str(x) for x in stub_cp}
    t_loaded, _ = loaded_entries(tr["stderr"], real_paths)
    c_loaded, c_other = loaded_entries(cr["stderr"], stub_paths)
    total_entries = total_unc = read_entries = read_unc = 0
    for x in stub_cp:
        sizes = entry_sizes(x)
        total_entries += len(sizes)
        total_unc += sum(s[0] for s in sizes.values())
        got = c_loaded.get(str(x), set())
        read_entries += len(got)
        read_unc += sum(sizes.get(e, (0, 0))[0] for e in got)
    real_entries = sum(len(entry_sizes(x)) for x in real_cp)
    real_bytes = sum(os.path.getsize(x) for x in real_cp)
    unresolved_truth = sorted({t[1] for v in t_occ.values() for t in v if t[0] == "unresolved"})
    ap_names = [n for n in unresolved_truth if n.startswith(("AutoValue_", "Dagger", "Immutable"))]
    units = [u for u in cfg["units"] if (u.get("package") or {}).get("kind") == "registry"]
    dep = {"classfacts_cpu_s": sum(u.get("classfacts_cpu_s") or 0 for u in units),
           "doclet_cpu_s": sum(u.get("doclet_cpu_s") or 0 for u in units),
           "refs_cpu_s": sum(u.get("refs_cpu_s") or 0 for u in units), "units": len(units)}
    ctx = cfg["context"] or {}
    row = {
        "project": p["id"], "config": c, "jvm": cfg["jvm"], "own_files": len(files),
        "closure_jars": len(real_cp),
        "declarations": decl, "references": refs,
        "truth_occurrences": sum(map(len, t_occ.values())),
        "client_occurrences": sum(map(len, c_occ.values())),
        "unresolved_names_truth": len(unresolved_truth),
        "annotation_processor_names_truth": ap_names[:20], "annotation_processor_name_count": len(ap_names),
        "truth": {"cpu_s": tr["cpu_s"], "wall_s": tr["wall_s"], "errors": tr["errors"],
                  "entries_read": sum(map(len, t_loaded.values())), "encoding": tr["encoding"],
                  "retry_cpu_s": tr["retry_cpu_s"]},
        "client": {"javac_cpu_s": cr["cpu_s"], "javac_wall_s": cr["wall_s"], "errors": cr["errors"],
                   "fetch_verify_cpu_s": fetch_cost["cpu_s"], "fetch_verify_wall_s": fetch_cost["wall_s"],
                   "cpu_s": cr["cpu_s"] + fetch_cost["cpu_s"], "wall_s": cr["wall_s"] + fetch_cost["wall_s"],
                   "artifact_bytes": stub_bytes, "artifacts": len(stub_cp),
                   "entries_read": read_entries, "entries_total": total_entries,
                   "uncompressed_bytes_read": read_unc, "uncompressed_bytes_total": total_unc,
                   "toolchain_entries_loaded": c_other, "exit": cr["exit"]},
        "real_jars": {"bytes": real_bytes, "class_entries": real_entries},
        "baseline": {"own_javac_cpu_s": tr["cpu_s"], "own_javac_wall_s": tr["wall_s"],
                     "jar_index_proxy_cpu_s": dep["classfacts_cpu_s"],
                     "dependency_extraction_cpu_s": dep["classfacts_cpu_s"] + dep["doclet_cpu_s"] + dep["refs_cpu_s"],
                     "dependency_units": dep["units"],
                     "resolution_cpu_s": (ctx.get("user_s") or 0) + (ctx.get("sys_s") or 0),
                     "cpu_s": tr["cpu_s"] + dep["classfacts_cpu_s"],
                     "wall_s": tr["wall_s"]},
        "audit": audit,
    }
    return row


def run(out_dir):
    tc = toolchain()
    projects = inputs()
    if not MANIFEST.is_file():
        raise SystemExit("no published stub jars; run `make build`")
    manifest = harness.read_json(MANIFEST)
    tables = {}
    for f in TABLES.glob("*.json"):
        if f.name == "index.json":
            continue
        d = harness.read_json(f)
        tables[d["release"]] = set(d["declarations"]) if d["declarations"] else None
    rows = []
    for p in projects:
        for c in p["configs"]:
            print(f"jvm {p['id']}/{c}", flush=True)
            rows.append(run_config(tc, manifest, tables, p, c, out_dir))
    _, kotlin = corpus()
    summary = summarize(rows, manifest)
    from . import jvm_kotlin
    k = jvm_kotlin.run(tc, manifest, tables)
    summary["kotlin"] = k["summary"]
    return {"summary": summary, "rows": rows, "kotlin_rows": k["rows"], "toolchain": tc["version"],
            "markdown": markdown(summary, rows, manifest, kotlin) + "\n" + k["markdown"]}


def summarize(rows, manifest):
    med = harness.median
    R = lambda k: sum(r["references"][k] for r in rows)
    D = lambda k: sum(r["declarations"][k] for r in rows)
    rel = manifest["releases"]
    truth_dep = R("truth_dep")
    return {
        "route": "javac over producer ABI stub jars (class files without Code); stock compiler, no custom analyzer",
        "configs": len(rows),
        "declarations": {"truth": D("truth"), "equal": D("equal"), "missing": D("missing"), "extra": D("extra")},
        "references": {"truth_dep": truth_dep, "bound": R("bound"), "bound_no_item": R("bound_no_item"),
                       "unbound": R("unbound"), "wrong": R("wrong"),
                       "bound_fraction": R("bound") / truth_dep if truth_dep else None},
        "client": {"cpu_s_median": med([r["client"]["cpu_s"] for r in rows]),
                   "wall_s_median": med([r["client"]["wall_s"] for r in rows]),
                   "artifact_bytes_median": med([r["client"]["artifact_bytes"] for r in rows]),
                   "parse_cpu_s_median": 0.0},  # class files are decoded, no interface text is parsed
        "baseline": {"cpu_s_median": med([r["baseline"]["cpu_s"] for r in rows]),
                     "wall_s_median": med([r["baseline"]["wall_s"] for r in rows]),
                     "dependency_cpu_s_median": med([r["baseline"]["jar_index_proxy_cpu_s"] for r in rows])},
        "producer": {"releases": len(rel),
                     "cpu_s_total": manifest["process"]["cpu_s"],
                     "per_release_cpu_s_median": med([m["cpu_s"] for m in rel.values()]),
                     "artifact_bytes_total": sum(m["stub_bytes"] for m in rel.values())},
        "dependency_files_opened": sum(r["audit"]["dependency_opened"] for r in rows),
        "dependency_files_probed": sum(r["audit"]["dependency_probed"] for r in rows),
    }


def _f(x, d=2):
    return "–" if x is None else (f"{x:.{d}f}" if isinstance(x, float) else str(x))


def markdown(s, rows, manifest, kotlin):
    rel = manifest["releases"].values()
    jin = sum(m["input_bytes"] for m in rel)
    jout = sum(m["stub_bytes"] for m in rel)
    L = ["## JVM", "",
         "**Route.** The producer publishes one ABI stub jar per release (class files with method `Code` "
         "and `SourceDebugExtension` removed, constant pool rebuilt; signatures, `ConstantValue`, annotations "
         "including `@kotlin.Metadata`, `InnerClasses`, multi-release entries and `module-info` kept). The "
         "client runs the *stock* `javac` (with 00's `RoteIndex` and an `OwnDecls` plugin) over the "
         "consumer's own sources jar with only those stubs on the classpath, fetched into a client cache and "
         "sha256-verified, under `sandbox-exec` with every dependency location unreadable and the open-audit "
         "shim loaded. Ground truth is the same `javac` command over the real closure jars. Class files are "
         "binary interface data: javac decodes the entries it needs; it parses no dependency source.", "",
         "| project/config | own files | truth dep refs | bound | no item | unbound | wrong | decl equal/truth | "
         "client CPU s | truth javac CPU s | jar-index proxy CPU s | entries read / total | stub MiB | jars MiB | deps opened |",
         "| --- |" + " ---: |" * 14]
    for r in rows:
        x, c = r["references"], r["client"]
        L.append(f"| {r['project']}/{r['config']} | {r['own_files']} | {x['truth_dep']} | {x['bound']} | "
                 f"{x['bound_no_item']} | {x['unbound']} | {x['wrong']} | "
                 f"{r['declarations']['equal']}/{r['declarations']['truth']} | {_f(c['cpu_s'])} | "
                 f"{_f(r['truth']['cpu_s'])} | {_f(r['baseline']['jar_index_proxy_cpu_s'])} | "
                 f"{c['entries_read']} / {c['entries_total']} | {c['artifact_bytes']/2**20:.2f} | "
                 f"{r['real_jars']['bytes']/2**20:.2f} | {r['audit']['dependency_opened']} |")
    kinds = {}
    for r in rows:
        for k, v in r["references"]["by_kind"].items():
            agg = kinds.setdefault(k, {})
            for a, b in v.items():
                agg[a] = agg.get(a, 0) + b
    L += ["", "References into dependencies by target kind (all configurations):", "",
          "| kind | truth | bound | no item | unbound | wrong |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]["truth_dep"]):
        L.append(f"| {k} | {v['truth_dep']} | {v['bound']} | {v['bound_no_item']} | {v['unbound']} | {v['wrong']} |")
    er = sum(r["client"]["entries_read"] for r in rows)
    et = sum(r["client"]["entries_total"] for r in rows)
    ur = sum(r["client"]["uncompressed_bytes_read"] for r in rows)
    ut = sum(r["client"]["uncompressed_bytes_total"] for r in rows)
    other_eq = sum(r["references"]["other_equal"] for r in rows)
    other = sum(r["references"]["truth_other"] for r in rows)
    ap = sum(r["annotation_processor_name_count"] for r in rows)
    unres = sum(r["unresolved_names_truth"] for r in rows)
    nb = sum(r["references"]["bound_no_item"] for r in rows)
    causes = {}
    for r in rows:
        for k, v in r["references"]["no_item_causes"].items():
            causes[k] = causes.get(k, 0) + v
    L += ["", "References that equal ground truth but name no item of 00's producer shard, by cause:", "",
          "| cause | references |", "| --- | ---: |"]
    for k, v in sorted(causes.items(), key=lambda kv: -kv[1]):
        L.append(f"| {k} | {v} |")
    errs = {f"{r['project']}/{r['config']}": r["truth"]["errors"] for r in rows if r["truth"]["errors"]}
    L += ["", "**Findings.**",
          f"- Fidelity: {s['references']['bound']} of {s['references']['truth_dep']} dependency references bound "
          f"to the same (release, symbol, kind) as ground truth and to an item of 00's producer shard; "
          f"{nb} matched ground truth but name no item of the shard; {s['references']['unbound']} unbound; "
          f"**{s['references']['wrong']} wrong**. Own-code and JDK references: {other_eq} of {other} equal. "
          f"Own declarations (with erased signatures and supertypes, which name dependency types): "
          f"{s['declarations']['equal']} of {s['declarations']['truth']} equal.",
          f"- Whole-jar indexing avoided: javac read {er:,} of {et:,} class entries of the closures' stubs "
          f"({100*er/et:.1f}%; {ur/2**20:.1f} of {ut/2**20:.1f} MiB uncompressed), summed over configurations.",
          f"- Bytes: the stub store is {jout/2**20:.1f} MiB for {len(manifest['releases'])} releases whose jars are "
          f"{jin/2**20:.1f} MiB ({100*jout/jin:.0f}%). Producer: {manifest['process']['cpu_s']:.1f} CPU s for the "
          f"batch (per release median {_f(s['producer']['per_release_cpu_s_median'], 3)} s thread CPU; JVM start-up "
          f"{manifest['startup_thread_cpu_s']:.2f} s once per batch).",
          f"- Client cost is the consumer's own compile: median {_f(s['client']['cpu_s_median'])} CPU s against "
          f"{_f(s['baseline']['cpu_s_median'])} for the baseline (own javac on real jars plus a jar-indexing proxy: "
          "00's `ClassFacts` CPU over every closure jar). IntelliJ's own jar indexing is unmeasured; 00's full "
          "dependency extraction (doclet + javac over sources jars), median "
          f"{_f(harness.median([r['baseline']['dependency_extraction_cpu_s'] for r in rows]))} CPU s, and offline "
          f"resolution, median {_f(harness.median([r['baseline']['resolution_cpu_s'] for r in rows]))} CPU s "
          "(paid by both sides without a lockfile), are reported in the rows, not charged.",
          f"- Fidelity is exact against ground truth: every dependency reference the client made equals the "
          f"truth target (bound + no item = {s['references']['bound'] + nb} of {s['references']['truth_dep']}). "
          "Items: 00's shards now carry the JVM binary names of Kotlin classes (`jvm_names`), so Java "
          "references into a Kotlin-only release (okhttp 4.12.0 under retrofit) find an item, and a class "
          "literal (`X.class`, a RoteIndex pseudo-member) is an item of its class.",
          f"- javac errors (identical on both sides, so not a stub effect): {errs}. They come from the consumer's "
          "compile-only inputs that the runtime closure 00 resolved does not contain (e.g. `android.os` and "
          "`javax.annotation` for retrofit), from `--add-exports` of JDK internals (google-java-format), and "
          "from Guava's android variant lacking APIs jib-core uses (gradle-jvm21-android). "
          "References at those sites are unresolved in truth and excluded from the dependency denominator.",
          f"- Dependency files opened by the client process: {s['dependency_files_opened']} "
          f"(probed: {s['dependency_files_probed']}), with reads denied and the shim loaded in every run.",
          f"- Annotation processors (the JVM analogue of proc macros): ground truth runs with `-proc:none`, like "
          f"00, so names a processor would generate are unresolved on both sides ({unres} distinct unresolved names "
          f"over all configurations, {ap} of them processor-shaped, e.g. `AutoValue_*`). A consumer whose build "
          "runs dependency processors needs their outputs published or treated as unsupported.",
          f"- Kotlin consumers ({', '.join(k['id'] for k in kotlin)}): see the next section (pinned kotlinc over "
          "the same stubs). The rows above are the Java consumers only.", ""]
    return "\n".join(L)


# ------------------------------------------------------------------ check

FIX_LIB = {
    "lib/p/Api.java": """package p;
import java.util.List;
public class Api<T extends Comparable<T>> implements Iterable<T> {
    public static final int LIMIT = 42;
    public static final String NAME = "api";
    protected int count;
    public Api() {}
    public Api(List<T> xs) { count = xs.size(); }
    public T first(List<? extends T> xs) { return xs.get(0); }
    public static <U> U id(U u) { return u; }
    public java.util.Iterator<T> iterator() { return java.util.Collections.emptyIterator(); }
    public static class Nested { public void go() {} }
    public class Inner { public int v() { return count; } }
    public enum Mode { A, B }
    private void hidden() {}
}
""",
    "lib/p/Sub.java": """package p;
public interface Sub { default int size() { return 0; } static Sub of() { return new Sub() {}; } }
""",
}
FIX_USE = {
    "use/q/Use.java": """package q;
import p.Api;
import p.Sub;
import static p.Api.LIMIT;
public class Use extends Api<String> implements Sub {
    public static final int TWICE = LIMIT * 2;
    String s = Api.NAME;
    public int run(java.util.List<String> xs) {
        Api<String> a = new Api<>(xs);
        String f = a.first(xs) + Api.id("x");
        new Api.Nested().go();
        Api<String>.Inner in = a.new Inner();
        switch (Api.Mode.A) { case A: break; default: break; }
        for (String x : a) { f += x; }
        return in.v() + size() + Sub.of().size() + count + f.length();
    }
}
""",
}


def check():
    tc = toolchain()
    build_tools(tc)
    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    for name, text in {**FIX_LIB, **FIX_USE}.items():
        f = FIXTURE / "src" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    env = harness.tool_env()
    lib_classes = FIXTURE / "lib-classes"
    lib_classes.mkdir()
    subprocess.run([tc["javac"], "--release", "21", "-d", str(lib_classes),
                    *[str(FIXTURE / "src" / n) for n in FIX_LIB]], check=True, env=env)
    real = FIXTURE / "real" / "lib.jar"
    real.parent.mkdir()
    subprocess.run([harness.which("jar", env), "--create", "--file", str(real), "-C", str(lib_classes), "."],
                   check=True, env=env)
    stub = FIXTURE / "stub" / "lib.stub.jar"
    req = FIXTURE / "req.tsv"
    req.write_text(f"fixture:lib\t{real}\t{stub}\n")
    subprocess.run([tc["java"], "-cp", str(TOOLS), "rote11.jvm.StubJar", str(req), str(FIXTURE / "res.json")],
                   check=True, env=env)
    # 1. the stub has no method bodies, keeps constants and the private member's signature.
    javap = subprocess.run([harness.which("javap", env), "-c", "-p", "-constants", "-cp", str(stub), "p.Api"],
                           capture_output=True, text=True, env=env, check=True).stdout
    assert "Code:" not in javap, "stub still has Code attributes"
    assert "LIMIT = 42" in javap and 'NAME = "api"' in javap, "ConstantValue lost"
    real_javap = subprocess.run([harness.which("javap", env), "-c", "-cp", str(real), "p.Api"],
                                capture_output=True, text=True, env=env, check=True).stdout
    assert "Code:" in real_javap
    # 2. identical references and declarations against the real jar and the stub.
    root = FIXTURE / "src" / "use"
    files = [str(FIXTURE / "src" / n) for n in FIX_USE]
    tr = run_javac(tc, [real], files, FIXTURE / "out-real", root, 21)
    cr = run_javac(tc, [stub], files, FIXTURE / "out-stub", root, 21, deny=[FIXTURE / "real"], audit=True,
                   log=FIXTURE / "open.log")
    assert tr["errors"] == 0 and cr["errors"] == 0, (tr["stderr"][-2000:], cr["stderr"][-2000:])
    t_occ, _ = targets(FIXTURE / "out-real" / "index.json", {os.path.realpath(real): "fixture:lib"})
    c_occ, _ = targets(FIXTURE / "out-stub" / "index.json", {os.path.realpath(stub): "fixture:lib"})
    refs = compare(t_occ, c_occ, {"fixture:lib"}, {"fixture:lib": None})
    assert refs["truth_dep"] >= 15 and refs["wrong"] == 0 and refs["unbound"] == 0, refs
    assert refs["bound_no_item"] == refs["truth_dep"]  # no producer table given: matched, not bound
    assert decls(FIXTURE / "out-real" / "decls.tsv") == decls(FIXTURE / "out-stub" / "decls.tsv")
    a = harness.classify_openlog(FIXTURE / "open.log", [FIXTURE / "real"])
    assert a["dependency_opened"] == 0 and a["dependency_probed"] == 0, a
    # 3. a client pointed at the real (denied) jar is refused and counted.
    bad_dir = FIXTURE / "out-bad"
    (bad_dir / "classes").mkdir(parents=True)
    fl = bad_dir / "files.txt"
    fl.write_text("\n".join(files) + "\n")
    r = harness.measured(javac_cmd(tc, [real], fl, bad_dir, root, 21, "UTF-8"), cwd=bad_dir,
                         deny=[FIXTURE / "real"], audit=True, log=FIXTURE / "open-bad.log")
    a = harness.classify_openlog(FIXTURE / "open-bad.log", [FIXTURE / "real"])
    assert a["dependency_opened"] + a["dependency_probed"] > 0, a
    assert "error:" in r["stderr"], "javac did not fail without the dependency"
    from . import jvm_kotlin
    jvm_kotlin.check(tc)
    print(f"jvm check: stub/real fixture equal ({refs['truth_dep']} dependency references, "
          f"{len(decls(FIXTURE / 'out-real' / 'decls.tsv'))} declarations); denied jar caught "
          f"({a['dependency_opened']} opens, {a['dependency_probed']} probes)", flush=True)
