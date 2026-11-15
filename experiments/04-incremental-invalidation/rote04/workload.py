"""Prepare `workload-v1` from experiment 00's facts (read-only, offline).

Input: experiments/00-useful-coverage/build/facts/<project>/<config>/units.json
and <key>.json.zst, as written by 00's rote00/facts.py. Each distinct public
documented unit is converted once. Private (consumer) units are excluded: a
public store never holds them, and views exclude them too.

Per unit (build/workload/units/<key>.json.zst):
  decls    "path|kind" -> [sha256 of 00's canonical declaration fact, [urls]]
  exports  "path|kind" -> 00's export target
  refs     target -> [occurrence count, sha256 of the sorted (file, line, col,
           len) list], or null when 00 could not extract references. Grouping
           by target keeps the exact coordinates committed (by digest) while the
           derived layers stay small enough to rebuild cleanly per transition.
  cpu      00's measured rustdoc CPU seconds for the JSON (declarations,
           exports) and link-to-definition (references) passes
Views (manifest.json): every 00 configuration, as its public unit keys.
"""

import hashlib
import json
import sys
from compression import zstd

from . import paths
from .model import decl_urls, digest

DEFINITION = "workload-v1"
UNITS = paths.WORKLOAD / "units"
MANIFEST = paths.WORKLOAD / "manifest.json"


def require_00():
    if not paths.EXP00_FACTS.is_dir() or not any(paths.EXP00_FACTS.glob("*/*/units.json")):
        raise SystemExit(
            "experiment 00 facts not found at experiments/00-useful-coverage/build/facts.\n"
            "Experiment 04 measures invalidation on 00's real facts and does not substitute\n"
            "synthetic data for them. Run 00 first:\n"
            "  mise exec -- make -C experiments run ONLY=00-useful-coverage")


def discover():
    require_00()
    configs, rows, inputs = {}, {}, {}
    for uj in sorted(paths.EXP00_FACTS.glob("*/*/units.json")):
        raw = uj.read_bytes()
        inputs[str(uj.relative_to(paths.EXP00_FACTS))] = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw)
        keys = []
        for u in data["units"]:
            if u["tool"] != "rustdoc" or not u.get("facts"):
                continue
            if u["package"].get("kind") != "registry":
                continue
            keys.append(u["key"])
            prior = rows.get(u["key"])
            if prior is not None and prior[0]["facts_digest"] != u["facts_digest"]:
                raise SystemExit(f"00 key soundness violated for {u['key']}; refusing to build")
            rows.setdefault(u["key"], (u, uj.parent))
        configs[f"{data['project']}/{data['config']}"] = sorted(set(keys))
    return configs, rows, inputs


def convert(row, facts):
    decls = {dk: [digest(f), decl_urls(f["path"], f["kind"])] for dk, f in facts["declarations"].items()}
    exports = {ek: e["target"] for ek, e in facts["exports"].items()}
    refs = None
    if facts["references"] is not None:
        groups = {}
        for r in facts["references"]:
            groups.setdefault(r["target"], []).append((r["file"], r["line"], r["col"], r["len"]))
        refs = {t: [len(cs), digest(sorted(cs))] for t, cs in groups.items()}
    return {"key": row["key"], "self_key": row["self_key"], "crate": row["crate"],
            "package": row["package"], "facts_digest": row["facts_digest"],
            "facts_bytes": row.get("facts_bytes"),
            "cpu": {"declarations": row["cpu_s"], "references": row.get("refs_cpu_s") or 0.0},
            "decls": decls, "exports": exports, "refs": refs}


def main():
    configs, rows, inputs = discover()
    UNITS.mkdir(parents=True, exist_ok=True)
    counts = {"units": 0, "declarations": 0, "exports": 0, "reference_groups": 0,
              "occurrences": 0, "units_without_references": 0}
    for i, key in enumerate(sorted(rows)):
        row, cfg_dir = rows[key]
        out = UNITS / f"{key}.json.zst"
        facts = json.loads(zstd.decompress((cfg_dir / row["facts"]).read_bytes()))
        rec = convert(row, facts)
        counts["units"] += 1
        counts["declarations"] += len(rec["decls"])
        counts["exports"] += len(rec["exports"])
        if rec["refs"] is None:
            counts["units_without_references"] += 1
        else:
            counts["reference_groups"] += len(rec["refs"])
            counts["occurrences"] += sum(c for c, _ in rec["refs"].values())
        out.write_bytes(zstd.compress(json.dumps(rec, sort_keys=True).encode(), level=3))
        if (i + 1) % 100 == 0:
            print(f"  {i + 1}/{len(rows)} units", file=sys.stderr)
    manifest = {"definition": DEFINITION, "source": "experiments/00-useful-coverage/build/facts",
                "inputs_sha256": inputs, "views": configs, "counts": counts,
                "units": {k: rows[k][0]["facts_digest"] for k in sorted(rows)}}
    MANIFEST.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    print(f"workload-v1: {counts}")


def load():
    """Unit objects and the manifest. Fails clearly if build has not run."""
    from .model import Unit
    if not MANIFEST.is_file():
        require_00()
        raise SystemExit("build/workload is missing; run `make build` first")
    manifest = json.loads(MANIFEST.read_text())
    units = {}
    for key in manifest["units"]:
        rec = json.loads(zstd.decompress((UNITS / f"{key}.json.zst").read_bytes()))
        if rec["facts_digest"] != manifest["units"][key]:
            raise SystemExit(f"workload unit {key} does not match its manifest digest")
        refs = None if rec["refs"] is None else {t: tuple(v) for t, v in rec["refs"].items()}
        decls = {dk: (v[0], tuple(v[1])) for dk, v in rec["decls"].items()}
        units[key] = Unit(key, rec["self_key"], rec["package"], rec["crate"], decls,
                          rec["exports"], refs, cpu=rec["cpu"], facts_digest=rec["facts_digest"])
    return units, manifest
