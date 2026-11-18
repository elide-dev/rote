"""Seed the exact LabsJDK system-image view. Sources and docs are independently addressed."""
import base64
from collections import defaultdict
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

from pilot import HERE, JDK, TOOL_JAR
from platform_inputs import DIGESTS, verify


def publish(store, jdk):
    verify(jdk)
    recipe = store.put({p: store.put((HERE / p).read_bytes()) for p in
                        ["ImageDeclarations.java", "PlatformTypes.java", "PlatformModules.java", "platform_seed.py"]})
    pin = store.put(dict(toolJar=store.put(TOOL_JAR.read_bytes()), recipe=recipe, inputs=DIGESTS, view="system-image"))
    catalog = store.root.parent / "platforms" / "labsjdk-ce" / JDK / "darwin-aarch64" / "system-image"
    if catalog.exists():
        cached = json.loads((store.root / catalog.read_text().strip()).read_bytes())
        if cached["pin"] == pin:
            return cached
    descriptors = defaultdict(lambda: defaultdict(list))
    raw = subprocess.check_output([jdk / "bin/java", "-cp", TOOL_JAR, "PlatformModules"], text=True)
    for row in sorted(raw.splitlines()):
        name, kind, value = row.split("\t")
        descriptors[name][kind].append(value)
    modules = defaultdict(dict)
    attachments = {}
    with tempfile.TemporaryDirectory() as tmp, ZipFile(jdk / "lib/src.zip") as archive:
        for program in ["ImageDeclarations", "PlatformTypes"]:
            path = Path(tmp) / program
            with path.open("w") as out:
                subprocess.run([jdk / "bin/java", "-cp", TOOL_JAR, program], stdout=out, check=True)
            with path.open() as stream:
                for line in stream:
                    module, symbol, *row = line.rstrip("\n").split("\t")
                    if not row:
                        modules[module][symbol] = []
                        continue
                    if symbol not in modules[module]:
                        raise ValueError(f"Missing image type {module}/{symbol}")
                    source, begin, column, docs = row
                    name = "@platform/" + source
                    modules[module][symbol] = [name, int(begin), int(column)]
                    if name not in attachments:
                        attachments[name] = {"source": store.put(archive.read(source))}
                    if docs:
                        attachments[name].setdefault("docs", {})[symbol] = store.put(base64.b64decode(docs))
    result = dict(pin=pin, modules={module: store.put(symbols) for module, symbols in modules.items()},
                  descriptors={name: store.put(desc) for name, desc in descriptors.items()},
                  attachments=store.put(attachments))
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text(store.put(result) + "\n")
    return result


def release_modules(store, jdk, release):
    ref = store.root.parent / "platforms" / "labsjdk-ce" / JDK / "darwin-aarch64" / ("release-" + release)
    pin = store.put(dict(input=DIGESTS["lib/ct.sym"], tool=store.put(TOOL_JAR.read_bytes()), view=release))
    if ref.exists():
        previous = json.loads((store.root / ref.read_text().strip()).read_bytes())
        if previous["pin"] == pin:
            return previous["modules"]
    raw = subprocess.check_output([jdk / "bin/java", "-cp", TOOL_JAR, "ImageDeclarations", "ct.sym", release], text=True)
    modules = defaultdict(dict)
    for row in raw.splitlines():
        module, symbol = row.split("\t")
        modules[module][symbol] = []
    result = {name: store.put(entries) for name, entries in modules.items()}
    ref.write_text(store.put(dict(pin=pin, modules=result)) + "\n")
    return result
