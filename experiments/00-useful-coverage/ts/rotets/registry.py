"""Producer-backfill inputs (build stage; network: registry.npmjs.org only).

1. Packuments. The full registry document of every package named in the
   corpus closures is fetched once (unauthenticated, harness User-Agent) and
   stripped to what the producer and the cost estimate read: per-version
   publish `time`, dependency fields, os/cpu, `dist` (integrity, tarball,
   unpackedSize, fileCount) and dist-tags. The raw size is recorded.
2. Producer plans (`tools/producer-resolve.cjs`, policy publish-time-max-v1):
   for every registry release in the corpus closures, the install tree a
   registry-side job builds from data available at the release's publish time.
   Packuments of packages that only the producer trees need are fetched until
   the plans close.
3. Admission. Every tarball in every plan is fetched from the URL its
   packument names and admitted only if it matches the packument's integrity
   (strongest SRI hash; sha1 from `shasum` for releases that predate SRI). It
   is unpacked once into a shared store; trees are hard-linked from it at
   produce time. For every corpus release, the consumer's lockfile-verified
   tarball is compared with the producer's (sha512 of the bytes): the release
   identity both sides name must be the same bytes.

Writes build/producer/plan.json. Never reads the user's npm configuration.
"""

import base64
import concurrent.futures
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import fetch, lockfile, manifest, paths, toolenv

REGISTRY = "https://registry.npmjs.org/"
POLICY = "publish-time-max-v1"
PLATFORM = {"os": "darwin", "cpu": "arm64"}   # the corpus' install platform (fetch.py)
CANONICAL_TYPES = "@types/node"
KEEP_VERSION = ("dependencies", "optionalDependencies", "peerDependencies",
                "peerDependenciesMeta", "bundleDependencies", "bundledDependencies", "os", "cpu")


def encode(name):
    return name.replace("/", "%2f")


def packument_path(name):
    return paths.PACKUMENTS / (encode(name) + ".json")


def strip(doc, raw_bytes):
    versions = {}
    for v, m in (doc.get("versions") or {}).items():
        row = {k: m[k] for k in KEEP_VERSION if k in m}
        d = m.get("dist") or {}
        row["dist"] = {k: d[k] for k in ("integrity", "shasum", "tarball", "unpackedSize",
                                         "fileCount") if k in d}
        row["typed_field"] = bool(m.get("types") or m.get("typings"))
        if m.get("deprecated"):
            row["deprecated"] = True
        versions[v] = row
    return {"name": doc.get("name"), "dist-tags": doc.get("dist-tags") or {},
            "time": {k: v for k, v in (doc.get("time") or {}).items()},
            "versions": versions, "raw_bytes": raw_bytes}


def fetch_packument(name):
    target = packument_path(name)
    if target.is_file():
        return name, 0, None
    url = REGISTRY + urllib.parse.quote(name, safe="@").replace("/", "%2f")
    request = urllib.request.Request(url, headers={"User-Agent": fetch.USER_AGENT,
                                                   "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            data = response.read()
    except urllib.error.HTTPError as e:
        return name, 0, f"HTTP {e.code}"
    doc = strip(json.loads(data), len(data))
    paths.PACKUMENTS.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, sort_keys=True))
    tmp.rename(target)
    return name, len(data), None


def fetch_packuments(names):
    fetched, errors = 0, {}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for name, n, err in pool.map(fetch_packument, sorted(names)):
            fetched += n
            if err:
                errors[name] = err
    return fetched, errors


def corpus_releases():
    """{release id: {name, version, integrities: set, tarballs: set, projects}}"""
    out = {}
    corpus = manifest.load_corpus()
    for project in corpus.projects:
        install = json.loads((paths.PROJECTS / project.id / "install.json").read_text())
        for r in install["packages"]:
            if r["kind"] != "registry":
                continue
            rid = f"{r['name']}@{r['version']}"
            row = out.setdefault(rid, {"name": r["name"], "version": r["version"],
                                       "integrities": set(), "projects": set()})
            row["integrities"].add(r["integrity"])
            row["projects"].add(project.id)
    return out


def resolve(releases):
    req_path = paths.PRODUCER / "resolve-request.json"
    out_path = paths.PRODUCER / "resolve-out.json"
    req = {"packuments": str(paths.PACKUMENTS), "platform": PLATFORM,
           "canonical_types": CANONICAL_TYPES, "out": str(out_path),
           "releases": [{"name": r["name"], "version": r["version"]}
                        for _, r in sorted(releases.items())]}
    req_path.write_text(json.dumps(req))
    toolenv.run([toolenv.which("node"), "--max-old-space-size=8192",
                 str(paths.TOOLS / "producer-resolve.cjs"), str(req_path)], check=True)
    return json.loads(out_path.read_text())


def sri_of(dist):
    if dist.get("integrity"):
        return dist["integrity"]
    if dist.get("shasum"):
        return "sha1-" + base64.b64encode(bytes.fromhex(dist["shasum"])).decode()
    return None


def unpacked_dir(integrity):
    return paths.UNPACKED / hashlib.sha256(integrity.encode()).hexdigest()


def admit(pkg):
    """Download (or reuse) and verify one producer tarball; unpack it once."""
    sri = sri_of({"integrity": pkg["integrity"], "shasum": pkg["shasum"]})
    if not sri:
        return pkg, "no integrity in packument", 0
    try:
        archive, algo, nbytes = fetch.download({"resolved": pkg["tarball"], "integrity": sri})
    except SystemExit as e:
        return pkg, str(e), 0
    dest = unpacked_dir(sri)
    if not dest.is_dir():
        tmp = dest.with_name(dest.name + ".tmp")
        if tmp.exists():
            import shutil
            shutil.rmtree(tmp)
        fetch.unpack(archive, tmp)
        tmp.rename(dest)
    return pkg, None, nbytes


def sha512_file(p):
    return hashlib.sha512(p.read_bytes()).hexdigest()


def main():
    paths.PRODUCER.mkdir(parents=True, exist_ok=True)
    releases = corpus_releases()
    names = {r["name"] for r in releases.values()} | {CANONICAL_TYPES}
    t0 = time.time()
    total_bytes, errors = fetch_packuments(names)
    plans = {}
    for round_ in range(30):
        out = resolve({k: v for k, v in releases.items() if k not in plans})
        plans.update(out["plans"])
        missing = [m for m in out["missing"] if m not in errors]
        if not missing:
            break
        n, errs = fetch_packuments(missing)
        total_bytes += n
        errors.update(errs)
        print(f"registry: round {round_}: fetched {len(missing)} more packuments", flush=True)
    else:
        raise SystemExit("producer plans did not close after 30 rounds")
    fetch_wall = time.time() - t0
    unplanned = sorted(set(releases) - set(plans))
    # Admission of every tarball any plan needs (shared store).
    need = {}
    for rid, p in plans.items():
        for slot, pkg in p["packages"].items():
            sri = sri_of({"integrity": pkg["integrity"], "shasum": pkg["shasum"]})
            need.setdefault(sri or f"none:{pkg['name']}@{pkg['version']}", pkg)
    t0 = time.time()
    refused, fetched_tarballs = {}, 0
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for pkg, err, nbytes in pool.map(admit, need.values()):
            fetched_tarballs += nbytes
            if err:
                refused[f"{pkg['name']}@{pkg['version']}"] = err
    admit_wall = time.time() - t0
    # Identity check: the consumer's lockfile-verified tarball is the producer's tarball.
    identity = {}
    for rid, r in sorted(releases.items()):
        doc = json.loads(packument_path(r["name"]).read_text())
        dist = (doc["versions"].get(r["version"]) or {}).get("dist") or {}
        sri = sri_of(dist)
        producer_tar = fetch.tarball_path(sri) if sri else None
        equal = []
        for integ in sorted(r["integrities"]):
            consumer_tar = fetch.tarball_path(integ)
            equal.append(bool(producer_tar and producer_tar.is_file() and consumer_tar.is_file()
                              and sha512_file(producer_tar) == sha512_file(consumer_tar)))
        identity[rid] = {"packument_integrity": sri, "lockfile_integrities":
                         sorted(r["integrities"]), "same_bytes": all(equal) and bool(equal),
                         "projects": sorted(r["projects"])}
    for rid, p in plans.items():
        p["identity"] = identity.get(rid)
    record = {"policy": POLICY, "platform": PLATFORM, "canonical_types": CANONICAL_TYPES,
              "releases": dict(sorted(plans.items())), "unplanned": unplanned,
              "packument_errors": errors, "refused_tarballs": refused,
              "packuments": len(list(paths.PACKUMENTS.glob("*.json"))),
              "packument_bytes_fetched_this_build": total_bytes,
              "tarball_bytes_fetched_this_build": fetched_tarballs,
              "packument_fetch_wall_s": fetch_wall, "admit_wall_s": admit_wall,
              "distinct_tarballs": len(need)}
    (paths.PRODUCER / "plan.json").write_text(json.dumps(record, indent=1, sort_keys=True))
    sizes = [len(p["packages"]) for p in plans.values()]
    viol = sum(len(p["violations"]) for p in plans.values())
    print(f"registry: {len(plans)}/{len(releases)} corpus releases planned "
          f"({POLICY}); {record['packuments']} packuments; {len(need)} distinct tarballs, "
          f"{len(refused)} refused; tree sizes median {sorted(sizes)[len(sizes) // 2]} max "
          f"{max(sizes)}; {viol} layout violations; "
          f"{sum(1 for v in identity.values() if not v['same_bytes'])} releases whose "
          f"lockfile and packument bytes differ", flush=True)
