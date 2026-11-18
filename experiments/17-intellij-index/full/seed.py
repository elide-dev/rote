"""Prepopulate a read-only HTTP directory with immutable navigation pages for the mx pilot."""
import argparse
import base64
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
from zipfile import ZipFile
from urllib.parse import unquote, urlsplit
import subprocess
import tempfile
from collections import Counter
from bindings import Bindings
from certify import certificates
from inputs import portable_context
from dependency_sources import attach, pins

from inventory import inventory
from pilot import JDK, UNITS, TOOL_JAR, build_tools
from platform_inputs import DIGESTS, verify
from platform_seed import publish, release_modules


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Objects:
    def __init__(self, root):
        self.root = root / "objects"
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, data):
        if not isinstance(data, bytes):
            data = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        key = digest(data)
        path = self.root / key
        if not path.exists():
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as tmp:
                tmp.write(data)
            Path(tmp.name).replace(path)
        return key


def directory(store, entries):
    buckets = defaultdict(dict)
    for key, value in entries.items():
        buckets[digest(key.encode())[:2]][key] = value
    return {prefix: store.put(values) for prefix, values in buckets.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("checkout", "capture", "repository"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    checkout = args.checkout.resolve(strict=True)
    repo = args.repository
    store = Objects(repo)
    jdk = Path(os.environ["JAVA_HOME"])
    verify(jdk)
    manifest = inventory(checkout)
    revision = manifest["revision"]
    pages = {}
    definitions = defaultdict(dict)
    usages = defaultdict(lambda: defaultdict(list))
    units = {unit: args.capture / unit for unit in UNITS}
    for success in sorted(args.capture.glob("*/success.json")):
        units[success.parent.name] = success.parent
    bindings = Bindings(units)
    platform = "jrt:" + DIGESTS["lib/modules"]
    build_tools()
    platform_catalog = publish(store, jdk)
    attachments = json.loads((store.root / platform_catalog["attachments"]).read_bytes())
    for module, page in platform_catalog["modules"].items():
        definitions[platform + "/" + module] = json.loads((store.root / page).read_bytes())
    contexts = {}
    release_views = set()
    name_tool = tempfile.TemporaryDirectory()
    name_root = Path(name_tool.name)
    exports = "--add-exports=jdk.compiler/com.sun.tools.javac.tree=ALL-UNNAMED"
    for unit in units:
        facts = json.loads((args.capture / unit / "references.json").read_bytes())
        original = json.loads((units[unit] / "javac.json").read_bytes())
        context_file = units[unit] / "inputs.json"
        context = json.loads(context_file.read_bytes())
        context["recordedDuringCompilation"] = True
        view = original[original.index("--release") + 1] if "--release" in original else "system-image"
        if view != "system-image":
            release_views.add(view)
        target = original[original.index("-target") + 1] if "-target" in original else "25"
        release = int((view if view != "system-image" else target).removeprefix("1."))
        contexts[unit] = dict(inputs=store.put(portable_context(context)), platform=platform, view=view)
        # Some standalone build recipes emit generated Java alongside classes outside the checkout.
        aliases = {}
        raw_sources = {}
        for path, sha in facts["sourceDigests"].items():
            original_path = (checkout / path).resolve()
            absolute = original_path
            if path not in manifest["files"] and (not absolute.exists() or digest(absolute.read_bytes()) != sha):
                absolute = name_root / "generated" / sha / original_path.name
                absolute.parent.mkdir(parents=True, exist_ok=True)
                archive = units[unit] / "generated.zip"
                if archive.exists():
                    with ZipFile(archive) as generated:
                        absolute.write_bytes(generated.read(sha))
                else:
                    absolute.write_bytes((store.root / sha).read_bytes())
            if original_path.is_relative_to(checkout):
                name = path
            else:
                out = Path(original[original.index("-s") + 1] if "-s" in original else original[original.index("-d") + 1])
                name = "@generated/" + unit + "/" + original_path.relative_to(out).as_posix()
                alias = "?" + absolute.name
                if alias in aliases:
                    raise ValueError(f"Ambiguous generated source: {alias}")
                aliases[alias] = name
            raw_sources[name] = (absolute, sha)
        origins = []
        for raw in facts["origins"]:
            owner = None
            if raw == "self-source":
                owner = unit
            elif raw.startswith("jrt:/") and view == "system-image":
                owner = platform + "/" + raw[5:].partition("/")[0]
            elif raw.startswith("jar:file:") and view != "system-image" and "!/" in raw:
                uri, _, member = raw[4:].partition("!/")
                if Path(unquote(urlsplit(uri).path)) == jdk / "lib/ct.sym":
                    owner = "ct:" + DIGESTS["lib/ct.sym"] + "/" + view + "/" + member.split("/", 2)[1]
                else:
                    owner = bindings.origin(raw, release, unit)
            else:
                owner = bindings.origin(raw, release, unit)
            origins.append(owner)
        for symbol, (file, line, column) in facts["declarationSites"].items():
            definitions[unit][symbol] = [aliases.get(file, file), line, column]
        by_file = defaultdict(lambda: defaultdict(list))
        for path, line, column, length, symbol, kind, index in facts["occurrences"]:
            path = aliases.get(path, path)
            owner = origins[index]
            by_file[path][line].append([column, length, symbol, owner])
            if owner and not symbol.startswith(("local:", "local-type:")):
                usages[owner][symbol].append([path, line, column])
        declarations = defaultdict(list)
        for symbol, (path, line, column) in definitions[unit].items():
            declarations[path, line, column].append(symbol)
        inputs_list = name_root / "sources"
        absolute_names = {str(absolute): name for name, (absolute, _) in raw_sources.items()}
        inputs_list.write_text("\n".join(absolute_names))
        if absolute_names:
            tokens = subprocess.check_output([jdk / "bin/java", exports, "-cp", TOOL_JAR, "SourceNames", inputs_list], text=True)
            for row in tokens.splitlines():
                filename, first_line, first_column, line, column, token, comment = row.split("\t")
                name = absolute_names[filename]
                for symbol in declarations.get((name, int(first_line), int(first_column)), ()):
                    simple = symbol.partition("(")[0].rsplit("#", 1)[-1].rsplit(".", 1)[-1].rsplit("$", 1)[-1]
                    if simple == token:
                        if comment:
                            attachments.setdefault(name, {}).setdefault("docs", {})[symbol] = store.put(base64.b64decode(comment))
                        by_file[name][int(line)].append([int(column), len(token), symbol, unit])
        for path, (absolute, sha) in raw_sources.items():
            if path in pages or digest(absolute.read_bytes()) != sha:
                raise ValueError(f"conflicting or stale source: {path}")
            attachments.setdefault(path, {})["source"] = store.put(absolute.read_bytes())
            pages[path] = dict(digest=sha, sites=store.put(by_file[path]), unit=unit)
            if path in manifest["files"]:
                manifest["files"][path].update(status="partial", reason="compiled with unresolved navigation coverage")
    name_tool.cleanup()
    for view in release_views:
        for module, page in release_modules(store, jdk, view).items():
            owner = "ct:" + DIGESTS["lib/ct.sym"] + "/" + view + "/" + module
            definitions[owner] = json.loads((store.root / page).read_bytes())
    source_pins = pins(checkout)
    external = {}
    for key, (jar, release) in bindings.external.items():
        command = [jdk / "bin/java", "-cp", TOOL_JAR, "ImageDeclarations", jar, str(release)]
        symbols = subprocess.check_output(command, text=True)
        definitions[key] = {row.partition("\t")[2]: [] for row in symbols.splitlines()}
        external[key] = dict(name=jar.name, sourceStatus=attach(store, jdk, jar, key, source_pins, definitions[key], attachments))
    manifest["external"] = external
    manifest["bindingGaps"] = {unit: sorted(reasons) for unit, reasons in bindings.missing.items()}
    bindings.close()
    # Bucket by symbol for direct target lookup without opening every unit's facts.
    directories = {}
    for label, table in (("definitions", definitions), ("usages", usages)):
        directories[label] = {}
        for owner, entries in table.items():
            directories[label][owner] = store.put(directory(store, entries))
    manifest["counts"] = dict(Counter(row["reason"] for row in manifest["files"].values()))
    manifest["capturedUnits"] = sorted(units)
    manifest["attempts"] = [json.loads(path.read_bytes()) for path in sorted((args.capture / "attempts").glob("*.json"))]
    gaps = Counter()
    for path, entry in manifest["files"].items():
        if entry["status"] == "unavailable":
            for owner in entry["owners"] or [path]:
                gaps[owner] += 1
    verified = certificates(args.capture, units, manifest, usages)
    catalog = dict(format="rote-workspace-navigation-v2", revision=revision, platform=JDK,
                   platformInputs=DIGESTS, platformManifest=store.put(platform_catalog), contexts=store.put(contexts), files=directory(store, pages), attachments=directory(store, attachments), **directories,
                   coverage=store.put(manifest), verified=verified, missingUnits=store.put(dict(gaps)), complete=False)
    ref = repo / "revisions" / revision
    ref.parent.mkdir(exist_ok=True)
    temporary = ref.with_suffix(".tmp")
    temporary.write_text(store.put(catalog) + "\n")
    temporary.replace(ref)
    print(f"Seeded {len(units)} units, {len(pages)} compilation sources and {len(bindings.external)} dependency JARs in {repo}")


if __name__ == "__main__":
    main()
