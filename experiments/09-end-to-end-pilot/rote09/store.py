"""Encode and lay out the inventory: one source layer per distinct unit.

Per unit (LAUNCH-3 step 1, after backfill):
  decl    a flat facet tree of 00's declarations keyed `path|kind`, built with
          03's tree code and 02's byte-aware leaf rule (indep-bytes-v0
          parameters). Objects use 02/03's PLACEHOLDER encoding
          (placeholder-json-v0, sha256): no Bebop schema exists for tree objects.
  export  ExportLeaf objects (06 leaves-v1), strict Bebop bytes written by 06's
          encoder, cut by 02's byte-aware rule over (path, kind) rows.
  ref     RefLeaf objects (01 pilot-v1 RefLeaf), same writer and rule over
          (file, line, col, len, target) rows; `not-analyzed` when 00 produced
          no references for the unit (never an empty leaf).
A layer root (03's object format) binds the instance, the decl facet root and
the ObjectIds of every leaf. It carries no producer, so equal facts from
several producers share one source root; the layer *records* name producers.

Every leaf must fit 02's object cap; a unit whose leaf would exceed it has that
facet refused (counted), never truncated. Leaves are content addressed by the
sha256 of their canonical bytes (06's ObjectId) and stored zstd-3 compressed in
06's trace object format so 06's engine can read them in place.
"""

import hashlib
import json
import time
from collections import Counter

from . import ext, inventory, paths

LEAFING = "byteaware"


def modules():
    ext.install()
    import rote03.tree as tree
    import rote03.model as model
    from rote02.cut import Rule, CUT_SALT
    from rote06 import leaf
    from rote06.trace import Store as LeafStore
    return tree, model, Rule, CUT_SALT, leaf, LeafStore


def load_profile_cfg():
    import tomllib
    return tomllib.loads(paths.PROFILE.read_text())


def tree_profile(cfg=None):
    tree, *_ = modules()
    cfg = cfg or load_profile_cfg()
    lay = cfg["layout"]
    spec = {"id": lay["id"], "leaf": lay["leaf"], "routing": lay["routing"]}
    return tree.Profile(spec, "placeholder-json-v0", "sha256-placeholder")


def leaf_identity(cfg=None):
    tree, model, Rule, CUT_SALT, leaf, _ = modules()
    cfg = cfg or load_profile_cfg()
    lay = cfg["layout"]
    material = {"rule": lay["leaf"], "cap": lay["object_cap_bytes"], "salt": CUT_SALT.hex(),
                "schema": ext.sha256_file(paths.EXP06_SCHEMA),
                "writer": ext.sha256_file(paths.EXP["06"] / "rote06" / "leaf.py")}
    return f"{LEAFING}-leaves-v0@{inventory.digest(material)[:16]}"


def ref_key(r):
    return f"{r[0]}\x1f{r[1]:07d}:{r[2]:05d}:{r[3]:05d}\x1f{r[4]}"


def ref_size(r):
    return len(r[0].encode()) + len(r[4].encode()) + 10 + 20


def export_key(r):
    return f"{r[0]}|{r[1]}"


def export_size(r):
    return 2 * len(r[0].encode()) + len(r[1].encode()) + 15 + 12


def cut_leaves(rows, root, rule, cap, leaf):
    """[(bytes, n_rows)] for one facet, or raise ValueError when a leaf exceeds the cap."""
    if not rows:
        return [((leaf.encode_ref_leaf if root == "RefLeaf" else leaf.encode_export_leaf)([]), 0)]
    keys = [ref_key(r) if root == "RefLeaf" else export_key(r) for r in rows]
    sizes = [ref_size(r) if root == "RefLeaf" else export_size(r) for r in rows]
    out = []
    for s, e in rule.cut(keys, lambda i: sizes[i]):
        group = rows[s:e]
        data = (leaf.encode_ref_leaf if root == "RefLeaf" else leaf.encode_export_leaf)(group)
        if len(data) > cap:
            raise ValueError(f"{root} leaf of {len(group)} rows is {len(data)} B > cap {cap}")
        out.append((data, len(group)))
    return out


def leaf_rows(facts, leaf):
    exp = leaf.export_rows_sorted([(e["path"], e["kind"]) for e in facts["exports"].values()])
    refs = facts["references"]
    ref = None if refs is None else leaf.ref_rows_sorted(
        [(o["file"], o["line"], o["col"], o["len"], o["target"]) for o in refs])
    return exp, ref


def build(inv=None):
    tree, model, Rule, CUT_SALT, leaf, LeafStore = modules()
    inv = inv or inventory.load()
    cfg = load_profile_cfg()
    profile = tree_profile(cfg)
    rule = Rule(cfg["layout"]["leaf"])
    cap = cfg["layout"]["object_cap_bytes"]
    paths.STORE.mkdir(parents=True, exist_ok=True)
    pack = tree.PackWriter(paths.STORE / "trees.pack", paths.STORE / "trees.idx.json")
    leaves = LeafStore(3)
    stats = Counter()
    units, refused = {}, []
    t_tree = t_leaf = 0.0
    for n, (key, u) in enumerate(inv["units"].items(), start=1):
        facts = inventory.load_facts(u)
        t0 = time.process_time()
        decls = facts["declarations"]
        desc = tree.encode_rows(profile, pack, "decl", [[k, decls[k]] for k in sorted(decls)],
                                model.COMPLETE, stats=stats).desc
        t1 = time.process_time()
        exp_rows, ref_rows = leaf_rows(facts, leaf)
        entry = {"crate": u["crate"], "decl": desc, "export": None, "ref": None,
                 "export_cov": model.PARTIAL if facts.get("unresolved_exports") else model.COMPLETE,
                 "ref_cov": model.NOT_ANALYZED if ref_rows is None else model.COMPLETE}
        for facet, root, rows in (("export", "ExportLeaf", exp_rows), ("ref", "RefLeaf", ref_rows)):
            if rows is None:
                continue
            try:
                parts = cut_leaves(rows, root, rule, cap, leaf)
            except ValueError as e:
                refused.append({"unit": key, "facet": facet, "reason": str(e)})
                entry[f"{facet}_cov"] = "refused-over-cap"
                continue
            entry[facet] = [leaves.add(root, data, n_rows) for data, n_rows in parts]
            stats[f"{facet}_leaves"] += len(parts)
            stats[f"{facet}_rows"] += len(rows)
        t2 = time.process_time()
        ids = lambda xs: None if xs is None else [leaves.objects[i]["id"] for i in xs]  # noqa
        root, _ = profile.put(pack, "layer-root", {
            "schema": model.FACT_SCHEMA, "instance": key, "facets": {"decl": desc},
            "leaves": {"identity": leaf_identity(cfg),
                       "export": {"cov": entry["export_cov"], "ids": ids(entry["export"])},
                       "ref": {"cov": entry["ref_cov"], "ids": ids(entry["ref"])}},
            "locals": None}, stats)
        entry["root"] = root
        units[key] = entry
        t_tree += t1 - t0 + (time.process_time() - t2)
        t_leaf += t2 - t1
        if n % 200 == 0:
            print(f"store: {n}/{len(inv['units'])} units", flush=True)
    pack.close()
    blob = bytes(leaves.blob)
    (paths.STORE / "leaves.bin").write_bytes(blob)
    catalog = []
    for key, u in inv["units"].items():
        for producer in sorted(u["producers"]):
            catalog.append(model.layer_record(profile.hasher, producer, key, model.FACT_SCHEMA,
                                              units[key]["root"]))
    tree_bytes = (paths.STORE / "trees.pack").stat().st_size
    out = {
        "profile": profile.identity, "leaf_identity": leaf_identity(cfg), "leafing": LEAFING,
        "fact_schema": model.FACT_SCHEMA, "units": units, "catalog": catalog,
        "objects": leaves.objects, "objects_sha256": hashlib.sha256(blob).hexdigest(),
        "refused_leaves": refused,
        "stats": {"tree_objects": stats["objects_written"], "tree_bytes": tree_bytes,
                  "leaf_objects": len(leaves.objects),
                  "leaf_bytes": sum(o["len"] for o in leaves.objects),
                  "leaf_zst_bytes": len(blob),
                  "max_leaf_bytes": max((o["len"] for o in leaves.objects), default=0),
                  "export_leaves": stats["export_leaves"], "ref_leaves": stats["ref_leaves"],
                  "export_rows": stats["export_rows"], "ref_rows": stats["ref_rows"],
                  "layer_records": len(catalog), "source_roots": len(units),
                  "tree_encode_cpu_s": t_tree, "leaf_encode_cpu_s": t_leaf},
    }
    (paths.STORE / "manifest.json").write_text(json.dumps(out, sort_keys=True))
    s = out["stats"]
    print(f"store: {s['source_roots']} source roots, {s['layer_records']} layer records; "
          f"{s['tree_objects']} tree objects ({s['tree_bytes'] / 2**20:.1f} MiB placeholder), "
          f"{s['leaf_objects']} Bebop leaves ({s['leaf_bytes'] / 2**20:.1f} MiB raw, "
          f"{s['leaf_zst_bytes'] / 2**20:.1f} MiB zstd-3), {len(refused)} refused leaves; "
          f"encode CPU {s['tree_encode_cpu_s']:.1f} s trees + {s['leaf_encode_cpu_s']:.1f} s leaves",
          flush=True)
    return out


def load():
    p = paths.STORE / "manifest.json"
    if not p.is_file():
        raise SystemExit("build/store/manifest.json is missing: run `make build` first")
    return json.loads(p.read_text())


def tree_store():
    tree, *_ = modules()
    return tree.PackStore(paths.STORE / "trees.pack", paths.STORE / "trees.idx.json")
