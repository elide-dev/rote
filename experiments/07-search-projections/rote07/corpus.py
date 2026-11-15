"""Read experiment 00's canonical facts (read-only, offline).

Input: <facts>/<project>/<config>/units.json and <key>.json.zst, as written by
00's rote00/facts.py. The search corpus is every distinct public (registry)
documented unit. Private consumer units are excluded: a public store never
holds them. Equal keys must carry byte-identical facts (00's key soundness);
a violation refuses the build rather than picking one.
"""

import hashlib
import json
from compression import zstd

from . import paths


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def require_00(root=None):
    root = root or paths.EXP00_FACTS
    if not root.is_dir() or not any(root.glob("*/*/units.json")):
        raise SystemExit(
            "experiment 00 facts not found at experiments/00-useful-coverage/build/facts.\n"
            "Experiment 07 indexes 00's real facts and does not substitute synthetic data\n"
            "for them. Run 00 first:\n"
            "  mise exec -- make -C experiments run ONLY=00-useful-coverage")


class Row:
    """One public documented unit as 00 recorded it."""

    __slots__ = ("key", "self_key", "crate", "package", "facts_digest", "facts_file", "cpu_s",
                 "refs_cpu_s")

    def __init__(self, row, facts_file):
        self.key = row["key"]
        self.self_key = row["self_key"]
        self.crate = row["crate"]
        self.package = {k: row["package"][k] for k in ("name", "version", "checksum")}
        self.facts_digest = row["facts_digest"]
        self.facts_file = facts_file
        self.cpu_s = row.get("cpu_s") or 0.0
        self.refs_cpu_s = row.get("refs_cpu_s") or 0.0

    def facts(self):
        return json.loads(zstd.decompress(self.facts_file.read_bytes()))


def discover(root=None):
    """(rows by key, input digests, views) for every public documented unit."""
    root = root or paths.EXP00_FACTS
    require_00(root)
    rows, inputs, views = {}, {}, {}
    for uj in sorted(root.glob("*/*/units.json")):
        raw = uj.read_bytes()
        inputs[str(uj.relative_to(root))] = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw)
        keys = []
        for u in data["units"]:
            if u["tool"] != "rustdoc" or not u.get("facts"):
                continue
            if u["package"].get("kind") != "registry":
                continue
            prior = rows.get(u["key"])
            if prior is not None and prior.facts_digest != u["facts_digest"]:
                raise SystemExit(f"00 key soundness violated for {u['key']}; refusing to build")
            rows.setdefault(u["key"], Row(u, uj.parent / u["facts"]))
            keys.append(u["key"])
        views[f"{data['project']}/{data['config']}"] = sorted(set(keys))
    return rows, inputs, views


def verified_facts(row):
    """Facts of one unit, checked against 00's recorded digest."""
    blob = zstd.decompress(row.facts_file.read_bytes())
    if hashlib.sha256(blob).hexdigest() != row.facts_digest:
        raise SystemExit(f"00 facts for {row.key} do not match their recorded digest")
    return json.loads(blob)
