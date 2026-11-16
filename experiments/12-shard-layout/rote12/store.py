"""Build the stores: whole-release (00's own objects) and paged, per ecosystem.

Store contents are every producer object of 00's producer-backfill store (not
only the ones the queries touch), deduplicated by content. Output per ecosystem:

  build/store/<eco>/whole/{blobs.bin,index.json}     00's compressed objects, verbatim
  build/store/<eco>/dict.zdict                       trained dictionary
  build/store/<eco>/paged-<variant>/{pages.bin,index.json}
                                                     variant: plain | dict
  build/store/<eco>/build.json                       build cost and size statistics
"""

import glob
import hashlib
import json
import os
import struct
import time
import tomllib
from compression import zstd
from concurrent.futures import ProcessPoolExecutor

from . import layout, paths

PATTERNS = {
    "rust": "build/producer/facts/*/*/*.release.json.zst",
    "jvm": "jvm/build/producer/facts/*/*.json.zst",
    "ts": "ts/build/producer/out/*/*.json.zst",
}


def load_config():
    raw = paths.CONFIG.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["_sha256"] = hashlib.sha256(raw).hexdigest()
    return cfg


def package_of(eco, relpath):
    """The package (not version) an object belongs to: the dictionary hold-out unit."""
    parts = relpath.split("/")
    if eco == "rust":
        return parts[3].rsplit("@", 1)[0]
    if eco == "jvm":
        return parts[4].rsplit("_", 1)[0]
    return parts[4].rsplit("@", 1)[0]


def objects(eco):
    """relpath -> content digest (sha256 of the decompressed object), sorted."""
    out = {}
    for f in sorted(glob.glob(str(paths.EXP00 / PATTERNS[eco]))):
        if f.endswith(".manifest.json.zst") or f.endswith("manifest.json.zst"):
            continue
        rp = os.path.relpath(f, paths.EXP00)
        out[rp] = None
    return out


def training_package(eco, package, modulus):
    return hashlib.sha256(f"{eco}:{package}".encode()).digest()[0] % modulus == 0


# ------------------------------------------------------------------ workers

_DICT = {}


def _init(dict_bytes):
    if dict_bytes:
        _DICT["d"] = zstd.ZstdDict(dict_bytes)


def _raw_pages(args):
    relpath, page_bytes = args
    facts = json.loads(zstd.decompress((paths.EXP00 / relpath).read_bytes()))
    pages = []
    layout.build(facts, page_bytes, lambda raw: pages.append(raw) or raw)
    return pages


def _shard(args):
    relpath, page_bytes, level = args
    t0 = time.process_time()
    blob = (paths.EXP00 / relpath).read_bytes()
    raw = zstd.decompress(blob)
    facts = json.loads(raw)
    t_parse = time.process_time() - t0
    out = {"relpath": relpath, "digest": hashlib.sha256(raw).hexdigest(), "raw_bytes": len(raw),
           "whole_z": len(blob), "whole_sha256": hashlib.sha256(blob).hexdigest(),
           "parse_cpu_s": t_parse, "variants": {}}
    for variant in ("plain", "dict"):
        d = _DICT.get("d") if variant == "dict" else None
        t0 = time.process_time()
        if d is None and variant == "dict":
            continue
        comp = (lambda r: zstd.compress(r, level, zstd_dict=d)) if d else \
            (lambda r: zstd.compress(r, level))
        manifest, pages, merkle_root, stats = layout.build(facts, page_bytes, comp)
        stats["cpu_s"] = time.process_time() - t0
        out["variants"][variant] = {"manifest": manifest, "pages": pages,
                                    "root": layout.release_root(manifest).hex(),
                                    "merkle_root": merkle_root.hex(), "stats": stats}
    return out


# ------------------------------------------------------------------ dictionary

def train(eco, rels, cfg, workers):
    dc = cfg["dictionary"]
    chosen = [r for r in rels if training_package(eco, package_of(eco, r), dc["holdout_modulus"])]
    t0 = time.time()
    samples = []
    with ProcessPoolExecutor(workers) as ex:
        for pages in ex.map(_raw_pages, [(r, cfg["layout"]["page_bytes"]) for r in chosen]):
            samples.extend(pages)
    # Deterministic subsample to the byte budget, in digest order.
    samples.sort(key=lambda p: hashlib.sha256(p).digest())
    picked, total = [], 0
    for p in samples:
        if total + len(p) > dc["sample_bytes"]:
            continue
        picked.append(p)
        total += len(p)
    tc = time.process_time()
    d = zstd.train_dict(picked, dc["dict_bytes"])
    train_cpu = time.process_time() - tc
    content = d.dict_content
    return content, {"id": hashlib.sha256(content).hexdigest(), "bytes": len(content),
                     "dict_id": d.dict_id, "training_objects": len(chosen),
                     "training_packages": len({package_of(eco, r) for r in chosen}),
                     "samples": len(picked), "sample_bytes": total,
                     "candidate_pages": len(samples), "train_cpu_s": train_cpu,
                     "wall_s": time.time() - t0,
                     "rule": f"sha256('{eco}:'+package)[0] % {dc['holdout_modulus']} == 0"}


# ------------------------------------------------------------------ build

def build_ecosystem(eco, cfg, workers, only=None, out_dir=None):
    rels = list(objects(eco))
    if only is not None:
        rels = [r for r in rels if r in only]
    out_dir = out_dir or (paths.STORE / eco)
    out_dir.mkdir(parents=True, exist_ok=True)
    t_all = time.time()
    dict_path = paths.STORE / eco / "dict.zdict"
    if only is None:
        content, dmeta = train(eco, rels, cfg, workers)
        dict_path.write_bytes(content)
    else:  # determinism rebuilds reuse the trained dictionary
        content = dict_path.read_bytes()
        dmeta = {"id": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
    level = cfg["layout"]["zstd_level"]
    page_bytes = cfg["layout"]["page_bytes"]
    shards, objmap = {}, {}
    files = {v: open(out_dir / f"paged-{v}.pages.bin.tmp", "wb") for v in ("plain", "dict")}
    whole = open(out_dir / "whole.blobs.bin.tmp", "wb")
    whole_index, offs = {}, {"plain": 0, "dict": 0}
    woff = 0
    t0 = time.time()
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(content,)) as ex:
        for res in ex.map(_shard, [(r, page_bytes, level) for r in rels], chunksize=1):
            objmap[res["relpath"]] = res["digest"]
            if res["digest"] in shards:
                continue
            rec = {"raw_bytes": res["raw_bytes"], "whole_z": res["whole_z"],
                   "package": package_of(eco, res["relpath"]),
                   "training": training_package(eco, package_of(eco, res["relpath"]),
                                                cfg["dictionary"]["holdout_modulus"]),
                   "parse_cpu_s": res["parse_cpu_s"], "variants": {}}
            blob = (paths.EXP00 / res["relpath"]).read_bytes()
            whole.write(blob)
            whole_index[res["digest"]] = [woff, len(blob), res["whole_sha256"]]
            woff += len(blob)
            for v, vr in res["variants"].items():
                f = files[v]
                m_off = offs[v]
                f.write(vr["manifest"])
                offs[v] += len(vr["manifest"])
                pages = []
                for p in vr["pages"]:
                    pages.append([offs[v], len(p)])
                    f.write(p)
                    offs[v] += len(p)
                rec["variants"][v] = {"manifest": [m_off, len(vr["manifest"])], "pages": pages,
                                      "root": vr["root"], "merkle_root": vr["merkle_root"],
                                      "stats": vr["stats"]}
            shards[res["digest"]] = rec
    build_wall = time.time() - t0
    for f in files.values():
        f.close()
    whole.close()
    for v in ("plain", "dict"):
        d = out_dir / f"paged-{v}"
        d.mkdir(exist_ok=True)
        os.replace(out_dir / f"paged-{v}.pages.bin.tmp", d / "pages.bin")
        index = {"format": layout.FORMAT, "variant": v, "ecosystem": eco,
                 "dictionary": dmeta["id"] if v == "dict" else None,
                 "objects": objmap,
                 "shards": {k: {"manifest": s["variants"][v]["manifest"],
                                "pages": s["variants"][v]["pages"],
                                "n_leaf_pages": s["variants"][v]["stats"]["leaf_pages"],
                                "root": s["variants"][v]["root"]}
                            for k, s in sorted(shards.items())}}
        (d / "index.json").write_text(json.dumps(index, sort_keys=True))
    d = out_dir / "whole"
    d.mkdir(exist_ok=True)
    os.replace(out_dir / "whole.blobs.bin.tmp", d / "blobs.bin")
    (d / "index.json").write_text(json.dumps({"format": "rote12-whole-v1", "ecosystem": eco,
                                              "objects": objmap,
                                              "shards": dict(sorted(whole_index.items()))},
                                             sort_keys=True))
    stats = summarize(eco, shards, dmeta, cfg, build_wall, time.time() - t_all, workers)
    stats["objects"] = len(objmap)
    (out_dir / "build.json").write_text(json.dumps(stats, indent=1, sort_keys=True))
    return stats, shards


def summarize(eco, shards, dmeta, cfg, build_wall, total_wall, workers):
    out = {"ecosystem": eco, "shards": len(shards), "dictionary": dmeta,
           "config_sha256": cfg["_sha256"], "zstd_level": cfg["layout"]["zstd_level"],
           "page_bytes": cfg["layout"]["page_bytes"], "workers": workers,
           "build_wall_s": build_wall, "total_wall_s": total_wall,
           "raw_bytes": sum(s["raw_bytes"] for s in shards.values()),
           "whole_bytes": sum(s["whole_z"] for s in shards.values()),
           "parse_cpu_s": sum(s["parse_cpu_s"] for s in shards.values()), "variants": {}}
    for v in ("plain", "dict"):
        agg = {}
        for s in shards.values():
            for k, x in s["variants"][v]["stats"].items():
                if k == "max_proof_hashes":
                    agg[k] = max(agg.get(k, 0), x)
                else:
                    agg[k] = agg.get(k, 0) + x
        # Held-out vs training packages (dictionary leakage check).
        split = {}
        for train_flag in (True, False):
            sel = [s for s in shards.values() if s["training"] == train_flag]
            split["training" if train_flag else "held_out"] = {
                "shards": len(sel), "raw": sum(s["raw_bytes"] for s in sel),
                "leaf_z": sum(s["variants"][v]["stats"]["leaf_z"] for s in sel),
                "whole_z": sum(s["whole_z"] for s in sel)}
        agg["merkle_bytes"] = agg["merkle_nodes"] * 32
        agg["total_bytes"] = agg["leaf_z"] + agg["dir_z"] + agg["manifest_z"]
        agg["by_dictionary_split"] = split
        out["variants"][v] = agg
    return out


def main(args):
    cfg = load_config()
    workers = cfg["build"]["workers"]
    for eco in args or paths.ECOSYSTEMS:
        wl = paths.WORKLOAD / f"{eco}.json.zst"
        if not wl.is_file():
            raise SystemExit(f"{wl.relative_to(paths.HERE)} is missing: run `make build` "
                             "(python -m rote12 workload) first")
        stats, _ = build_ecosystem(eco, cfg, workers)
        engine_workload(eco)
        v = stats["variants"]
        print(f"store {eco}: {stats['shards']} shards, raw {stats['raw_bytes'] / 2**20:.0f} MiB, "
              f"whole {stats['whole_bytes'] / 2**20:.1f} MiB, paged plain "
              f"{v['plain']['total_bytes'] / 2**20:.1f} MiB, dict {v['dict']['total_bytes'] / 2**20:.1f}"
              f" MiB; {stats['build_wall_s']:.0f} s", flush=True)


def engine_workload(eco):
    """The engine's view of the workload: no expected answers (it never sees them)."""
    wl = json.loads(zstd.decompress((paths.WORKLOAD / f"{eco}.json.zst").read_bytes()))
    qs = []
    for n, q in enumerate(wl["queries"]):
        qi = q["qi"]
        arg = qi[1] if q["op"] == "declaration" else qi
        qs.append({"id": n, "run": q["run"], "op": q["op"], "arg": arg, "scope": q["scope"]})
    (paths.WORKLOAD / f"{eco}.engine.json").write_text(json.dumps({"queries": qs}))
