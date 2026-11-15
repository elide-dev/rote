"""Prepare `layers-v1`: one source layer per (producer configuration, unit) from 00.

Input (read-only): experiments/00-useful-coverage/build/facts/<project>/<config>/
units.json and <key>.json.zst, as written by 00's rote00/facts.py. A *producer* is
one 00 project configuration; a *consumer* is the same configuration selecting
its own closure. Every public rustdoc unit with facts becomes a layer record
(producer, instance = 00 unit key, schema, source root). Units with equal keys
from several configurations give several layers; when their facts digests are
equal (00 checked key soundness) they share one source root.

Outputs in build/sources/: objects.pack + objects.idx.json (every source object,
deduplicated by ObjectId) and manifest.json (layers, consumers, input digests).
"""

import hashlib
import json
import sys
import time
from collections import Counter, defaultdict
from compression import zstd

from . import config as configmod, paths
from .ext import canonical_json
from .model import FACT_SCHEMA, encode_layer, layer_record
from .tree import PackStore, PackWriter

DEFINITION = "layers-v1"
MANIFEST = paths.SOURCES / "manifest.json"
PACK = paths.SOURCES / "objects.pack"
INDEX = paths.SOURCES / "objects.idx.json"


def require_00():
    if not paths.EXP00_FACTS.is_dir() or not any(paths.EXP00_FACTS.glob("*/*/units.json")):
        raise SystemExit(
            "experiment 00 facts not found at experiments/00-useful-coverage/build/facts.\n"
            "Experiment 03 compares lazy selection and normalization on 00's real facts and\n"
            "does not substitute synthetic data for that comparison. Run 00 first:\n"
            "  mise exec -- make -C experiments run ONLY=00-useful-coverage")


def require_built():
    require_00()
    if not MANIFEST.is_file() or not PACK.is_file():
        raise SystemExit("build/sources/manifest.json missing: run `make build` first")


def discover():
    """(producer -> consumer metadata, [(producer, unit metadata, facts path)])."""
    consumers, units = {}, []
    for uj in sorted(paths.EXP00_FACTS.glob("*/*/units.json")):
        producer = str(uj.parent.relative_to(paths.EXP00_FACTS))
        summary = json.loads(uj.read_text())
        closure = set()
        for u in summary["units"]:
            if u["tool"] != "rustdoc" or not u.get("facts"):
                continue
            if u["package"].get("kind") == "private":
                continue
            closure.add(u["key"])
            units.append((producer, u, uj.parent / u["facts"]))
        consumers[producer] = {"closure": sorted(closure), "target": summary.get("target"),
                               "project": summary.get("project")}
    return consumers, units


def load_facts(path, digest):
    blob = zstd.decompress(path.read_bytes())
    if hashlib.sha256(blob).hexdigest() != digest:
        raise SystemExit(f"{path}: facts digest differs from 00's units.json")
    return json.loads(blob)


def main():
    require_00()
    cfg = configmod.load()
    profile = configmod.profile(cfg)
    paths.SOURCES.mkdir(parents=True, exist_ok=True)
    consumers, units = discover()
    writer = PackWriter(PACK, INDEX)
    roots = {}                      # (instance, facts digest) -> source root
    layers, inputs = [], {}
    digests_by_key = defaultdict(set)
    stats = Counter()
    t0 = time.time()
    for n, (producer, u, path) in enumerate(units, start=1):
        key, digest = u["key"], u["facts_digest"]
        digests_by_key[key].add(digest)
        if (key, digest) not in roots:
            facts = load_facts(path, digest)
            roots[(key, digest)] = encode_layer(profile, writer, key, facts, stats=stats)
            # Keyed by facts digest: distinct instances with byte-identical facts share
            # an input file (their source roots still differ: the root binds the instance).
            inputs[digest] = {"path": str(path.relative_to(paths.EXP00_FACTS)),
                              "facts_digest": digest, "instance": key,
                              "package": f"{u['package'].get('name')}@"
                                         f"{u['package'].get('version')}",
                              "crate": u["crate"]}
            if len(roots) % 100 == 0:
                print(f"layers: {len(roots)} distinct sources encoded "
                      f"({n}/{len(units)} layers, {time.time() - t0:.0f} s)", flush=True)
        rec = layer_record(profile.hasher, producer, key, FACT_SCHEMA, roots[(key, digest)])
        rec["facts_digest"] = digest
        layers.append(rec)
    writer.close()
    conflicting = sorted(k for k, d in digests_by_key.items() if len(d) > 1)
    producers_per_instance = Counter(Counter(r["instance"] for r in layers).values())
    catalog_digest = hashlib.sha256(canonical_json(sorted(r["layer"] for r in layers))).hexdigest()
    pack_digest = hashlib.sha256(PACK.read_bytes()).hexdigest()
    manifest = {
        "definition": DEFINITION, "source": "experiments/00-useful-coverage/build/facts",
        "layout": profile.identity, "encoding": cfg["encoding"],
        "layers": layers, "consumers": consumers, "inputs": inputs,
        "base_view": "sha256:" + catalog_digest,
        "instances_with_conflicting_facts": conflicting,
        "producers_per_instance": {str(k): v for k, v in sorted(producers_per_instance.items())},
        "distinct_sources": len(roots),
        "source_objects": len(writer.index), "source_bytes": writer.off,
        "encode_stats": dict(stats), "pack_sha256": pack_digest,
        "digest": hashlib.sha256(canonical_json([layers, consumers])).hexdigest(),
    }
    MANIFEST.write_text(json.dumps(manifest, indent=1, sort_keys=True))
    print(f"{DEFINITION}: {len(layers)} layers from {len(consumers)} producers, "
          f"{len(roots)} distinct sources, {len(writer.index)} objects, "
          f"{writer.off / 2**20:.1f} MiB placeholder bytes, "
          f"{len(conflicting)} instances with differing facts; {time.time() - t0:.0f} s",
          flush=True)


def open_sources():
    require_built()
    return json.loads(MANIFEST.read_text()), PackStore(PACK, INDEX)


if __name__ == "__main__":
    sys.exit(main())
