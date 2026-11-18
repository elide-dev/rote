"""Bind a javac classfile origin using its actual container and emitted class bytes."""
from collections import defaultdict
from contextlib import ExitStack
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile


class Bindings(ExitStack):
    def __init__(self, units):
        super().__init__()
        self.classes = defaultdict(list)
        self.directories = {}
        self.external = {}
        self.inputs = {}
        self.missing = defaultdict(set)
        for unit, capture in units.items():
            args = json.loads((capture / "javac.json").read_bytes())
            recorded = json.loads((capture / "inputs.json").read_bytes())
            archives, directories = {}, {}
            self.inputs[unit] = archives, directories
            for option, entries in recorded.items():
                if option == "options":
                    continue
                paths = [Path(p) for p in args[args.index(option) + 1].split(os.pathsep) if p]
                for path, entry in zip(paths, entries, strict=True):
                    if "sha256" in entry:
                        candidate = capture.parent / "input-objects" / entry["sha256"] / path.name
                        if not candidate.is_file():
                            candidate = path
                        if candidate.is_file() and self.jar_id(candidate) == entry["sha256"]:
                            archives[path] = candidate
                    elif "classes" in entry:
                        directories[path] = entry["classes"]
            output = Path(args[args.index("-d") + 1])
            self.directories[output] = unit
            class_map = capture / "classes.json"
            for name, digest in json.loads(class_map.read_bytes()).items():
                self.classes[name].append((unit, digest))

    @lru_cache(maxsize=None)
    def jar(self, path):
        return self.enter_context(ZipFile(path))

    @lru_cache(maxsize=None)
    def jar_id(self, path):
        with path.open("rb") as stream:
            key = hashlib.file_digest(stream, "sha256").hexdigest()
        return key

    @lru_cache(maxsize=None)
    def origin(self, raw, release, unit):
        archives, directories = self.inputs[unit]
        if raw.startswith("file:"):
            path = Path(unquote(urlsplit(raw).path))
            for root, members in directories.items():
                if path.is_relative_to(root):
                    member = path.relative_to(root).as_posix()
                    candidate = self.directories.get(root)
                    if (candidate, members.get(member)) in self.classes.get(member, ()):
                        return candidate
            self.missing[unit].add("unbound class directory")
            return None
        if not raw.startswith("jar:file:"):
            return None
        uri, _, member = raw[4:].partition("!/")
        path = Path(unquote(urlsplit(uri).path))
        if path not in archives:
            self.missing[unit].add("unverified compiler archive " + path.name)
            return None
        path = archives[path]
        jar = self.jar(path)
        member = unquote(member)
        entry = member
        if not member.startswith("META-INF/versions/") and self.multi_release(path):
            for version in range(release, 8, -1):
                candidate = f"META-INF/versions/{version}/{member}"
                if candidate in jar.NameToInfo:
                    entry = candidate
                    break
        candidates = self.classes.get(member, ())
        if candidates:
            content = hashlib.sha256(jar.read(entry)).hexdigest()
            matches = [unit for unit, digest in candidates if digest == content]
            if len(matches) == 1:
                return matches[0]
        key = "jar:" + self.jar_id(path) + "/" + str(release)
        self.external[key] = (path, release)
        return key

    @lru_cache(maxsize=None)
    def multi_release(self, path):
        jar = self.jar(path)
        if "META-INF/MANIFEST.MF" not in jar.NameToInfo:
            return False
        manifest = jar.read("META-INF/MANIFEST.MF").replace(b"\r\n", b"\n").split(b"\n\n", 1)[0]
        return b"multi-release: true" in manifest.lower().splitlines()
