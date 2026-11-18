"""Attach external Java sources only with a build-supplied binary/source digest pair."""
import ast
import base64
import hashlib
from pathlib import Path
import shutil
import subprocess
from urllib.error import URLError
from urllib.request import urlopen
from zipfile import ZipFile

from pilot import TOOL_JAR


def pins(checkout):
    result = {}
    mx = Path(shutil.which("mx")).resolve().parent / "mx.mx/suite.py"
    for path in [mx, *sorted(checkout.glob("*/mx.*/suite.py"))]:
        for node in ast.parse(path.read_bytes()).body:
            if not isinstance(node, ast.Assign) or not any(isinstance(k, ast.Name) and k.id == "suite" for k in node.targets):
                continue
            if not isinstance(node.value, ast.Dict):
                continue
            for key, libs in zip(node.value.keys, node.value.values):
                if not isinstance(key, ast.Constant) or key.value != "libraries" or not isinstance(libs, ast.Dict):
                    continue
                for value in libs.values:
                    try:
                        attrs = ast.literal_eval(value)
                    except (ValueError, SyntaxError):
                        continue
                    if "digest" in attrs and "sourceDigest" in attrs and "maven" in attrs:
                        result[attrs["digest"]] = attrs
    return result


def attach(store, jdk, jar, key, publications, definitions, attachments):
    with jar.open("rb") as stream:
        pin = publications.get("sha512:" + hashlib.file_digest(stream, "sha512").hexdigest())
    if not pin:
        return "no pinned source pair"
    maven = pin["maven"]
    group, artifact, ver = maven["groupId"].replace(".", "/"), maven["artifactId"], maven["version"]
    url = f"https://repo.maven.apache.org/maven2/{group}/{artifact}/{ver}/{artifact}-{ver}-sources.jar"
    algorithm, expected = pin["sourceDigest"].split(":")
    cache = store.root.parent / ".producer-sources"
    cache.mkdir(exist_ok=True)
    source = cache / expected
    if not source.exists():
        try:
            with urlopen(url, timeout=15) as response:
                data = response.read()
        except URLError:
            return "source archive unavailable"
        if hashlib.new(algorithm, data).hexdigest() != expected:
            return "source archive digest mismatch"
        source.write_bytes(data)
    if hashlib.new(algorithm, source.read_bytes()).hexdigest() != expected:
        return "source archive digest mismatch"
    text = subprocess.check_output([jdk / "bin/java", "-cp", TOOL_JAR, "PlatformTypes", jar, source], text=True)
    with ZipFile(source) as archive:
        for row in text.splitlines():
            _, symbol, path, line, column, docs = row.split("\t")
            if symbol not in definitions:
                continue
            name = "@dependencies/" + key.removeprefix("jar:") + "/" + path
            attachments.setdefault(name, {"source": store.put(archive.read(path))})
            if docs:
                attachments[name].setdefault("docs", {})[symbol] = store.put(base64.b64decode(docs))
            definitions[symbol] = [name, int(line), int(column)]
    return pin["sourceDigest"]
