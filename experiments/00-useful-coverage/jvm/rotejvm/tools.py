"""Build the extraction tools (tools/src) with the pinned JDK.

Their library dependencies (kotlin-metadata-jvm and its kotlin-stdlib) are
downloaded from Maven Central (repo1.maven.org) and verified against the
sha256 pinned in config/evaluation-v1.toml before use.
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


def _download(path, digest):
    target = LIBS / path.rsplit("/", 1)[1]
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
        return target
    request = urllib.request.Request(CENTRAL + path, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        data = response.read()
    actual = hashlib.sha256(data).hexdigest()
    if actual != digest:
        raise SystemExit(f"checksum mismatch for {path}: {actual} != {digest}")
    LIBS.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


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
    h = hashlib.sha256()
    for f in sources + sorted((paths.TOOL_SOURCES / "resources").rglob("*")):
        if f.is_file():
            h.update(str(f.relative_to(paths.TOOL_SOURCES)).encode() + b"\0" + f.read_bytes() + b"\0")
    ident = {"tool_sources_sha256": h.hexdigest(),
             "libraries": {d["path"].rsplit("/", 1)[1]: d["sha256"] for d in deps},
             "java": tc.java_version}
    IDENTITY.write_text(json.dumps(ident, indent=1, sort_keys=True))
    print(f"tools: compiled {len(sources)} sources; identity {ident['tool_sources_sha256'][:16]}")
    return ident
