"""Source units: the producer's canonical v1 facts, from fixtures or experiment 00.

A source unit is one documented exact-context unit. Its facts follow 00's
canonical shape: declarations ("path|kind" -> record), exports ("path|kind" ->
{path, kind, target}), unresolved exports, and reference occurrences.
Facts of 00 units are read lazily from 00's build/facts (read-only) and kept in
a small LRU, because the 800 units' references do not fit comfortably in memory.
"""

import hashlib
import json
from collections import OrderedDict
from compression import zstd

from . import paths
from .model import digest
from .oracle import url_index

SCHEME = "invocation-closure-v1"


class SourceUnit:
    _cache = OrderedDict()
    capacity = 96

    def __init__(self, label, self_key, package, crate, toolchain, contexts, facts=None,
                 facts_path=None, facts_digest=None, cpu=None, ident=None):
        self.label = label
        self.self_key = self_key
        self.package = package
        self.pkg = f"{package['name']}@{package['version']}"
        self.crate = crate
        self.toolchain = toolchain
        self.contexts = tuple(contexts)
        self._facts = facts
        self.facts_path = facts_path
        self.facts_digest = facts_digest
        self.cpu = cpu or {}
        self.ident = ident
        self._urls = None

    def facts(self):
        if self._facts is not None:
            return self._facts
        hit = SourceUnit._cache.get(self.label)
        if hit is not None:
            SourceUnit._cache.move_to_end(self.label)
            return hit
        raw = zstd.decompress(self.facts_path.read_bytes())
        if self.facts_digest and hashlib.sha256(raw).hexdigest() != self.facts_digest:
            raise SystemExit(f"{self.facts_path}: facts digest does not match 00's units.json")
        data = json.loads(raw)
        facts = {"declarations": data["declarations"], "exports": data["exports"],
                 "unresolved": data["unresolved_exports"],
                 "references": data["references"] if data["references"] is not None else []}
        SourceUnit._cache[self.label] = facts
        if len(SourceUnit._cache) > SourceUnit.capacity:
            SourceUnit._cache.popitem(last=False)
        return facts

    def urls(self):
        if self._urls is None:
            self._urls = url_index(self.facts()["declarations"])
        return self._urls

    def with_contexts(self, contexts):
        clone = SourceUnit(self.label, self.self_key, self.package, self.crate, self.toolchain,
                           contexts, self._facts, self.facts_path, self.facts_digest, self.cpu,
                           self.ident)
        clone._urls = self._urls
        return clone


def ident_of(row):
    """Unit identity without toolchain or extern keys: package, crate, types, target, cfgs."""
    m = row["material"]
    return digest([row["package"], row["crate"], sorted(row["crate_types"]), m["target"],
                   sorted(m["cfgs"])])


def load_facts_dir(root, toolchain, configs=None):
    """Public documented units under a 00-style facts tree.

    Returns (units by label, views {project/config: [labels]}, input digests, rows).
    Labels are exact-context keys. Equal keys must carry equal facts (00's
    key-soundness property); a violation stops the run.
    """
    units, views, inputs, rows = {}, {}, {}, {}
    for uj in sorted(root.glob("*/*/units.json")):
        rel = str(uj.relative_to(root))
        name = "/".join(uj.parts[-3:-1])
        if configs is not None and name not in configs:
            continue
        raw = uj.read_bytes()
        inputs[rel] = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw)
        labels = []
        for row in data["units"]:
            if row["tool"] != "rustdoc" or not row.get("facts"):
                continue
            if row["package"].get("kind") != "registry":
                continue
            key = row["key"]
            labels.append(key)
            prior = units.get(key)
            if prior is not None:
                if prior.facts_digest != row["facts_digest"]:
                    raise SystemExit(f"key soundness violated for {key}; refusing to run")
                continue
            units[key] = SourceUnit(
                key, row["self_key"], row["package"], row["crate"], toolchain,
                [(SCHEME, toolchain, key)], facts_path=uj.parent / row["facts"],
                facts_digest=row["facts_digest"],
                cpu={"declarations": row["cpu_s"], "references": row.get("refs_cpu_s") or 0.0},
                ident=ident_of(row))
            rows[key] = row
        views[name] = sorted(set(labels))
    return units, views, inputs, rows


def load_00(toolchain):
    paths.require_00()
    return load_facts_dir(paths.EXP00_FACTS, toolchain)
