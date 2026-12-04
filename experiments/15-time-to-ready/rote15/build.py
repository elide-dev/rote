"""`make build`: everything except client work and timing.

1. 11 snapshots: 14's `build/l11` must be at the pinned commit; 11/interface is
   extracted at HEAD into `build/l11i` and its producer side re-run there.
2. Required inputs of 00, 12, 13 and 14 (fails naming the make target).
3. The query set with ground truth (select.py).
4. Link-input bytes per release: what the link step needs from 11's shard
   (condition classes, closures, interface tables, witnesses' inputs), i.e.
   the shard without its fact parts, zstd 19 (the bytes a client fetches for
   the link step; facts are charged per query as pages).
5. Client kits and own-code ground truth (kits.py).
6. Baseline inputs (baselines.py): the JDT LS download (pinned, sha256),
   Cargo registry clones, the dependency download inventories.
"""

import json
from compression import zstd

from . import baselines, common, kits, select, snap


def require_inputs(ecos):
    need = []
    for eco in ecos:
        need += [common.EXP12 / "build" / "workload" / f"{eco}.json.zst",
                 common.EXP12 / "build" / "store" / eco / "paged-dict" / "index.json",
                 common.EXP13 / "build" / "manifests" / eco,
                 common.EXP13 / "build" / "tables" / eco,
                 common.EXP14 / "build" / "truth" / f"{eco}.json.zst",
                 common.EXP14 / "build" / "store" / eco,
                 common.L11 / "build" / eco / "shards"]
    common.require(need, f"{common.MAKE['12']}; {common.MAKE['13']}; {common.MAKE['14']}")
    facts = {"rust": (common.EXP00 / "build" / "facts", common.MAKE["00rust"]),
             "jvm": (common.EXP00 / "jvm" / "build" / "facts", common.MAKE["00jvm"]),
             "ts": (common.EXP00 / "ts" / "build" / "facts", common.MAKE["00ts"])}
    for eco in ecos:
        common.require([facts[eco][0]], facts[eco][1])
    if "jvm" in ecos and jvm_link_mode() == "demand":
        # 14's JVM link step is 16's demand binder: without 16's store every dependency
        # unit is "release not produced" and Rote answers own queries only.
        common.require([common.EXP16 / "build" / "store"], common.MAKE["16"])


def jvm_link_mode():
    """14's `[client] jvm_link` (ROTE_JVM_LINK overrides it), as 14's `l11.jvm_link_mode`."""
    import os
    import tomllib
    mode = os.environ.get("ROTE_JVM_LINK")
    if not mode:
        cfg = tomllib.loads((common.EXP14 / "config" / "evaluation-v1.toml").read_text())
        mode = cfg.get("client", {}).get("jvm_link", "whole")
    return mode


def link_bytes(eco, log=print):
    out = common.LINKBYTES / f"{eco}.json"
    shards = sorted((common.L11 / "build" / eco / "shards").glob("*.json.zst"))
    if out.is_file():
        prev = common.load_json(out)
        if prev.get("count") == len(shards):
            return prev
    common.import_path(common.L11)
    from rote11 import common as c11
    parts = set(c11.PARTS)
    rows = {}
    for p in shards:
        sh = c11.zload(p)
        kept = {k: v for k, v in sh.items() if k not in parts}
        data = common.canonical(kept).encode()
        rows[p.name[:-len(".json.zst")]] = {"shard_bytes": p.stat().st_size,
                                             "link_bytes": len(zstd.compress(data, 19)),
                                             "dropped": sorted(set(sh) & parts)}
    res = {"count": len(shards), "releases": rows,
           "rule": "11's shard without its fact parts (declarations, exports, unresolved_exports, references), "
                   "canonical JSON, zstd 19"}
    common.save_json(out, res)
    tot = sum(r["link_bytes"] for r in rows.values())
    full = sum(r["shard_bytes"] for r in rows.values())
    log(f"  link bytes {eco}: {len(rows)} shards, {tot / 2**20:.1f} MiB link inputs of {full / 2**20:.1f} MiB shards")
    return res


def build(cfg, ecos, log=print):
    log("== 11 snapshots")
    snap.l11_check()
    snap.iface_build(list(ecos), log)
    require_inputs(ecos)
    log("== query set")
    select.build(cfg, log, ecos)
    log("== link-input bytes")
    for eco in ecos:
        link_bytes(eco, log)
    log("== kits and own-code ground truth")
    runs = {eco: [r for r in cfg["corpus"][eco]] for eco in ecos}
    kits.build(cfg, ecos, runs, log)
    log("== baselines")
    baselines.build(cfg, ecos, runs, log)
    common.save_json(common.BUILD / "build-summary.json",
                     {"ecosystems": ecos, "iface": snap.iface_stamp(), "l11": snap.l11_check()})
