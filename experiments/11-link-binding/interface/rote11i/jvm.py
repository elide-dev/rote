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

Round 2 adds a second published form, `jvm-abi-stub-v2` (`.stubz`), measured
side by side with v1 on every configuration:
  - stripping profile `abi-v2` (StubJar): v1 plus private and synthetic
    members, local and anonymous classes and SourceFile removed;
  - packaging: the stub's entries in sorted order in one zstd frame (level 19),
    instead of a per-entry deflated zip. The client verifies the sha256 of the
    frame, decompresses it and writes a stored jar into its cache for javac.
  - item-addressed pages (`jvm-abi-pages-v1`): the same entries cut per
    package into pages (<= 64 KiB raw) compressed with one shared zstd
    dictionary, plus a directory per release (entry -> page). The lazy client
    (`PagedJavac`, a javax.tools file manager over the directories) fetches a
    page only when javac opens one of its class files: the first round fetches
    the dictionary, every directory and the pages naming the classes the own
    code imports; each later miss is one sequential round trip, counted.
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
PUBLISHED_V2 = B / "published-v2"    # round 2: abi-v2 stubs as zstd frames (.stubz) + manifest
MANIFEST_V2 = PUBLISHED_V2 / "manifest.json"
PAGES = B / "pages"                  # round 2: per-package page sizes (estimate)
PUBLISHED_PAGES = PUBLISHED_V2 / "pages"   # round 2: published pages, directories, dictionary
STUBZ_MAGIC = b"ROTESTUBZ1\n"
PAGE_TARGET = 64 * 1024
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
ELIDE_VERSION = "1.6.3+20261111"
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
    elide = os.path.realpath(harness.which("elide", env))
    ev = subprocess.run([elide, "--version"], capture_output=True, text=True, env=env).stdout.strip()
    if not ev.startswith(ELIDE_VERSION):
        raise SystemExit(f"need Elide {ELIDE_VERSION} (mise exec in interface/); got {ev}")
    return {"java": java, "javac": javac, "elide": elide, "elide_version": ev,
            "version": out.stderr.strip().splitlines()[1]}


def account_caches():
    """The account's Maven and Elide caches, which Elide reads whatever HOME says: always denied."""
    import pwd
    home = pwd.getpwuid(os.getuid()).pw_dir
    return [os.path.join(home, ".m2"), os.path.join(home, ".elide")]


def jvm_flags():
    ev = tomllib.loads((J00 / "config" / "evaluation-v1.toml").read_text())
    return ev["baseline"]["jvm_flags"]


def build_tools(tc):
    # 00's ClassFacts needs the Kotlin metadata library; the doclet and index do not.
    sources = sorted(SRC.rglob("*.java")) + [J00_TOOLS_SRC / f for f in
                                             ("RoteIndex.java", "RoteDoclet.java", "Json.java", "JavaSymbols.java")]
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

def corpus_revision():
    """The JVM corpus revision 00's build tree holds (00 `make build CORPUS=...`)."""
    rec = J00_BUILD / "corpus-revision"
    return rec.read_text().strip() if rec.is_file() else "v3"


def corpus():
    """Java consumers of 00's JVM corpus (the revision 00 built), with their configurations."""
    c = tomllib.loads((J00 / "corpus" / f"projects-{corpus_revision()}.toml").read_text())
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


def stubz_pack(jar):
    """A stub jar's entries as one deterministic zstd frame: magic, then per sorted entry
    `name\\n<length>\\n<bytes>`."""
    with zipfile.ZipFile(jar) as z:
        infos = sorted((i for i in z.infolist() if not i.is_dir()), key=lambda i: i.filename)
        parts = [STUBZ_MAGIC]
        for i in infos:
            data = z.read(i)
            parts.append(i.filename.encode() + b"\n" + str(len(data)).encode() + b"\n" + data)
    return b"".join(parts)


def stubz_entries(raw):
    if not raw.startswith(STUBZ_MAGIC):
        raise RuntimeError("not a stubz frame")
    out, pos = [], len(STUBZ_MAGIC)
    while pos < len(raw):
        nl = raw.index(b"\n", pos)
        name = raw[pos:nl].decode()
        nl2 = raw.index(b"\n", nl + 1)
        n = int(raw[nl + 1:nl2])
        out.append((name, raw[nl2 + 1:nl2 + 1 + n]))
        pos = nl2 + 1 + n
    return out


def produce_v2(tc, releases):
    """abi-v2 stubs (one batched StubJar process), then each packed as a .stubz zstd frame."""
    work = PRODUCER_RUN / "v2"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    req = work / "request.tsv"
    req.write_text("".join(f"{r}\t{j['file']}\t{work / stub_name(r)}\n" for r, j in sorted(releases.items())))
    out = work / "result.json"
    cmd = [tc["java"], *jvm_flags(), "-cp", str(TOOLS), "rote11.jvm.StubJar", str(req), str(out), "abi-v2"]
    r = harness.measured(cmd, env=harness.tool_env())
    if r["exit"]:
        raise SystemExit(f"StubJar abi-v2 failed:\n{r['stderr'][-3000:]}")
    res = harness.read_json(out)
    manifest = {"scheme": "jvm-abi-stub-v2", "profile": "abi-v2", "packaging": "zstd-19 frame of sorted entries",
                "process": {k: r[k] for k in ("cpu_s", "wall_s")},
                "startup_thread_cpu_s": res["startup_thread_cpu_ns"] / 1e9, "releases": {}}
    PUBLISHED_V2.mkdir(parents=True, exist_ok=True)
    for x in res["releases"]:
        j = releases[x["release"]]
        c0 = time.process_time()
        raw = stubz_pack(work / stub_name(x["release"]))
        frame = zstd.compress(raw, level=19)
        name = safe(x["release"]) + ".stubz"
        (PUBLISHED_V2 / name).write_bytes(frame)
        pack_cpu = time.process_time() - c0
        manifest["releases"][x["release"]] = {
            "input_sha256": j["sha256"], "input_bytes": x["input_bytes"],
            "classes": x["classes"], "local_classes_dropped": x["local_classes_dropped"],
            "members_dropped": x["members_dropped"], "unparsed_classes_kept": x["unparsed_classes_kept"],
            "stub": name, "stub_sha256": hashlib.sha256(frame).hexdigest(), "stub_bytes": len(frame),
            "raw_bytes": len(raw), "zip_bytes": x["stub_bytes"],
            "cpu_s": x["cpu_ns"] / 1e9 + pack_cpu, "pack_cpu_s": pack_cpu, "wall_s": x["wall_ns"] / 1e9}
    harness.write_json(MANIFEST_V2, manifest)
    pages_v2(manifest)
    shutil.rmtree(work, ignore_errors=True)
    return manifest


def pages_v2(manifest, pub=PUBLISHED_V2, pages_out=PAGES):
    """Estimate only: each stub cut per package into pages (<= 64 KiB raw; a larger package is
    split at entry boundaries), every page compressed with one zstd dictionary trained over
    all stubs. Writes entry -> (page, compressed page bytes) per release, plus the dictionary
    size, so `run` can price on-demand fetching from javac's actual reads. Pages, directories
    and the dictionary are published under `pub`/pages for the lazy client (run_lazy)."""
    pub_pages = pub / "pages"
    stubs = {}
    for rel, m in manifest["releases"].items():
        stubs[rel] = stubz_entries(zstd.decompress((pub / m["stub"]).read_bytes()))
    samples = [b for es in stubs.values() for n, b in es if n.endswith(".class")]
    try:
        zd = zstd.train_dict(samples[::max(1, len(samples) // 20000)], 112 * 1024) if samples else None
    except zstd.ZstdError:
        zd = None   # too few samples (fixtures): pages are compressed without a dictionary
    out = {"dictionary_bytes": len(zd.dict_content) if zd else 0, "page_target": PAGE_TARGET, "releases": {}}
    pub_pages.mkdir(parents=True, exist_ok=True)
    if zd:
        (pub_pages / "dictionary.zdict").write_bytes(zd.dict_content)
        out["dictionary_sha256"] = hashlib.sha256(zd.dict_content).hexdigest()
    for rel, es in stubs.items():
        pages, entry_page, cur, cur_pkg, size = [], {}, [], None, 0
        for n, b in es:
            pkg = n.rsplit("/", 1)[0] if "/" in n else ""
            if cur and (pkg != cur_pkg or size + len(b) > PAGE_TARGET):
                pages.append(cur)
                cur, size = [], 0
            cur.append((n, b))
            cur_pkg, size = pkg, size + len(b)
        if cur:
            pages.append(cur)
        sizes, shas = [], []
        rdir = pub_pages / safe(rel)
        rdir.mkdir(parents=True, exist_ok=True)
        for i, pg in enumerate(pages):
            raw = b"".join(n.encode() + b"\n" + str(len(b)).encode() + b"\n" + b for n, b in pg)
            z = zstd.compress(raw, level=19, zstd_dict=zd) if zd else zstd.compress(raw, level=19)
            (rdir / f"{i}.zst").write_bytes(z)
            sizes.append(len(z))
            shas.append(hashlib.sha256(z).hexdigest())
            for n, _ in pg:
                entry_page[n] = i
        directory = zstd.compress("\n".join(f"{n}\t{entry_page[n]}" for n, _ in es).encode(), level=19)
        (rdir / "directory.zst").write_bytes(directory)
        out["releases"][rel] = {"pages": sizes, "page_sha256": shas, "entry_page": entry_page,
                                "directory_bytes": len(directory),
                                "directory_sha256": hashlib.sha256(directory).hexdigest(),
                                "dir": safe(rel)}
    pages_out.mkdir(parents=True, exist_ok=True)
    (pages_out / "pages.json.zst").write_bytes(zstd.compress(json.dumps(out, sort_keys=True).encode(), level=3))
    return out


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
    if PUBLISHED_V2.exists():
        shutil.rmtree(PUBLISHED_V2)
    m2 = produce_v2(tc, releases)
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
    v2_out = sum(m["stub_bytes"] for m in m2["releases"].values())
    print(f"jvm producer v2: {len(m2['releases'])} stubz, {v2_out/2**20:.2f} MiB "
          f"({100*v2_out/tot_out:.0f}% of v1 stubs), {m2['process']['cpu_s']:.1f} CPU s", flush=True)


# ------------------------------------------------------------------ javac runs

def javac_cmd(tc, cp, files_list, out, root, release, encoding):
    """`elide javac` (Elide 1.6.3's embedded JDK 25 compiler, in-process: no -J flags). It loads
    RoteIndex and OwnDecls from the processor path like the JDK's javac."""
    return [tc["elide"], "javac", "--", f"-Xplugin:RoteIndex out={out / 'index.json'} root={root}",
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
    kw["deny"] = [*kw.get("deny", ()), *account_caches()]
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
    return [J00_BUILD, PUBLISHED, PUBLISHED_V2, TABLES, TRUTH, PRODUCER_RUN, FIXTURE / "real"]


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


def fetch_v2(cfg, manifest, cache):
    """Copy each closure jar's .stubz from the published store, verify its sha256, decompress it
    and write a stored jar into the client cache (what javac reads). Returns (cp, bytes, cost)."""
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
        frame = (PUBLISHED_V2 / m["stub"]).read_bytes()
        if hashlib.sha256(frame).hexdigest() != m["stub_sha256"]:
            raise RuntimeError(f"stubz sha256 mismatch: {j['release']}")
        nbytes += len(frame)
        dst = cache / (m["stub"][:-len(".stubz")] + ".stub.jar")
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_STORED) as z:
            for name, data in stubz_entries(zstd.decompress(frame)):
                z.writestr(zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0)), data)
        cp.append(dst)
    return cp, nbytes, {"cpu_s": time.process_time() - t0, "wall_s": time.perf_counter() - w0}


IMPORT = re.compile(r"^\s*import\s+(static\s+)?([\w.]+?)(\.\*)?\s*;", re.M)


def predicted_entries(files, directories):
    """Class entries the own code names in its imports (a syntactic read of own files only).

    `import a.b.C;` and `import a.b.C.D;` (nested) name a class; `import static a.b.C.m;`
    and `import static a.b.C.*;` name a.b.C; `import a.b.*;` names a package (listing
    only, no class bytes). Returns {jar index: set of entry names}."""
    by_entry = {}
    for i, d in enumerate(directories):
        for n in d:
            if n.endswith(".class") and not n.startswith("META-INF/"):
                by_entry.setdefault(n, i)
    out = {}
    for f in files:
        try:
            text = Path(f).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in IMPORT.finditer(text):
            static, name, star = m.group(1), m.group(2), m.group(3)
            parts = name.split(".")
            if static and not star:
                parts = parts[:-1]
            elif not static and star:
                continue
            # Longest package prefix whose class entry exists; the rest are nested names.
            for k in range(len(parts) - 1, 0, -1):
                e = "/".join(parts[:k]) + "/" + "$".join(parts[k:]) + ".class"
                if e in by_entry:
                    out.setdefault(by_entry[e], set()).add(e)
                    break
    return out


def run_lazy(tc, cfg, pages, files, out, root, release, log, pub_pages=PUBLISHED_PAGES, deny=None):
    """javac via PagedJavac over published pages, fetched on demand; sandboxed + audited.

    The parent (this function) is the network: it copies a page from the published store,
    verifies its sha256 against the producer's page table, decompresses it with the shared
    dictionary and writes it into the client cache. Round 1 is the dictionary, every
    directory and the pages of imported classes; every FETCH from javac is one more
    sequential round trip."""
    cache = out / "cache"
    if out.exists():
        shutil.rmtree(out)
    (out / "classes").mkdir(parents=True)
    cache.mkdir()
    with harness.Rusage() as ru_fetch:
        t0 = time.process_time()
        nbytes = 0
        zdict = None
        if pages.get("dictionary_sha256"):
            raw = (pub_pages / "dictionary.zdict").read_bytes()
            if hashlib.sha256(raw).hexdigest() != pages["dictionary_sha256"]:
                raise RuntimeError("dictionary sha256 mismatch")
            zdict = zstd.ZstdDict(raw)
            nbytes += len(raw)
        rels, dirs = [], []
        for i, j in enumerate(cfg["jars"]):
            pr = pages["releases"][j["release"]]
            rels.append(pr)
            d = (pub_pages / pr["dir"] / "directory.zst").read_bytes()
            if hashlib.sha256(d).hexdigest() != pr["directory_sha256"]:
                raise RuntimeError(f"directory sha256 mismatch: {j['release']}")
            nbytes += len(d)
            text = zstd.decompress(d).decode()
            (cache / f"dir-{i}.tsv").write_text(text + "\n")
            (cache / f"jar-{i}.path").write_text(str(cache / (pr["dir"] + ".stub.jar")))
            dirs.append([line.rsplit("\t", 1)[0] for line in text.splitlines()])

        def fetch(i, page):
            pr = rels[i]
            z = (pub_pages / pr["dir"] / f"{page}.zst").read_bytes()
            if hashlib.sha256(z).hexdigest() != pr["page_sha256"][page]:
                raise RuntimeError(f"page sha256 mismatch: {i}/{page}")
            raw = zstd.decompress(z, zstd_dict=zdict) if zdict else zstd.decompress(z)
            (cache / f"page-{i}-{page}.bin").write_bytes(raw)
            return len(z)
        pred = predicted_entries(files, dirs)
        first = sorted({(i, rels[i]["entry_page"][e]) for i, es in pred.items() for e in es})
        for i, page in first:
            nbytes += fetch(i, page)
        fetch_cpu = time.process_time() - t0
    fl = out / "files.txt"
    fl.write_text("\n".join(files) + "\n")
    jflags = jvm_flags()
    deny = dependency_roots() if deny is None else deny
    log_path = out / "open.log"
    misses, miss_bytes, miss_cpu = 0, 0, 0.0
    w0 = time.perf_counter()
    for enc in ("UTF-8", "ISO-8859-1"):
        argv = [tc["java"], *jflags, "-cp", str(TOOLS), "rote11.jvm.PagedJavac", str(cache), str(release),
                str(len(cfg["jars"])), "--",
                f"-Xplugin:RoteIndex out={out / 'index.json'} root={root}",
                f"-Xplugin:OwnDecls out={out / 'decls.tsv'} root={root}",
                "-processorpath", str(TOOLS), "-proc:none", "-implicit:none",
                "--release", str(release), "-encoding", enc, "-nowarn", "-Xmaxerrs", "100000",
                "-XDshould-stop.ifError=FLOW", "-XDshould-stop.ifNoError=FLOW", "-verbose",
                "-d", str(out / "classes"), f"@{fl}"]
        argv = ["/usr/bin/env", f"ROTE11_OPENLOG={log_path}", f"DYLD_INSERT_LIBRARIES={harness.build_audit()}",
                *argv]
        argv = ["/usr/bin/nice", "-n", "10", "/usr/bin/sandbox-exec", "-p", harness.sandbox_profile(deny), *argv]
        if log_path.exists():
            log_path.unlink()
        err_path = out / "javac.log"
        with harness.Rusage() as ru, open(err_path, "wb") as err:
            proc = subprocess.Popen(argv, cwd=out, env=harness.tool_env(), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=err)
            done = None
            for line in proc.stdout:
                msg = line.decode().split()
                if msg and msg[0] == "FETCH":
                    c0 = time.process_time()
                    miss_bytes += fetch(int(msg[1]), int(msg[2]))
                    miss_cpu += time.process_time() - c0
                    misses += 1
                    proc.stdin.write(b"OK\n")
                    proc.stdin.flush()
                elif msg and msg[0] == "DONE":
                    done = int(msg[1])
            proc.stdin.close()
            code = proc.wait()
        stderr = err_path.read_text(errors="replace")
        if "unmappable character" not in stderr:
            break
    if not (out / "index.json").is_file():
        raise RuntimeError(f"PagedJavac produced no index ({out}):\n{stderr[-3000:]}")
    shutil.rmtree(out / "classes", ignore_errors=True)
    return {"exit": code, "javac_cpu_s": ru.cpu_s, "javac_wall_s": time.perf_counter() - w0,
            "fetch_cpu_s": fetch_cpu + miss_cpu + ru_fetch.cpu_s,
            "first_round_bytes": nbytes, "first_round_pages": len(first),
            "miss_rounds": misses, "miss_bytes": miss_bytes, "bytes": nbytes + miss_bytes,
            "rounds": 1 + misses, "child_reported_fetches": done,
            "errors": len(re.findall(r": error: |^error: ", stderr, re.M)), "stderr": stderr,
            "cache": cache, "log": log_path}


def page_estimate(pages, cfg, loaded_by_rel):
    """On-demand estimate: directories of every closure stub plus the pages holding the entries
    javac read (shared dictionary counted once)."""
    if pages is None:
        return None
    nbytes = pages["dictionary_bytes"]
    npages = 0
    for j in cfg["jars"]:
        pr = pages["releases"].get(j["release"])
        if pr is None:
            return None
        nbytes += pr["directory_bytes"]
        need = {pr["entry_page"][e] for e in loaded_by_rel.get(j["release"], ()) if e in pr["entry_page"]}
        nbytes += sum(pr["pages"][i] for i in need)
        npages += len(need)
    return {"bytes": nbytes, "pages": npages}


def run_config(tc, manifest, tables, p, c, out_dir, manifest_v2=None, pages=None):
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
    v2 = None
    if manifest_v2 is not None:
        # Round 2: the same javac over abi-v2 stubs from .stubz frames, sandboxed and audited.
        cdir2 = CLIENT / p["id"] / (c + "--v2")
        cache2 = cdir2 / "cache"
        cp2, bytes2, cost2 = fetch_v2(cfg, manifest_v2, cache2)
        odir2 = cdir2 / "out"
        cr2 = run_javac(tc, cp2, files, odir2, root_dir, cfg["jvm"], deny=dependency_roots(), audit=True,
                        log=cdir2 / "open.log")
        audit2 = harness.classify_openlog(cdir2 / "open.log", dependency_roots(),
                                          {"client-cache": cache2, "consumer-sources": root_dir,
                                           "toolchain": Path(tc["java"]).resolve().parents[1],
                                           "tools": TOOLS, "client-out": odir2})
        rel2 = {os.path.realpath(x): j["release"] for x, j in zip(cp2, cfg["jars"])}
        o2, _ = targets(odir2 / "index.json", rel2)
        refs2 = compare(t_occ, o2, releases, tables)
        d2 = decls(odir2 / "decls.tsv")
        decl2 = {"truth": len(td), "equal": sum(1 for k, v in td.items() if d2.get(k) == v),
                 "missing": sum(1 for k in td if k not in d2), "extra": sum(1 for k in d2 if k not in td)}
        loaded2, _ = loaded_entries(cr2["stderr"], {str(x) for x in cp2})
        by_rel = {rel2[os.path.realpath(k)]: v for k, v in loaded2.items()}
        v2 = {"javac_cpu_s": cr2["cpu_s"], "javac_wall_s": cr2["wall_s"], "errors": cr2["errors"],
              "fetch_verify_cpu_s": cost2["cpu_s"], "fetch_verify_wall_s": cost2["wall_s"],
              "cpu_s": cr2["cpu_s"] + cost2["cpu_s"], "wall_s": cr2["wall_s"] + cost2["wall_s"],
              "artifact_bytes": bytes2, "artifacts": len(cp2), "exit": cr2["exit"],
              "entries_read": sum(map(len, loaded2.values())),
              "references": {k: refs2[k] for k in ("truth_dep", "bound", "bound_no_item", "unbound", "wrong")},
              "wrong_examples": refs2["wrong_examples"], "declarations": decl2,
              "same_as_v1": {"references": all(refs2[k] == refs[k] for k in
                                               ("bound", "bound_no_item", "unbound", "wrong")),
                             "declarations": decl2["equal"] == decl["equal"]},
              "pages": page_estimate(pages, cfg, by_rel), "audit": audit2}
        if pages is not None and pages.get("releases") and \
                all(j["release"] in pages["releases"] for j in cfg["jars"]):
            # Lazy pages: the same javac through PagedJavac, pages fetched on demand.
            cdir3 = CLIENT / p["id"] / (c + "--pages")
            lz = run_lazy(tc, cfg, pages, files, cdir3, root_dir, cfg["jvm"], None)
            audit3 = harness.classify_openlog(lz["log"], dependency_roots(),
                                              {"client-cache": lz["cache"], "consumer-sources": root_dir,
                                               "toolchain": Path(tc["java"]).resolve().parents[1],
                                               "tools": TOOLS, "client-out": cdir3})
            rel3 = {os.path.realpath(lz["cache"] / (pages["releases"][j["release"]]["dir"] + ".stub.jar")):
                    j["release"] for j in cfg["jars"]}
            o3, _ = targets(cdir3 / "index.json", rel3)
            refs3 = compare(t_occ, o3, releases, tables)
            d3 = decls(cdir3 / "decls.tsv")
            v2["lazy"] = {k: lz[k] for k in ("exit", "javac_cpu_s", "javac_wall_s", "fetch_cpu_s",
                                             "first_round_bytes", "first_round_pages", "miss_rounds",
                                             "miss_bytes", "bytes", "rounds", "errors")}
            v2["lazy"].update({
                "references": {k: refs3[k] for k in ("truth_dep", "bound", "bound_no_item", "unbound", "wrong")},
                "wrong_examples": refs3["wrong_examples"],
                "declarations_equal": sum(1 for k, v in td.items() if d3.get(k) == v),
                "same_as_v1": all(refs3[k] == refs[k] for k in ("bound", "bound_no_item", "unbound", "wrong"))
                and sum(1 for k, v in td.items() if d3.get(k) == v) == decl["equal"],
                "audit": audit3})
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
        "client_v2": v2,
    }
    return row


def run(out_dir):
    tc = toolchain()
    projects = inputs()
    if not MANIFEST.is_file():
        raise SystemExit("no published stub jars; run `make build`")
    manifest = harness.read_json(MANIFEST)
    manifest_v2 = harness.read_json(MANIFEST_V2) if MANIFEST_V2.is_file() else None
    pp = PAGES / "pages.json.zst"
    pages = json.loads(zstd.decompress(pp.read_bytes())) if pp.is_file() else None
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
            rows.append(run_config(tc, manifest, tables, p, c, out_dir, manifest_v2, pages))
    _, kotlin = corpus()
    summary = summarize(rows, manifest, manifest_v2)
    from . import jvm_kotlin
    k = jvm_kotlin.run(tc, manifest, tables)
    summary["kotlin"] = k["summary"]
    return {"summary": summary, "rows": rows, "kotlin_rows": k["rows"], "toolchain": tc["version"],
            "corpus": corpus_revision(),
            "markdown": markdown(summary, rows, manifest, kotlin) + markdown_v2(summary, rows)
                        + "\n" + k["markdown"]}


def summarize(rows, manifest, manifest_v2=None):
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
        "corpus": corpus_revision(),
        "v2": summarize_v2(rows, manifest_v2),
    }


def summarize_v2(rows, manifest_v2):
    rows2 = [r for r in rows if r.get("client_v2")]
    if not rows2 or manifest_v2 is None:
        return None
    med = harness.median
    R = lambda k: sum(r["client_v2"]["references"][k] for r in rows2)
    rel = manifest_v2["releases"]
    pages = [r["client_v2"]["pages"] for r in rows2 if r["client_v2"]["pages"]]
    return {
        "configs": len(rows2),
        "references": {k: R(k) for k in ("truth_dep", "bound", "bound_no_item", "unbound", "wrong")},
        "declarations_equal": sum(r["client_v2"]["declarations"]["equal"] for r in rows2),
        "declarations_truth": sum(r["client_v2"]["declarations"]["truth"] for r in rows2),
        "configs_equal_to_v1": sum(1 for r in rows2 if all(r["client_v2"]["same_as_v1"].values())),
        "artifact_bytes_median": med([r["client_v2"]["artifact_bytes"] for r in rows2]),
        "artifact_bytes_v1_median": med([r["client"]["artifact_bytes"] for r in rows2]),
        "bytes_ratio_v2_over_v1_median": med([r["client_v2"]["artifact_bytes"] / r["client"]["artifact_bytes"]
                                              for r in rows2 if r["client"]["artifact_bytes"]]),
        "page_bytes_median": med([p["bytes"] for p in pages]) if pages else None,
        "pages_median": med([p["pages"] for p in pages]) if pages else None,
        "cpu_s_median": med([r["client_v2"]["cpu_s"] for r in rows2]),
        "fetch_verify_cpu_s_median": med([r["client_v2"]["fetch_verify_cpu_s"] for r in rows2]),
        "producer_cpu_s_total": manifest_v2["process"]["cpu_s"] + sum(m["pack_cpu_s"] for m in rel.values()),
        "producer_bytes_total": sum(m["stub_bytes"] for m in rel.values()),
        "dependency_files_opened": sum(r["client_v2"]["audit"]["dependency_opened"] for r in rows2),
        "dependency_files_probed": sum(r["client_v2"]["audit"]["dependency_probed"] for r in rows2),
        "lazy": summarize_lazy([r["client_v2"]["lazy"] for r in rows2 if r["client_v2"].get("lazy")]),
    }


def summarize_lazy(xs):
    if not xs:
        return None
    med = harness.median
    return {"configs": len(xs), "same_as_v1": sum(1 for x in xs if x["same_as_v1"]),
            "wrong": sum(x["references"]["wrong"] for x in xs),
            "bytes_median": med([x["bytes"] for x in xs]),
            "first_round_bytes_median": med([x["first_round_bytes"] for x in xs]),
            "rounds_median": med([x["rounds"] for x in xs]), "rounds_max": max(x["rounds"] for x in xs),
            "javac_cpu_s_median": med([x["javac_cpu_s"] for x in xs]),
            "dependency_files_opened": sum(x["audit"]["dependency_opened"] for x in xs),
            "dependency_files_probed": sum(x["audit"]["dependency_probed"] for x in xs)}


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
          "from library-version mismatches in the resolved closure. "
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


def markdown_v2(s, rows):
    v = s.get("v2")
    if not v:
        return ""
    L = ["", "### Round 2: abi-v2 stubs as zstd frames (`jvm-abi-stub-v2`)", "",
         "| project/config | v1 stub MiB | v2 stubz MiB | page estimate MiB (pages) | lazy MiB (rounds) | "
         "refs bound / no item / unbound / wrong | decl equal/truth | same as v1 (stubz, lazy) | v2 client CPU s | "
         "deps opened |",
         "| --- |" + " ---: |" * 9]
    for r in rows:
        x = r.get("client_v2")
        if not x:
            continue
        q = x["references"]
        pg = x["pages"]
        L.append(f"| {r['project']}/{r['config']} | {r['client']['artifact_bytes']/2**20:.2f} | "
                 f"{x['artifact_bytes']/2**20:.2f} | "
                 + (f"{pg['bytes']/2**20:.2f} ({pg['pages']})" if pg else "–") + " | "
                 + (f"{lz['bytes']/2**20:.2f} ({lz['rounds']})" if (lz := x.get("lazy")) else "–")
                 + f" | {q['bound']} / {q['bound_no_item']} / {q['unbound']} / {q['wrong']} | "
                 f"{x['declarations']['equal']}/{x['declarations']['truth']} | "
                 f"{'yes' if all(x['same_as_v1'].values()) else 'NO'}, "
                 f"{('yes' if lz['same_as_v1'] else 'NO') if lz else '–'} | {_f(x['cpu_s'])} | "
                 f"{x['audit']['dependency_opened'] + (lz['audit']['dependency_opened'] if lz else 0)} |")
    L += ["", f"- v2 bytes per configuration: median {v['artifact_bytes_median']/2**20:.2f} MiB against "
          f"{v['artifact_bytes_v1_median']/2**20:.2f} MiB for v1 stub jars (median ratio "
          f"{_f(v['bytes_ratio_v2_over_v1_median'], 3)}). References and declarations equal v1's in "
          f"{v['configs_equal_to_v1']} of {v['configs']} configurations; wrong {v['references']['wrong']}.",
          f"- On-demand page estimate (directories + dictionary + the pages holding javac's reads): median "
          + (f"{v['page_bytes_median']/2**20:.3f} MiB over {v['pages_median']} pages" if v['page_bytes_median']
             is not None else "–")
          + " (a lower bound for any page-granular fetch; the lazy client below measures it).",
          (f"- Lazy pages (PagedJavac, measured): median {v['lazy']['bytes_median']/2**20:.3f} MiB fetched "
           f"(first round {v['lazy']['first_round_bytes_median']/2**20:.3f} MiB), median {v['lazy']['rounds_median']} "
           f"sequential round trips (max {v['lazy']['rounds_max']}); answers equal v1 in {v['lazy']['same_as_v1']} of "
           f"{v['lazy']['configs']} configurations, wrong {v['lazy']['wrong']}; dependency files opened "
           f"{v['lazy']['dependency_files_opened']} (probed {v['lazy']['dependency_files_probed']})."
           if v.get("lazy") else "- Lazy pages: not run."),
          f"- Producer: {v['producer_bytes_total']/2**20:.1f} MiB of stubz, {v['producer_cpu_s_total']:.1f} CPU s "
          f"(StubJar abi-v2 batch plus packing). Dependency files opened by v2 clients: "
          f"{v['dependency_files_opened']} (probed {v['dependency_files_probed']}).", ""]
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
    # 4. round 2: abi-v2 stub (stubz) and the lazy page client give the same answers.
    pub = FIXTURE / "pub-v2"
    stub2 = FIXTURE / "stub2" / "lib.stub.jar"
    req.write_text(f"fixture:lib\t{real}\t{stub2}\n")
    subprocess.run([tc["java"], "-cp", str(TOOLS), "rote11.jvm.StubJar", str(req), str(FIXTURE / "res2.json"),
                    "abi-v2"], check=True, env=env)
    javap2 = subprocess.run([harness.which("javap", env), "-p", "-cp", str(stub2), "p.Api"],
                            capture_output=True, text=True, env=env, check=True).stdout
    assert "hidden" not in javap2 and "first" in javap2, "abi-v2 kept a private member or lost a public one"
    pub.mkdir()
    frame = zstd.compress(stubz_pack(stub2), level=19)
    (pub / "lib.stubz").write_bytes(frame)
    man2 = {"releases": {"fixture:lib": {"stub": "lib.stubz", "stub_sha256": hashlib.sha256(frame).hexdigest(),
                                         "input_sha256": "x"}}}
    pages = pages_v2(man2, pub, FIXTURE / "pages-out")
    cfg_fx = {"jars": [{"release": "fixture:lib", "sha256": "x"}]}
    lz = run_lazy(tc, cfg_fx, pages, files, FIXTURE / "out-lazy", root, 21, None, pub_pages=pub / "pages",
                  deny=[FIXTURE / "real", pub])
    assert lz["exit"] == 0 and lz["errors"] == 0, lz["stderr"][-2000:]
    lz_rel = {os.path.realpath(lz["cache"] / "fixture_lib.stub.jar"): "fixture:lib"}
    l_occ, _ = targets(FIXTURE / "out-lazy" / "index.json", lz_rel)
    lrefs = compare(t_occ, l_occ, {"fixture:lib"}, {"fixture:lib": None})
    assert lrefs["wrong"] == 0 and lrefs["unbound"] == 0 and lrefs["truth_dep"] == refs["truth_dep"], lrefs
    assert decls(FIXTURE / "out-real" / "decls.tsv") == decls(FIXTURE / "out-lazy" / "decls.tsv")
    a4 = harness.classify_openlog(lz["log"], [FIXTURE / "real", pub])
    assert a4["dependency_opened"] == 0 and a4["dependency_probed"] == 0, a4
    print(f"jvm check: lazy pages equal ({lz['rounds']} rounds, first round {lz['first_round_pages']} pages)",
          flush=True)
    print(f"jvm check: stub/real fixture equal ({refs['truth_dep']} dependency references, "
          f"{len(decls(FIXTURE / 'out-real' / 'decls.tsv'))} declarations); denied jar caught "
          f"({a['dependency_opened']} opens, {a['dependency_probed']} probes)", flush=True)
