"""Build the extraction tools (tools/src) with the pinned JDK.

Their library dependencies (kotlin-metadata-jvm and its kotlin-stdlib) are
downloaded from Maven Central (repo1.maven.org) and verified against the
sha256 pinned in config/evaluation-v1.toml before use.

The Kotlin indexer (tools/kotlin/src, a K2 compiler plugin) is compiled by the
pinned kotlin-compiler-embeddable (config `kotlin_compiler`, same download and
verification) into build/tools/kindex.jar.
"""

import hashlib
import json
import shutil
import urllib.request

from . import manifest, paths, toolenv

CENTRAL = "https://repo1.maven.org/maven2/"
USER_AGENT = "rote-experiment-00-jvm (local research harness)"
MAIN_CLASSES = paths.TOOLS / "classes"
LIBS = paths.TOOLS / "lib"
IDENTITY = paths.TOOLS / "identity.json"
KOTLINC = paths.TOOLS / "kotlinc"          # pinned compiler jars
KINDEX = paths.TOOLS / "kindex.jar"        # the RoteKotlinIndex plugin
KOTLIN_SOURCES = paths.TOOL_SOURCES / "kotlin" / "src"
KOTLINC_MAIN = "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler"


def _download(path, digest, into=None):
    into = into or LIBS
    target = into / path.rsplit("/", 1)[1]
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
        return target
    request = urllib.request.Request(CENTRAL + path, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        data = response.read()
    actual = hashlib.sha256(data).hexdigest()
    if actual != digest:
        raise SystemExit(f"checksum mismatch for {path}: {actual} != {digest}")
    into.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def kotlinc_classpath():
    """The pinned compiler's jars, in config order (the order is part of the identity)."""
    deps = manifest.load_evaluation()["baseline"]["kotlin_compiler"]
    return [str(KOTLINC / d["path"].rsplit("/", 1)[1]) for d in deps]


def build_kindex(tc):
    """Compile RoteKotlinIndex with the pinned compiler into kindex.jar."""
    import zipfile
    ev = manifest.load_evaluation()["baseline"]
    jars = [_download(d["path"], d["sha256"], KOTLINC) for d in ev["kotlin_compiler"]]
    cp = ":".join(str(j) for j in jars)
    out = paths.TOOLS / "kindex-classes"
    if out.exists():
        shutil.rmtree(out)
    sources = sorted(KOTLIN_SOURCES.rglob("*.kt"))
    cmd = [tc.java, *ev["jvm_flags"], *ev["kotlin_jvm_flags"], "-cp", cp, KOTLINC_MAIN,
           "-no-stdlib", "-no-reflect", "-cp", cp, "-d", str(out), "-jvm-target", "21", "-nowarn",
           "-opt-in=org.jetbrains.kotlin.compiler.plugin.ExperimentalCompilerApi",
           "-opt-in=org.jetbrains.kotlin.fir.symbols.SymbolInternals", *map(str, sources)]
    result = toolenv.measure(cmd, toolenv.tool_env(tc))
    if result.exit:
        raise SystemExit(f"Kotlin indexer compilation failed:\n{result.stderr[-4000:]}")
    KINDEX.unlink(missing_ok=True)
    with zipfile.ZipFile(KINDEX, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("META-INF/services/org.jetbrains.kotlin.compiler.plugin.CompilerPluginRegistrar",
                   "rote.kindex.RoteRegistrar\n")
        for f in sorted(out.rglob("*")):
            if f.is_file():
                info = zipfile.ZipInfo(str(f.relative_to(out)), date_time=(1980, 2, 1, 0, 0, 0))
                z.writestr(info, f.read_bytes())
    shutil.rmtree(out)
    return sources


def classpath():
    libs = sorted(str(p) for p in LIBS.glob("*.jar"))
    return [str(MAIN_CLASSES), *libs]


def identity():
    """Digest of tool sources and libraries: part of every unit's key."""
    if not IDENTITY.is_file():
        raise SystemExit("extraction tools are not built; run `make build`")
    return json.loads(IDENTITY.read_text())


def build(tc):
    deps = manifest.load_evaluation()["baseline"]["tool_dependencies"]
    libs = [_download(d["path"], d["sha256"]) for d in deps]
    sources = sorted((paths.TOOL_SOURCES / "src").rglob("*.java"))
    if MAIN_CLASSES.exists():
        shutil.rmtree(MAIN_CLASSES)
    MAIN_CLASSES.mkdir(parents=True)
    cmd = [tc.javac, "--release", str(manifest.load_evaluation()["baseline"]["tool_release"]),
           "-Xlint:all", "-Xlint:-processing", "-Werror", "-encoding", "UTF-8",
           "-cp", ":".join(str(p) for p in libs), "-d", str(MAIN_CLASSES), *map(str, sources)]
    result = toolenv.measure(cmd, toolenv.tool_env(tc))
    if result.exit:
        raise SystemExit(f"tool compilation failed:\n{result.stderr}")
    shutil.copytree(paths.TOOL_SOURCES / "resources", MAIN_CLASSES, dirs_exist_ok=True)
    ksources = build_kindex(tc)
    h = hashlib.sha256()
    for f in sources + ksources + sorted((paths.TOOL_SOURCES / "resources").rglob("*")):
        if f.is_file():
            h.update(str(f.relative_to(paths.TOOL_SOURCES)).encode() + b"\0" + f.read_bytes() + b"\0")
    ident = {"tool_sources_sha256": h.hexdigest(),
             "libraries": {d["path"].rsplit("/", 1)[1]: d["sha256"] for d in deps},
             "kotlin_compiler": [d["sha256"] for d in manifest.load_evaluation()["baseline"]["kotlin_compiler"]],
             "java": tc.java_version}
    IDENTITY.write_text(json.dumps(ident, indent=1, sort_keys=True))
    print(f"tools: compiled {len(sources)} Java and {len(ksources)} Kotlin sources; identity {ident['tool_sources_sha256'][:16]}")
    return ident
