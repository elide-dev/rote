"""Prepare `workload-v1`: ordered records per unit from experiment 00's facts.

Input (read-only): experiments/00-useful-coverage/build/facts/<project>/<config>/
units.json and <key>.json.zst, as written by 00's rote00/facts.py. Each distinct
unit key is converted once; private (consumer) units are excluded.

Facets and storage keys (records sorted by key, code-point order):
  declarations   key `path|kind` (00's declaration key); value: kind, span,
                 attrs, deprecation, links.
  types          same key; value: the canonical signature (00's `signature`,
                 the structured item type term).
  documentation  same key, only for declarations with non-empty docs (sparse).
  occurrences    key `owner\\x1ffile\\x1fLLLLLLL:CCCCC:NNNNN[\\x1f#n]`, value
                 {"t": target}. The owner is the innermost public declaration
                 whose span encloses the occurrence (same file); otherwise the
                 file anchor `~file:<file>`, which sorts after every
                 declaration key. `None` facts (references not extracted) become
                 a not-analyzed facet.
  exports        key `path|kind` of 00's exports; value {"target"}.

00 records no private items or impl blocks as declarations, so most
occurrences fall to a file anchor; the share is recorded in the manifest.
"""

import hashlib
import json
import os
import sys
from collections import defaultdict
from compression import zstd

from . import paths
from .objects import canonical_json

SEP = "\x1f"
DEFINITION = "workload-v1"
UNITS = paths.WORKLOAD / "units"
MANIFEST = paths.WORKLOAD / "manifest.json"


def require_00():
    if not paths.EXP00_FACTS.is_dir() or not any(paths.EXP00_FACTS.glob("*/*/units.json")):
        raise SystemExit(
            "experiment 00 facts not found at experiments/00-useful-coverage/build/facts.\n"
            "Experiment 02 measures layouts on 00's real facts and does not substitute\n"
            "synthetic data. Run 00 first:\n"
            "  mise exec -- make -C experiments run ONLY=00-useful-coverage")


def discover():
    """Distinct non-private units with facts: key -> (facts path, metadata)."""
    units = {}
    for uj in sorted(paths.EXP00_FACTS.glob("*/*/units.json")):
        summary = json.loads(uj.read_text())
        for u in summary["units"]:
            if u["tool"] != "rustdoc" or not u.get("facts"):
                continue
            if u["package"].get("kind") == "private":
                continue
            if u["key"] in units:
                continue
            units[u["key"]] = (uj.parent / u["facts"], {
                "key": u["key"], "crate": u["crate"],
                "package": f"{u['package'].get('name')}@{u['package'].get('version')}",
                "src_dir": os.path.dirname(u["material"]["sources"][0]),
                "facts_digest": u["facts_digest"],
                "from": str(uj.parent.relative_to(paths.EXP00_FACTS))})
    return units


def owners(decls, occurrences, src_dir):
    """Innermost enclosing public declaration per occurrence (sweep per file)."""
    spans = defaultdict(list)
    for key, v in decls.items():
        s = v.get("span")
        if s:
            spans[s["file"]].append((tuple(s["begin"]), tuple(s["end"]), key))
    by_file = defaultdict(list)
    for i, o in enumerate(occurrences):
        f = o["file"] if o["file"].startswith("$") else f"{src_dir}/{o['file']}"
        by_file[f].append(((o["line"], o["col"]), i))
    out = [None] * len(occurrences)
    for f, occ in by_file.items():
        sp = sorted(spans.get(f, ()), key=lambda s: (s[0], (-s[1][0], -s[1][1]), s[2]))
        occ.sort()
        stack, j = [], 0
        for pos, i in occ:
            while j < len(sp) and sp[j][0] <= pos:
                stack.append(sp[j])
                j += 1
            while stack and stack[-1][1] < pos:
                stack.pop()
            owner = None
            for s in reversed(stack):
                if s[0] <= pos <= s[1]:
                    owner = s[2]
                    break
            out[i] = owner
    return out


def convert(facts, meta):
    decls = facts["declarations"]
    out = {
        "declarations": sorted(
            [k, {"kind": v["kind"], "span": v["span"], "attrs": v["attrs"],
                 "deprecation": v["deprecation"], "links": v["links"]}]
            for k, v in decls.items()),
        "types": sorted([k, {"signature": v["signature"]}] for k, v in decls.items()),
        "documentation": sorted([k, {"docs": v["docs"]}] for k, v in decls.items()
                                if v.get("docs")),
        "exports": sorted([k, {"target": v["target"]}] for k, v in facts["exports"].items()),
    }
    refs = facts["references"]
    anchored = 0
    if refs is None:
        out["occurrences"] = None
    else:
        own = owners(decls, refs, meta["src_dir"])
        grouped = defaultdict(list)
        for o, owner in zip(refs, own):
            if owner is None:
                owner = f"~file:{o['file']}"
                anchored += 1
            key = f"{owner}{SEP}{o['file']}{SEP}{o['line']:07d}:{o['col']:05d}:{o['len']:05d}"
            grouped[key].append(o["target"])
        occ = []
        for key, targets in grouped.items():
            targets.sort()
            if len(targets) == 1:
                occ.append([key, {"t": targets[0]}])
            else:
                occ += [[f"{key}{SEP}#{n}", {"t": t}] for n, t in enumerate(targets)]
        out["occurrences"] = sorted(occ)
    return {"facets": out}, anchored


def load_unit(key):
    with open(UNITS / f"{key}.json.zst", "rb") as handle:
        return json.loads(zstd.decompress(handle.read()))


def main():
    require_00()
    UNITS.mkdir(parents=True, exist_ok=True)
    units = discover()
    entries = []
    totals = defaultdict(int)
    for n, (key, (path, meta)) in enumerate(sorted(units.items()), start=1):
        raw = path.read_bytes()
        blob = zstd.decompress(raw)
        if hashlib.sha256(blob).hexdigest() != meta["facts_digest"]:
            raise SystemExit(f"{path}: facts digest differs from 00's units.json")
        unit, anchored = convert(json.loads(blob), meta)
        unit["meta"] = meta
        data = canonical_json(unit)
        (UNITS / f"{key}.json.zst").write_bytes(zstd.compress(data, level=3))
        counts = {f: (None if r is None else len(r)) for f, r in unit["facets"].items()}
        for f, c in counts.items():
            totals[f] += c or 0
        totals["occurrences_file_anchored"] += anchored
        entries.append({"key": key, "package": meta["package"], "crate": meta["crate"],
                        "from": meta["from"], "facts_digest": meta["facts_digest"],
                        "workload_digest": hashlib.sha256(data).hexdigest(),
                        "counts": counts, "occurrences_file_anchored": anchored,
                        "records": sum(c or 0 for c in counts.values())})
        if n % 100 == 0:
            print(f"workload: {n}/{len(units)} units", flush=True)
    manifest = {"definition": DEFINITION, "source": "experiments/00-useful-coverage/build/facts",
                "units": entries, "totals": dict(totals),
                "digest": hashlib.sha256(canonical_json(entries)).hexdigest()}
    MANIFEST.write_text(json.dumps(manifest, indent=1, sort_keys=True))
    print(f"workload {DEFINITION}: {len(entries)} units, "
          f"{sum(e['records'] for e in entries)} records, digest {manifest['digest'][:16]}; "
          f"{totals['occurrences_file_anchored']}/{totals['occurrences']} occurrences "
          "file-anchored", flush=True)


if __name__ == "__main__":
    sys.exit(main())
