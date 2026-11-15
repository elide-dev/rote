"""Exact trusted-artifact backfill from experiment 00 (BACKFILL-1/4, LAUNCH-3 step 1).

The campaign is resolved to an exact inventory before anything is served: every
registry rustdoc unit that 00 extracted for corpus-v1, by exact-context key,
with its package identity (name, version, Cargo.lock checksum), the facts
digest 00 recorded, and every 00 configuration that produced it. The facts file
of each unit is decompressed and its digest re-checked against 00's units.json
(the pilot's admission validation of reused production). Refused artifacts
(non-registry sources), failed configurations, and consumer (private) crates are
recorded as explicit gaps, never filled.

Consumers are 00's project configurations. Their queries, scopes and expected
answers are 00's own, reproduced with 00's harness (read-only import).
"""

import hashlib
import json
import time
from compression import zstd

from . import ext, paths

CAMPAIGN = "pilot-backfill-v1"


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def exp00():
    ext.install()
    from rote00 import analyze, manifest
    from rote00 import paths as p00
    return analyze, manifest, p00


def purl(pkg):
    return f"pkg:cargo/{pkg['name']}@{pkg['version']}"


def facts_path(run_id, facts_file):
    project, config = run_id.split("/")
    return paths.EXP00_FACTS / project / config / facts_file


def load_facts(unit):
    """Facts of one inventory unit, digest-checked (raises on mismatch)."""
    path = facts_path(unit["producers"][0], unit["facts"])
    blob = zstd.decompress(path.read_bytes())
    if hashlib.sha256(blob).hexdigest() != unit["facts_digest"]:
        raise SystemExit(f"{path}: facts digest differs from 00's units.json")
    return json.loads(blob)


def build():
    analyze, manifest, p00 = exp00()
    t0 = time.process_time()
    corpus = manifest.load_corpus()
    runs = analyze.load_runs(corpus)
    units, refused, consumers, failed = {}, {}, [], []
    for r in runs:
        rid = f"{r['project']}/{r['config']}"
        if not analyze.ok(r):
            failed.append({"run": rid, "target": r["target"],
                           "reason": "00 could not build this context (recorded failed run)",
                           "exit": r["run"]["rustdoc"]["exit"] if r["run"] else None})
            continue
        graph = analyze.RunGraph(r)
        deps = [u for u in graph.units if analyze.is_dep_doc(u)]
        direct = {u["key"] for u in analyze.direct_dep_docs(graph)}
        for u in deps:
            pkg = u["package"]
            if pkg.get("kind") != "registry" or not u.get("facts"):
                refused.setdefault(u["key"], {"key": u["key"], "crate": u["crate"],
                                              "package": pkg, "runs": []})["runs"].append(rid)
                continue
            e = units.get(u["key"])
            if e is None:
                e = units[u["key"]] = {
                    "key": u["key"], "self_key": u["self_key"], "crate": u["crate"],
                    "package": {k: pkg[k] for k in ("name", "version", "checksum")},
                    "purl": purl(pkg), "target": u["target"], "facts": u["facts"],
                    "facts_digest": u["facts_digest"], "facts_zst_bytes": u["facts_zst_bytes"],
                    "cpu_s": u["cpu_s"], "refs_cpu_s": u.get("refs_cpu_s") or 0.0,
                    "refs": None,
                    "producers": []}
            elif e["facts_digest"] != u["facts_digest"]:
                raise SystemExit(f"00 key soundness violated for {u['key']}: refusing to build")
            e["producers"].append(rid)
        consumers.append({"run": rid, "project": r["project"], "config": r["config"],
                          "target": r["target"],
                          "deps": sorted(u["key"] for u in deps),
                          "direct": sorted(direct)})
    # Validate every reused production: decompress and re-check its digest.
    validated, bytes_in = 0, 0
    for u in units.values():
        path = facts_path(u["producers"][0], u["facts"])
        raw = path.read_bytes()
        bytes_in += len(raw)
        if hashlib.sha256(zstd.decompress(raw)).hexdigest() != u["facts_digest"]:
            raise SystemExit(f"{path}: facts digest differs from 00's units.json")
        u["refs"] = json.loads(zstd.decompress(raw))["references"] is not None
        validated += 1
    exact = sorted((u["key"], u["facts_digest"]) for u in units.values())
    corpus_sha = hashlib.sha256((p00.CORPUS / "projects-v1.toml").read_bytes()).hexdigest()
    descriptor = {
        "campaign": CAMPAIGN, "corpus": corpus.revision, "corpus_sha256": corpus_sha,
        "selection": "every admitted registry rustdoc unit 00 extracted for corpus-v1",
        "expansion": "bounded: dependency closures of the corpus projects",
        "contexts": sorted(c["run"] for c in consumers),
        "failed_contexts": sorted(f["run"] for f in failed),
        "operations": ["declaration", "prefix", "references"],
        "inventory_digest": digest(exact), "units": len(exact),
    }
    out = {"descriptor": descriptor, "descriptor_digest": digest(descriptor),
           "units": dict(sorted(units.items())), "refused": refused, "failed": failed,
           "consumers": consumers,
           "stats": {"units": len(units), "purls": len({u["purl"] for u in units.values()}),
                     "refused_artifacts": len(refused), "consumers": len(consumers),
                     "failed_contexts": len(failed), "validated_facts": validated,
                     "facts_zst_bytes": bytes_in,
                     "units_without_references": sum(1 for u in units.values() if not u["refs"]),
                     "producer_cpu_s": sum(u["cpu_s"] + u["refs_cpu_s"] for u in units.values()),
                     "validate_cpu_s": time.process_time() - t0}}
    paths.STAGES.mkdir(parents=True, exist_ok=True)
    (paths.STAGES / "inventory.json").write_text(json.dumps(out, sort_keys=True))
    s = out["stats"]
    print(f"inventory {CAMPAIGN}: {s['units']} units ({s['purls']} purls), "
          f"{s['refused_artifacts']} refused artifacts, {s['consumers']} consumer contexts, "
          f"{s['failed_contexts']} failed contexts; digest {descriptor['inventory_digest'][:16]}",
          flush=True)
    return out


def load():
    p = paths.STAGES / "inventory.json"
    if not p.is_file():
        raise SystemExit("build/stages/inventory.json is missing: run `make build` first")
    return json.loads(p.read_text())
