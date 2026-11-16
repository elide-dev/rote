"""TS producer side: one interface artifact per release (build step, offline).

Input: experiment 00's admitted registry tarballs (read-only; each re-verified
against its lockfile sha512 integrity before use). For every registry release
in the TS consumers' install closures:

* `full` artifact: every declaration-bearing file of the release (.d.ts,
  .d.mts, .d.cts and, where a package ships them instead, .ts/.tsx/.mts/.cts)
  plus every package.json (exports/types/typesVersions drive resolution), as
  one zstd-compressed JSON document. No .js, no docs, no tests' runtime code.
* `reached` artifact: only the declaration files reachable from the release's
  entry points (exports subpaths, or "."), under NodeNext import/require,
  Bundler and Node10 resolution, following in-package imports and
  `/// <reference path>`; plus every package.json.
* item table: every declaration name path (`file::chain`) of the release, the
  producer's interface table that client references must bind to.

The manifest records each artifact's sha256 and size and the producer CPU per
release (tarball read + filter in Python, item table + reachability in Node).
"""

import base64
import hashlib
import io
import json
import re
import tarfile
import time
from compression import zstd
from pathlib import Path

from . import harness, paths, ts_sources

TS_BUILD = paths.ECO_BUILD["ts"]
PRODUCER = TS_BUILD / "producer"
ARTIFACTS = PRODUCER / "artifacts"
MANIFEST = PRODUCER / "manifest.json"
EXP00_BUILD = paths.EXP00_TS / "build"
DOWNLOADS00 = EXP00_BUILD / "downloads"
PROJECTS00 = EXP00_BUILD / "projects"
DECL_RE = re.compile(r"\.(d\.ts|d\.mts|d\.cts|ts|tsx|mts|cts)$")


def safe(release):
    return release.replace("/", "%2f")


def tarball_path(integrity):
    return DOWNLOADS00 / (hashlib.sha256(integrity.encode()).hexdigest() + ".tgz")


def install_packages(pid):
    """Registry packages of a consumer's install closure (00's lockfile-derived plan)."""
    inst = PROJECTS00 / pid / "install.json"
    if not inst.is_file():
        raise SystemExit(f"missing {paths.rel(inst)}; run: {paths.MAKE_00['ts']}")
    out = []
    for p in json.loads(inst.read_text())["packages"]:
        if p.get("kind") != "registry" or p.get("refused"):
            continue
        out.append({"path": p["path"], "name": p["name"], "version": p["version"],
                    "integrity": p["integrity"]})
    return out


def inventory():
    rel = {}
    for pid in ts_sources.PROJECTS:
        for p in install_packages(pid):
            key = f"{p['name']}@{p['version']}"
            prev = rel.get(key)
            if prev and prev["integrity"] != p["integrity"]:
                raise SystemExit(f"{key}: two integrities in the corpus")
            rel[key] = {"name": p["name"], "version": p["version"], "integrity": p["integrity"]}
    return dict(sorted(rel.items()))


def verify_integrity(data, integrity):
    algo, _, b64 = integrity.partition("-")
    if algo not in ("sha512", "sha384", "sha256", "sha1"):
        raise SystemExit(f"unsupported integrity {integrity[:16]}")
    if base64.b64encode(hashlib.new(algo, data).digest()).decode() != b64:
        raise SystemExit(f"integrity mismatch for tarball {integrity[:24]}...")


def interface_files(data):
    """(declaration files + package.json files) of a tarball, keyed by path in package."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile() or "/" not in m.name:
                continue
            rel = m.name.split("/", 1)[1]
            base = rel.rsplit("/", 1)[-1]
            if base == "package.json" or DECL_RE.search(rel):
                if "/node_modules/" in "/" + rel:
                    continue
                files[rel] = tar.extractfile(m).read().decode("utf-8", "replace")
    return files


def write_zst(path, obj):
    raw = zstd.compress(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode(), level=19)
    path.write_bytes(raw)
    return {"path": paths.rel(path), "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def produce(node, typescript):
    rels = inventory()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    manifest = {"scheme": "ts-interface-bundle-v1", "releases": {}}
    t_all = time.process_time()
    for key, r in rels.items():
        t0 = time.process_time()
        tgz = tarball_path(r["integrity"])
        if not tgz.is_file():
            raise SystemExit(f"missing tarball for {key}; run: {paths.MAKE_00['ts']}")
        data = tgz.read_bytes()
        verify_integrity(data, r["integrity"])
        files = interface_files(data)
        if "package.json" not in files:
            raise SystemExit(f"{key}: tarball without a top-level package.json")
        doc = {"release": key, "name": r["name"], "version": r["version"],
               "integrity": r["integrity"], "files": files}
        full = write_zst(ARTIFACTS / f"{safe(key)}.full.json.zst", doc)
        manifest["releases"][key] = {
            **r, "tarball_bytes": len(data),
            "decl_files": sum(1 for f in files if f.rsplit("/", 1)[-1] != "package.json"),
            "full": {**full, "files": len(files)},
            "py_cpu_s": time.process_time() - t0}
    # Item tables and reachability, one Node process for all releases.
    req = {"mode": "producer", "typescript": str(typescript),
           "releases": [{"release": k, "artifact": str(paths.REPO / v["full"]["path"])}
                        for k, v in manifest["releases"].items()],
           "out": str(PRODUCER / "producer-out.json")}
    (PRODUCER / "producer-request.json").write_text(json.dumps(req))
    r = harness.measured([node, paths.HERE / "ts" / "indexer.cjs", PRODUCER / "producer-request.json"])
    if r["exit"] != 0:
        raise SystemExit("producer indexer failed:\n" + r["stderr"][-3000:])
    out = json.loads((PRODUCER / "producer-out.json").read_text())
    for key, m in manifest["releases"].items():
        o = out[key]
        doc = json.loads(zstd.decompress((paths.REPO / m["full"]["path"]).read_bytes()))
        keep = set(o["reached"]) | {f for f in doc["files"] if f.rsplit("/", 1)[-1] == "package.json"}
        doc["files"] = {f: t for f, t in doc["files"].items() if f in keep}
        reached = write_zst(ARTIFACTS / f"{safe(key)}.reached.json.zst", doc)
        items = write_zst(ARTIFACTS / f"{safe(key)}.items.json.zst",
                          {"release": key, "items": o["items"],
                           "files": sorted(json.loads(zstd.decompress(
                               (paths.REPO / m["full"]["path"]).read_bytes()))["files"])})
        m["reached"] = {**reached, "files": len(doc["files"])}
        m["items"] = {**items, "count": len(o["items"])}
        m["entries"] = o["entries"]
        m["node_cpu_s"] = o["cpu_s"]
        m["cpu_s"] = m["py_cpu_s"] + o["cpu_s"]
    manifest["node_process"] = {"cpu_s": r["cpu_s"], "wall_s": r["wall_s"]}
    manifest["py_cpu_s_total"] = time.process_time() - t_all
    harness.write_json(MANIFEST, manifest)
    print(f"producer: {len(rels)} releases; node {r['cpu_s']:.1f} CPU s", flush=True)
    return manifest


def load_manifest():
    if not MANIFEST.is_file():
        raise SystemExit("TS producer manifest missing; run `make build ECOSYSTEMS=ts`")
    return json.loads(MANIFEST.read_text())


def load_items(m):
    doc = json.loads(zstd.decompress((paths.REPO / m["items"]["path"]).read_bytes()))
    return set(doc["items"]), set(doc["files"])
