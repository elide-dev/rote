"""JVM, Kotlin consumers: the consumer's own Kotlin sources indexed against producer ABI stub jars.

Same route as rote11i/jvm.py, with kotlinc in place of javac:
  producer  (build) the ABI stub jars of jvm.py also cover the Kotlin consumers'
            closures (they keep @kotlin.Metadata and META-INF/*.kotlin_module,
            which is what kotlinc reads from a jar); interface tables are 00's
            producer shards, now with Kotlin-level declarations and JVM names.
  truth     (run) the pinned kotlinc (K2, 00's `kotlin_compiler` pins) with 00's
            RoteKotlinIndex plugin over the consumer's own sources (Kotlin and
            any Java) and its real resolved classpath.
  client    (run) the same command over the same sources with only the stub
            jars on the classpath, copied into a client cache and sha256-verified,
            sandboxed with every dependency location unreadable and audited.
kotlinc stops after analysis (the plugin exits before lowering), so inline
function bodies, which stubs strip, are never needed. The compiler jars and
the plugin are the client's analyzer toolchain: copied at build time from 00's
build, verified against 00's sha256 pins (the plugin against the sha256 this
build recorded), and read from interface/build/jvm/tools.

A Kotlin Multiplatform consumer resolved by Maven has its KMP *root* jar as its
own unit: klib metadata for every target, no class files, and a closure of
other KMP root jars. It is not a JVM compilation unit, as in 00
(`kotlin-metadata-root`); such configurations are reported, not indexed.
"""

import json
import os
import shutil
import tomllib
import zipfile
from pathlib import Path

from . import harness, jvm

KTOOLS = jvm.B / "tools" / "kotlinc"
KINDEX = KTOOLS / "kindex.jar"
J00_KOTLINC = jvm.J00_BUILD / "tools" / "kotlinc"
J00_KINDEX = jvm.J00_BUILD / "tools" / "kindex.jar"
KOTLINC_MAIN = "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler"
KTRUTH = jvm.TRUTH / "kotlin"
KCLIENT = jvm.CLIENT / "kotlin"
KCONSUMER = jvm.CONSUMER / "kotlin"
KFIXTURE = jvm.B / "kfixture"


def evaluation():
    return tomllib.loads((jvm.J00 / "config" / "evaluation-v1.toml").read_text())["baseline"]


def compiler_jars():
    return [KTOOLS / d["path"].rsplit("/", 1)[1] for d in evaluation()["kotlin_compiler"]]


def build_tools():
    """Copy 00's pinned kotlinc jars (sha256-verified) and its RoteKotlinIndex plugin."""
    if not J00_KINDEX.is_file():
        raise SystemExit(f"00's Kotlin indexer is not built; run: {jvm.paths.MAKE_00['jvm']}")
    KTOOLS.mkdir(parents=True, exist_ok=True)
    for d, dst in zip(evaluation()["kotlin_compiler"], compiler_jars()):
        src = J00_KOTLINC / dst.name
        if not src.is_file() or jvm.sha256_file(src) != d["sha256"]:
            raise SystemExit(f"00's kotlinc jar missing or not the pinned bytes: {src}")
        shutil.copyfile(src, dst)
    shutil.copyfile(J00_KINDEX, KINDEX)
    ident = {"kindex_sha256": jvm.sha256_file(KINDEX),
             "compiler": [d["sha256"] for d in evaluation()["kotlin_compiler"]]}
    harness.write_json(KTOOLS / "identity.json", ident)
    return ident


# ------------------------------------------------------------------ corpus

def own_component(project, res):
    """The consumer's own unit: the private component that has a jar and a sources jar."""
    comps = res["components"]
    private = set(project["private"])
    cands = [(cid, c) for cid, c in sorted(comps.items())
             if f"{c['group']}:{c['module']}" in private and c["artifacts"] and c["sources"]]
    if not cands:
        return None, None
    # Gradle: the KMP root has no artifacts; its -jvm component carries the code.
    cid, c = cands[0]
    return cid, c


def class_entries(path):
    with zipfile.ZipFile(path) as z:
        return sum(1 for n in z.namelist() if n.endswith(".class"))


def load_config(project, config):
    cfg = jvm.load_config(project, config)
    cid, own = own_component(project, cfg["resolution"])
    cfg["own_id"], cfg["own"] = cid, own
    cfg["own_class_entries"] = class_entries(own["artifacts"][0]["file"]) if own else 0
    return cfg


def releases():
    """Closure jars of every Kotlin consumer configuration, for the producer's stub batch."""
    _, kotlin = jvm.corpus()
    out, shards = {}, {}
    for p in kotlin:
        for c in p["configs"]:
            cfg = load_config(p, c)
            for j in cfg["jars"]:
                if not j["admitted"]:
                    raise SystemExit(f"refused artifact in closure: {j['release']}")
                out[j["release"]] = j
                shards[j["release"]] = j["shard"]
    return out, shards


def unpack_own(src):
    """The consumer's own sources (Kotlin and Java files), unpacked once per sources-jar digest."""
    dest = KCONSUMER / src["sha256"]
    if not (dest / ".complete").is_file():
        if dest.exists():
            shutil.rmtree(dest)
        with zipfile.ZipFile(src["file"]) as z:
            for info in z.infolist():
                n = info.filename
                if info.is_dir() or n.startswith("/") or ".." in n.split("/") or "\\" in n:
                    continue
                if not n.endswith((".kt", ".java")) or n.startswith("META-INF/"):
                    continue
                t = dest / n
                t.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as s, open(t, "wb") as o:
                    shutil.copyfileobj(s, o)
        (dest / ".complete").write_text("")
    kt = sorted(str(p) for p in dest.rglob("*.kt"))
    java = sorted(str(p) for p in dest.rglob("*.java") if p.name != "module-info.java")
    return dest, kt, java


# ------------------------------------------------------------------ kotlinc

def fragments(src, kt):
    """00's rule (extract.kotlin_fragments): KMP source sets from the sources jar's layout."""
    tops = sorted({os.path.relpath(f, src).split(os.sep)[0] for f in kt if os.sep in os.path.relpath(f, src)})
    if not any(t.endswith("Main") or t.startswith("common") for t in tops):
        return None
    leaf = "jvmMain" if "jvmMain" in tops else None
    root = "commonMain" if "commonMain" in tops else None
    refines = []
    for t in tops:
        if t == leaf:
            refines += [(t, o) for o in tops if o != t]
        elif root and t != root:
            refines.append((t, root))
    return {"fragments": tops, "refines": refines}


def _quote(a):
    return '"' + a.replace("\\", "\\\\").replace('"', '\\"') + '"' if any(c in a for c in ' "\'\\') else a


def kotlinc_cmd(tc, cp, src, kt, java, out, release):
    """00's extract.kotlinc_cmd, with this harness's tool copies."""
    ev = evaluation()
    java_home = str(Path(tc["java"]).resolve().parents[1])
    target = "1.8" if release == 8 else str(release)
    (out / "kt-files.txt").write_text("\n".join(kt + java) + "\n")
    (out / "kt-cp.txt").write_text("\n".join(map(str, cp)) + "\n")
    flags = ["-Xplugin=" + str(KINDEX), "-Xuse-fir-lt=false", "-no-stdlib", "-no-reflect",
             "-jdk-home", java_home, "-Xjdk-release=" + target, "-jvm-target", target, "-nowarn",
             "-Xallow-kotlin-package", "-Xskip-prerelease-check", "-Xsuppress-version-warnings",
             "-Xexpect-actual-classes", "-Xmulti-platform", "-cp", ":".join(map(str, cp)),
             "-d", str(out / "kclasses")]
    frag = fragments(src, kt)
    if frag:
        by = {f: [] for f in frag["fragments"]}
        for f in kt:
            top = os.path.relpath(f, src).split(os.sep)[0]
            if top in by:
                by[top].append(f)
        flags.append("-Xfragments=" + ",".join(frag["fragments"]))
        flags.append("-Xfragment-sources=" + ",".join(f"{t}:{f}" for t in frag["fragments"] for f in by[t]))
        if frag["refines"]:
            flags.append("-Xfragment-refines=" + ",".join(f"{a}:{b}" for a, b in frag["refines"]))
    (out / "kt-args.txt").write_text("\n".join(_quote(a) for a in flags) + "\n")
    props = [f"-Drote.kindex.out={out / 'kindex.json'}", f"-Drote.kindex.root={src}",
             f"-Drote.kindex.cp={out / 'kt-cp.txt'}"]
    return [tc["java"], *ev["jvm_flags"], *ev["kotlin_jvm_flags"], *props, "-cp",
            ":".join(map(str, compiler_jars())), KOTLINC_MAIN, f"@{out / 'kt-args.txt'}", f"@{out / 'kt-files.txt'}"]


def run_kotlinc(tc, cp, src, kt, java, out, release, **kw):
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    r = harness.measured(kotlinc_cmd(tc, cp, src, kt, java, out, release), cwd=out, **kw)
    text = r["stderr"] + r["stdout"]
    r["errors"] = sum(1 for line in text.splitlines() if ": error: " in line or line.startswith(("e: ", "error: ")))
    shutil.rmtree(out / "kclasses", ignore_errors=True)
    (out / "kotlinc.log").write_text(r["stderr"][-200000:])
    if not (out / "kindex.json").is_file():
        raise RuntimeError(f"kotlinc produced no index ({out}):\n{r['stderr'][-3000:]}")
    return r


def own_decls(index_json):
    """The consumer's own Kotlin declarations: key -> span, KDoc, deprecation (RoteKotlinIndex `docs`)."""
    docs = harness.read_json(index_json).get("docs") or {}
    return {k: json.dumps(v, sort_keys=True) for k, v in docs.items()}


# ------------------------------------------------------------------ run

def dependency_roots():
    return jvm.dependency_roots() + [KTRUTH]


def run_config(tc, manifest, tables, p, c):
    cfg = load_config(p, c)
    row = {"project": p["id"], "config": c, "jvm": cfg["jvm"], "language": "kotlin",
           "own_unit": cfg["own_id"], "closure_jars": len(cfg["jars"])}
    if cfg["own"] is None or cfg["own_class_entries"] == 0:
        row["status"] = "not a JVM compilation unit (Kotlin Multiplatform root jar: klib metadata, no class files)"
        return row
    root_dir, kt, java = unpack_own(cfg["own"]["sources"])
    real_cp = [j["file"] for j in cfg["jars"]]
    jar_release_truth = {os.path.realpath(j["file"]): j["release"] for j in cfg["jars"]}
    releases_ = {j["release"] for j in cfg["jars"]}
    tdir = KTRUTH / p["id"] / c
    tr = run_kotlinc(tc, real_cp, root_dir, kt, java, tdir, cfg["jvm"])
    cdir = KCLIENT / p["id"] / c
    cache = cdir / "cache"
    stub_cp, stub_bytes, fetch_cost = jvm.fetch(cfg, manifest, cache)
    odir = cdir / "out"
    cr = run_kotlinc(tc, stub_cp, root_dir, kt, java, odir, cfg["jvm"], deny=dependency_roots(), audit=True,
                     log=cdir / "open.log")
    audit = harness.classify_openlog(cdir / "open.log", dependency_roots(),
                                     {"client-cache": cache, "consumer-sources": root_dir,
                                      "toolchain": Path(tc["java"]).resolve().parents[1],
                                      "tools": KTOOLS, "client-out": odir})
    jar_release_client = {os.path.realpath(x): j["release"] for x, j in zip(stub_cp, cfg["jars"])}
    t_occ, _ = jvm.targets(tdir / "kindex.json", jar_release_truth)
    c_occ, _ = jvm.targets(odir / "kindex.json", jar_release_client)
    refs = jvm.compare(t_occ, c_occ, releases_, tables)
    td, cd = own_decls(tdir / "kindex.json"), own_decls(odir / "kindex.json")
    decl = {"truth": len(td), "client": len(cd), "equal": sum(1 for k, v in td.items() if cd.get(k) == v),
            "missing": sum(1 for k in td if k not in cd), "extra": sum(1 for k in cd if k not in td)}
    decl["differ"] = decl["truth"] - decl["equal"] - decl["missing"]
    units = [u for u in cfg["units"] if (u.get("package") or {}).get("kind") == "registry"]
    dep = {"classfacts_cpu_s": sum(u.get("classfacts_cpu_s") or 0 for u in units),
           "doclet_cpu_s": sum(u.get("doclet_cpu_s") or 0 for u in units),
           "refs_cpu_s": sum(u.get("refs_cpu_s") or 0 for u in units), "units": len(units)}
    ctx = cfg["context"] or {}
    unresolved_truth = sorted({t[1] for v in t_occ.values() for t in v if t[0] == "unresolved"})
    row.update({
        "status": "indexed", "own_files": len(kt) + len(java), "own_kotlin_files": len(kt),
        "own_java_files": len(java),
        "declarations": decl, "references": refs,
        "truth_occurrences": sum(map(len, t_occ.values())),
        "client_occurrences": sum(map(len, c_occ.values())),
        "unresolved_names_truth": len(unresolved_truth),
        "truth": {"cpu_s": tr["cpu_s"], "wall_s": tr["wall_s"], "errors": tr["errors"], "exit": tr["exit"]},
        "client": {"kotlinc_cpu_s": cr["cpu_s"], "kotlinc_wall_s": cr["wall_s"], "errors": cr["errors"],
                   "fetch_verify_cpu_s": fetch_cost["cpu_s"], "fetch_verify_wall_s": fetch_cost["wall_s"],
                   "cpu_s": cr["cpu_s"] + fetch_cost["cpu_s"], "wall_s": cr["wall_s"] + fetch_cost["wall_s"],
                   "artifact_bytes": stub_bytes, "artifacts": len(stub_cp), "exit": cr["exit"],
                   "entries_read": None},
        "real_jars": {"bytes": sum(os.path.getsize(x) for x in real_cp)},
        "baseline": {"own_kotlinc_cpu_s": tr["cpu_s"], "own_kotlinc_wall_s": tr["wall_s"],
                     "jar_index_proxy_cpu_s": dep["classfacts_cpu_s"],
                     "dependency_extraction_cpu_s": dep["classfacts_cpu_s"] + dep["doclet_cpu_s"] + dep["refs_cpu_s"],
                     "dependency_units": dep["units"],
                     "resolution_cpu_s": (ctx.get("user_s") or 0) + (ctx.get("sys_s") or 0),
                     "cpu_s": tr["cpu_s"] + dep["classfacts_cpu_s"], "wall_s": tr["wall_s"]},
        "audit": audit,
    })
    return row


def run(tc, manifest, tables):
    build_tools_present()
    _, kotlin = jvm.corpus()
    rows = []
    for p in kotlin:
        for c in p["configs"]:
            print(f"jvm (kotlin) {p['id']}/{c}", flush=True)
            rows.append(run_config(tc, manifest, tables, p, c))
    return {"rows": rows, "summary": summarize(rows), "markdown": markdown(rows)}


def build_tools_present():
    if not KINDEX.is_file() or any(not j.is_file() for j in compiler_jars()):
        raise SystemExit("Kotlin tools not copied; run `make build`")


def summarize(rows):
    ix = [r for r in rows if r.get("status") == "indexed"]
    R = lambda k: sum(r["references"][k] for r in ix)  # noqa: E731
    D = lambda k: sum(r["declarations"][k] for r in ix)  # noqa: E731
    med = harness.median
    truth_dep = R("truth_dep")
    return {
        "route": "kotlinc (K2) over producer ABI stub jars; stock compiler plus 00's RoteKotlinIndex plugin",
        "configs": len(rows), "indexed": len(ix),
        "not_indexed": {f"{r['project']}/{r['config']}": r["status"] for r in rows if r.get("status") != "indexed"},
        "declarations": {"truth": D("truth"), "equal": D("equal"), "missing": D("missing"), "extra": D("extra")},
        "references": {"truth_dep": truth_dep, "bound": R("bound"), "bound_no_item": R("bound_no_item"),
                       "unbound": R("unbound"), "wrong": R("wrong"),
                       "bound_fraction": R("bound") / truth_dep if truth_dep else None},
        "client": {"cpu_s_median": med([r["client"]["cpu_s"] for r in ix]),
                   "wall_s_median": med([r["client"]["wall_s"] for r in ix]),
                   "artifact_bytes_median": med([r["client"]["artifact_bytes"] for r in ix])},
        "baseline": {"cpu_s_median": med([r["baseline"]["cpu_s"] for r in ix]),
                     "wall_s_median": med([r["baseline"]["wall_s"] for r in ix])},
        "dependency_files_opened": sum(r["audit"]["dependency_opened"] for r in ix),
        "dependency_files_probed": sum(r["audit"]["dependency_probed"] for r in ix),
    }


def markdown(rows):
    s = summarize(rows)
    L = ["### JVM, Kotlin consumers", "",
         "**Route.** The same producer stub jars; the client runs the pinned `kotlinc` 2.4.21 (K2) with 00's "
         "`RoteKotlinIndex` plugin over the consumer's own sources (Kotlin Multiplatform source sets from the "
         "sources jar's layout) with only the verified stubs on the classpath, sandboxed and audited. Ground "
         "truth is the same command over the real closure jars. kotlinc stops after analysis, so the stubs' "
         "missing method bodies (inline functions included) are never read.", "",
         "| project/config | status | own files (kt/java) | truth dep refs | bound | no item | unbound | wrong | "
         "decl equal/truth | client CPU s | truth kotlinc CPU s | errors truth/client | stub MiB | deps opened |",
         "| --- | --- |" + " ---: |" * 12]
    for r in rows:
        if r.get("status") != "indexed":
            L.append(f"| {r['project']}/{r['config']} | {r['status']} |" + " – |" * 12)
            continue
        x, c = r["references"], r["client"]
        L.append(f"| {r['project']}/{r['config']} | indexed | {r['own_kotlin_files']}/{r['own_java_files']} | "
                 f"{x['truth_dep']} | {x['bound']} | {x['bound_no_item']} | {x['unbound']} | {x['wrong']} | "
                 f"{r['declarations']['equal']}/{r['declarations']['truth']} | {jvm._f(c['cpu_s'])} | "
                 f"{jvm._f(r['truth']['cpu_s'])} | {r['truth']['errors']}/{c['errors']} | "
                 f"{c['artifact_bytes'] / 2**20:.2f} | {r['audit']['dependency_opened']} |")
    kinds, causes = {}, {}
    for r in rows:
        if r.get("status") != "indexed":
            continue
        for k, v in r["references"]["by_kind"].items():
            agg = kinds.setdefault(k, {})
            for a, b in v.items():
                agg[a] = agg.get(a, 0) + b
        for k, v in r["references"]["no_item_causes"].items():
            causes[k] = causes.get(k, 0) + v
    L += ["", "Kotlin consumers' references into dependencies by target kind:", "",
          "| kind | truth | bound | no item | unbound | wrong |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]["truth_dep"]):
        L.append(f"| {k} | {v['truth_dep']} | {v['bound']} | {v['bound_no_item']} | {v['unbound']} | {v['wrong']} |")
    L += ["", "No-item causes: " + (", ".join(f"{k} {v}" for k, v in sorted(causes.items(), key=lambda kv: -kv[1]))
                                    or "none") + ".", "",
          f"Totals: {s['references']['bound']} of {s['references']['truth_dep']} bound "
          f"({jvm._f(s['references']['bound_fraction'], 3)}), {s['references']['bound_no_item']} equal with no "
          f"table item, {s['references']['unbound']} unbound, **{s['references']['wrong']} wrong**; own "
          f"declarations {s['declarations']['equal']} of {s['declarations']['truth']} equal; client CPU median "
          f"{jvm._f(s['client']['cpu_s_median'])} s against baseline {jvm._f(s['baseline']['cpu_s_median'])} s; "
          f"dependency files opened {s['dependency_files_opened']}, probed {s['dependency_files_probed']}. "
          "kotlinc maps whole jars, so entries read per jar (javac's `-verbose`) are unmeasured for Kotlin.", ""]
    return "\n".join(L)


# ------------------------------------------------------------------ check

KFIX_LIB = {
    "commonMain/p/Api.kt": """package p

/** An API. */
open class Api<T>(val value: T) {
    open fun first(xs: List<T>): T = xs[0]
    inline fun <R> map(f: (T) -> R): R = f(value)
    companion object { const val LIMIT = 42; fun <U> id(u: U): U = u }
    enum class Mode { A, B }
}

fun String.shout(): String = uppercase()
typealias Names = List<String>
expect fun platform(): String
""",
    "jvmMain/p/Platform.kt": """package p

actual fun platform(): String = "jvm"
""",
}
KFIX_USE = {
    "use/q/Use.kt": """package q

import p.Api
import p.Names
import p.platform
import p.shout

class Use(v: String) : Api<String>(v) {
    fun run(xs: Names): String {
        val a = Api(xs.first())
        val m = a.map { it.length } + Api.LIMIT + Api.id(1)
        return a.first(xs).shout() + m + Api.Mode.A.name + platform()
    }
}
""",
}


def check(tc):
    """A Kotlin library jar and its stub give the same references and declarations; a denied jar is caught."""
    build_tools()
    if KFIXTURE.exists():
        shutil.rmtree(KFIXTURE)
    for name, text in {**KFIX_LIB, **KFIX_USE}.items():
        f = KFIXTURE / "src" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    env = harness.tool_env()
    stdlib = next(str(j) for j in compiler_jars() if j.name.startswith("kotlin-stdlib-"))
    lib_src = KFIXTURE / "src"
    lkt = sorted(str(p) for p in lib_src.rglob("*.kt") if "use" not in p.relative_to(lib_src).parts)
    lib_out = KFIXTURE / "lib-build"
    lib_out.mkdir()
    # The fixture library is compiled to class files: the same command without the plugin.
    classes = KFIXTURE / "lib-classes"
    cmd = kotlinc_cmd(tc, [stdlib], lib_src, lkt, [], lib_out, 21)
    args = (lib_out / "kt-args.txt").read_text().replace(f"-Xplugin={KINDEX}\n", "").replace(
        str(lib_out / "kclasses"), str(classes))
    (lib_out / "kt-args.txt").write_text(args)
    r = harness.measured(cmd, cwd=lib_out, env=env)
    assert r["exit"] == 0, r["stderr"][-3000:]
    real = KFIXTURE / "real" / "lib.jar"
    real.parent.mkdir()
    with zipfile.ZipFile(real, "w") as z:
        for f in sorted(classes.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(classes).as_posix())
    stub = KFIXTURE / "stub" / "lib.stub.jar"
    req = KFIXTURE / "req.tsv"
    req.write_text(f"fixture:klib\t{real}\t{stub}\n")
    harness.run_measured([tc["java"], "-cp", str(jvm.TOOLS), "rote11.jvm.StubJar", str(req),
                          str(KFIXTURE / "res.json")], env=env)
    assert stub.is_file()
    with zipfile.ZipFile(stub) as z:
        assert any(n.endswith(".kotlin_module") for n in z.namelist()), "stub lost the .kotlin_module"
    root = KFIXTURE / "src" / "use"
    ukt = sorted(str(p) for p in root.rglob("*.kt"))
    tr = run_kotlinc(tc, [real, stdlib], root, ukt, [], KFIXTURE / "out-real", 21)
    cr = run_kotlinc(tc, [stub, stdlib], root, ukt, [], KFIXTURE / "out-stub", 21, deny=[KFIXTURE / "real"],
                     audit=True, log=KFIXTURE / "open.log")
    assert tr["errors"] == 0 and cr["errors"] == 0, (tr["stderr"][-2000:], cr["stderr"][-2000:])
    # kotlin-stdlib's stub must keep its *.kotlin_builtins (kotlinc reads built-ins from the classpath).
    sreq = KFIXTURE / "std-req.tsv"
    sstub = KFIXTURE / "stub" / "stdlib.stub.jar"
    sreq.write_text(f"fixture:stdlib\t{stdlib}\t{sstub}\n")
    harness.run_measured([tc["java"], "-cp", str(jvm.TOOLS), "rote11.jvm.StubJar", str(sreq),
                          str(KFIXTURE / "std-res.json")], env=env)
    sr = run_kotlinc(tc, [stub, sstub], root, ukt, [], KFIXTURE / "out-stdstub", 21)
    assert sr["errors"] == 0, sr["stderr"][-2000:]
    t_occ, _ = jvm.targets(KFIXTURE / "out-real" / "kindex.json", {os.path.realpath(real): "fixture:klib"})
    c_occ, _ = jvm.targets(KFIXTURE / "out-stub" / "kindex.json", {os.path.realpath(stub): "fixture:klib"})
    refs = jvm.compare(t_occ, c_occ, {"fixture:klib"}, {"fixture:klib": None})
    assert refs["truth_dep"] >= 12 and refs["wrong"] == 0 and refs["unbound"] == 0, refs
    assert ("fixture:klib", "kotlin:p#platform()", "kotlin_function") in [t for v in t_occ.values() for t in v]
    assert own_decls(KFIXTURE / "out-real" / "kindex.json") == own_decls(KFIXTURE / "out-stub" / "kindex.json")
    a = harness.classify_openlog(KFIXTURE / "open.log", [KFIXTURE / "real"])
    assert a["dependency_opened"] == 0 and a["dependency_probed"] == 0, a
    bad = run_kotlinc(tc, [real, stdlib], root, ukt, [], KFIXTURE / "out-bad", 21, deny=[KFIXTURE / "real"],
                      audit=True, log=KFIXTURE / "open-bad.log")
    a = harness.classify_openlog(KFIXTURE / "open-bad.log", [KFIXTURE / "real"])
    assert a["dependency_opened"] + a["dependency_probed"] > 0, a
    assert bad["errors"] > 0, "kotlinc did not fail without the dependency"
    print(f"jvm kotlin check: stub/real fixture equal ({refs['truth_dep']} dependency references); denied jar "
          f"caught ({a['dependency_opened']} opens, {a['dependency_probed']} probes)", flush=True)

