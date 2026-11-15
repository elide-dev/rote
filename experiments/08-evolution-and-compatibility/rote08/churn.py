"""Toolchain churn: how keys and facts change between two pinned compilers.

Inputs are the two 00-shaped trees written by `extract` (same projects, same
configurations, same harness; only the toolchain differs) and, for the
reproduction check, 00's own facts for the same configurations.

Units are paired across toolchains by identity without toolchain or extern
keys: package, crate name, crate types, target and cfgs (`sources.ident_of`).
An identity that occurs more than once in one configuration is ambiguous and
left unpaired (counted).
"""

import hashlib
import json
import re
from collections import Counter
from compression import zstd

from . import paths
from .model import canonical, encode
from .sources import ident_of

KEY = re.compile(r"\b[0-9a-f]{64}\b")

PARTS = ("declarations", "exports", "unresolved_exports", "references")


def keymap(units_json):
    """Exact-context key -> toolchain-free unit identity, for every unit of one run.

    Facts name dependencies by exact key (extern crates in signatures, reference
    targets), so a toolchain change renames them even when nothing else changed.
    Comparing facts modulo this renaming separates identity churn from content churn.
    """
    data = json.loads(units_json.read_text())
    out, seen = {}, Counter()
    for r in data["units"]:
        label = f"{r['tool']}:{ident_of(r)}"
        seen[label] += 1
        out[r["key"]] = label
    return out, sum(1 for n in seen.values() if n > 1)


def normalized(facts, kmap):
    text = canonical(facts).decode()
    return json.loads(KEY.sub(lambda m: kmap.get(m.group(0), "unmapped"), text))


def part_digests(facts):
    return {part: hashlib.sha256(canonical(facts[part])).hexdigest() for part in PARTS}


def _rows(units_json):
    data = json.loads(units_json.read_text())
    return data, [r for r in data["units"] if r["tool"] == "rustdoc" and r.get("facts")
                  and r["package"].get("kind") == "registry"]


def _cpu(data):
    return sum(r["cpu_s"] for r in data["units"]) + \
        sum(r.get("refs_cpu_s") or 0 for r in data["units"])


def _facts(units_json, row):
    return json.loads(zstd.decompress((units_json.parent / row["facts"]).read_bytes()))


def reproduction(base_root, configs):
    """Does this harness, on 00's toolchain, reproduce 00's keys and facts exactly?"""
    out = {"configs": {}, "units": 0, "keys_equal": 0, "facts_equal": 0}
    for name in configs:
        mine_path, theirs_path = base_root / name / "units.json", paths.EXP00_FACTS / name / "units.json"
        if not theirs_path.is_file():
            out["configs"][name] = "missing in 00"
            continue
        _, mine = _rows(mine_path)
        _, theirs = _rows(theirs_path)
        m = {r["key"]: r["facts_digest"] for r in mine}
        t = {r["key"]: r["facts_digest"] for r in theirs}
        same_keys = set(m) & set(t)
        rec = {"units_08": len(m), "units_00": len(t), "keys_equal": len(same_keys),
               "facts_equal": sum(1 for k in same_keys if m[k] == t[k])}
        out["configs"][name] = rec
        out["units"] += len(t)
        out["keys_equal"] += rec["keys_equal"]
        out["facts_equal"] += rec["facts_equal"]
    out["exact"] = out["units"] > 0 and out["keys_equal"] == out["units"] == out["facts_equal"]
    return out


def _decl_diff(a, b):
    """Field-level differences between two declaration maps."""
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    fields = Counter()
    changed = 0
    examples = []
    for k in sorted(set(a) & set(b)):
        if a[k] != b[k]:
            changed += 1
            diff = sorted(f for f in set(a[k]) | set(b[k]) if a[k].get(f) != b[k].get(f))
            fields.update(diff)
            if len(examples) < 3:
                examples.append({"key": k, "fields": diff})
    return {"added": len(added), "removed": len(removed), "changed": changed,
            "fields": dict(fields), "examples": examples,
            "added_examples": added[:3], "removed_examples": removed[:3]}


def compare(base_root, prev_root, configs):
    """Pair units across toolchains and measure key, fact-part and object churn."""
    pairs, unpaired, ambiguous = {}, Counter(), 0
    kmaps, kmap_ambiguous = {}, 0
    for name in configs:
        for side, root in (("base", base_root), ("prev", prev_root)):
            kmaps[(side, name)], amb = keymap(root / name / "units.json")
            kmap_ambiguous += amb
    cpu = {"base": 0.0, "prev": 0.0}
    formats = {"base": Counter(), "prev": Counter()}
    cargo = {"base": [], "prev": []}
    for name in configs:
        per = {}
        for side, root in (("base", base_root), ("prev", prev_root)):
            data, rows = _rows(root / name / "units.json")
            cpu[side] += _cpu(data)
            cargo[side].append(data["cargo"]["exit"])
            for r in rows:
                formats[side][r.get("rustdoc_format_version")] += 1
            idents = Counter(ident_of(r) for r in rows)
            ambiguous += sum(1 for n in idents.values() if n > 1)
            per[side] = {ident_of(r): r for r in rows if idents[ident_of(r)] == 1}
        for ident in set(per["base"]) | set(per["prev"]):
            if ident in per["base"] and ident in per["prev"]:
                b, p = per["base"][ident], per["prev"][ident]
                pairs.setdefault((b["key"], p["key"]), (name, b, p))
            else:
                unpaired["base" if ident in per["base"] else "prev"] += 1
    stats = Counter()
    decl_fields = Counter()
    examples = []
    obj = {"base_zst": 0, "prev_zst": 0, "prev_new_zst": 0, "base_objects": 0,
           "prev_objects": 0, "prev_new_objects": 0}
    seen_base = set()
    detail = []
    for (kb, kp), (name, b, p) in sorted(pairs.items()):
        stats["pairs"] += 1
        stats["key_equal"] += kb == kp
        stats["self_key_equal"] += b["self_key"] == p["self_key"]
        stats["facts_equal"] += b["facts_digest"] == p["facts_digest"]
        for part in PARTS:
            stats[f"{part}_equal"] += b["facts_part_digests"][part] == p["facts_part_digests"][part]
        fb = _facts(base_root / name / "units.json", b)
        fp = _facts(prev_root / name / "units.json", p)
        nb = normalized(fb, kmaps[("base", name)])
        np_ = normalized(fp, kmaps[("prev", name)])
        db, dp = part_digests(nb), part_digests(np_)
        stats["norm_facts_equal"] += db == dp
        for part in PARTS:
            stats[f"norm_{part}_equal"] += db[part] == dp[part]
        stats["norm_references_equal_count"] += len(nb["references"] or []) == len(np_["references"] or [])
        if db["declarations"] != dp["declarations"]:
            d = _decl_diff(nb["declarations"], np_["declarations"])
            decl_fields.update(d["fields"])
            stats["decl_records_changed"] += d["changed"]
            stats["decl_records_added"] += d["added"]
            stats["decl_records_removed"] += d["removed"]
            if len(examples) < 6:
                examples.append({"crate": b["crate"], "package": b["package"]["name"], **d})
        stats["decl_records"] += len(fb["declarations"])
        rb, rp = fb["references"] or [], fp["references"] or []
        stats["references_base"] += len(rb)
        stats["references_prev"] += len(rp)
        # Content-addressed v1 objects: what would a second toolchain add to the store?
        bodies_b = _bodies(fb)
        bodies_p = _bodies(fp)
        for spec, body in bodies_b.items():
            oid, data = encode(spec, body)
            if oid not in seen_base:
                seen_base.add(oid)
                obj["base_objects"] += 1
                obj["base_zst"] += len(zstd.compress(data, 3))
        for spec, body in bodies_p.items():
            oid, data = encode(spec, body)
            size = len(zstd.compress(data, 3))
            obj["prev_objects"] += 1
            obj["prev_zst"] += size
            if oid not in seen_base:
                obj["prev_new_objects"] += 1
                obj["prev_new_zst"] += size
        detail.append({"package": b["package"]["name"], "version": b["package"]["version"],
                       "crate": b["crate"], "config": name,
                       "equal": {part: b["facts_part_digests"][part] ==
                                 p["facts_part_digests"][part] for part in PARTS},
                       "equal_modulo_keys": {part: db[part] == dp[part] for part in PARTS}})
    n = stats["pairs"] or 1
    return {
        "configs": list(configs), "pairs": stats["pairs"], "unpaired": dict(unpaired),
        "ambiguous_idents": ambiguous, "cargo_exit": cargo,
        "rustdoc_format_versions": {k: dict(v) for k, v in formats.items()},
        "share": {"key_equal": stats["key_equal"] / n, "self_key_equal": stats["self_key_equal"] / n,
                  "facts_equal": stats["facts_equal"] / n,
                  **{f"{part}_equal": stats[f"{part}_equal"] / n for part in PARTS}},
        "share_modulo_keys": {"facts_equal": stats["norm_facts_equal"] / n,
                              **{f"{part}_equal": stats[f"norm_{part}_equal"] / n for part in PARTS},
                              "references_same_count": stats["norm_references_equal_count"] / n},
        "keymap_ambiguous_idents": kmap_ambiguous,
        "declaration_records": {"note": "compared modulo dependency keys",
                                "total_base": stats["decl_records"],
                                "changed": stats["decl_records_changed"],
                                "added_in_prev": stats["decl_records_added"],
                                "removed_in_prev": stats["decl_records_removed"],
                                "changed_fields": dict(decl_fields.most_common())},
        "references": {"base": stats["references_base"], "prev": stats["references_prev"]},
        "examples": examples,
        "extraction_cpu_s": cpu,
        "objects": obj,
        "units": detail,
    }


def _bodies(f):
    return {"rust.decl@1": {"records": f["declarations"]},
            "rust.exports@1": {"records": f["exports"], "unresolved": f["unresolved_exports"]},
            "rust.refs@1": {"records": f["references"] or []}}
