"""Fetch and verify corpus inputs, admit registry tarballs, lay out each install tree.

Network: raw.githubusercontent.com (pinned manifests, sha256-checked) and
registry.npmjs.org (tarballs, checked against the lockfile's SRI integrity).
No lifecycle scripts run: tarballs are unpacked directly at the lockfile's
install paths, which is the tree `npm ci --ignore-scripts` produces minus bin
links (which do not affect types). Packages that declare install scripts are
recorded as a finding.
"""

import concurrent.futures
import hashlib
import io
import json
import shutil
import tarfile
import time
import urllib.request

from . import lockfile, manifest, paths

RAW = "https://raw.githubusercontent.com/{repo}/{commit}/{file}"
USER_AGENT = "rote-experiment-00-ts (local research harness)"


def _get(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def fetch_inputs(project):
    dest = paths.INPUTS / project.id
    dest.mkdir(parents=True, exist_ok=True)
    for name, digest in project.digests:
        target = dest / name
        if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
            continue
        data = _get(RAW.format(repo=project.repo, commit=project.commit, file=name))
        actual = hashlib.sha256(data).hexdigest()
        if actual != digest:
            raise SystemExit(f"{project.id}: {name} sha256 {actual} != pinned {digest}")
        target.write_bytes(data)
    return dest


def tarball_path(integrity):
    return paths.DOWNLOADS / (hashlib.sha256(integrity.encode()).hexdigest() + ".tgz")


def download(entry):
    """Fetch one registry tarball; admitted only if it matches the lockfile integrity."""
    target = tarball_path(entry["integrity"])
    if target.is_file():
        ok, algo = lockfile.verify(target.read_bytes(), entry["integrity"])
        if ok:
            return target, algo, 0
    data = _get(entry["resolved"])
    ok, algo = lockfile.verify(data, entry["integrity"])
    if not ok:
        raise SystemExit(f"integrity mismatch for {entry['resolved']}")
    paths.DOWNLOADS.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.rename(target)
    return target, algo, len(data)


def unpack(archive, dest):
    """Unpack an npm tarball, stripping its single top-level directory."""
    skipped = []
    with tarfile.open(fileobj=io.BytesIO(archive.read_bytes()), mode="r:gz") as tar:
        members = []
        for m in tar.getmembers():
            name = m.name.split("/", 1)[1] if "/" in m.name else ""
            if not name or not (m.isfile() or m.isdir()):
                if name:
                    skipped.append(m.name)
                continue
            if name.startswith("/") or ".." in name.split("/"):
                raise SystemExit(f"unsafe archive member {m.name!r} in {archive.name}")
            m.name = name
            members.append(m)
        dest.mkdir(parents=True, exist_ok=True)
        tar.extractall(dest, members=members, filter="data")
    return skipped


def install(project, corpus):
    inputs = paths.INPUTS / project.id
    lock = json.loads((inputs / "package-lock.json").read_text())
    if lock.get("lockfileVersion") not in (2, 3):
        raise SystemExit(f"{project.id}: lockfile v{lock.get('lockfileVersion')} unsupported")
    selected, roots, findings = lockfile.closure(lock, corpus.roots)
    packages = lock["packages"]
    root_dir = paths.PROJECTS / project.id
    record_path = root_dir / "install.json"
    lock_digest = dict(project.digests)["package-lock.json"]
    if record_path.is_file():
        old = json.loads(record_path.read_text())
        if old.get("lock_sha256") == lock_digest:
            return old
    if root_dir.exists():
        shutil.rmtree(root_dir)
    root_dir.mkdir(parents=True)
    shutil.copy(inputs / "package.json", root_dir / "package.json")
    rows = []
    registry = []
    for path in selected:
        entry = packages[path]
        kind, reason = lockfile.classify(path, entry)
        rows.append({"path": path, "name": lockfile.package_name(path, entry),
                     "version": entry.get("version"), "integrity": entry.get("integrity"),
                     "resolved": entry.get("resolved"), "kind": kind, "refused": reason,
                     "direct": path in roots.values(),
                     "dev": bool(entry.get("dev")), "optional": bool(entry.get("optional")),
                     "has_install_script": bool(entry.get("hasInstallScript")),
                     "license": entry.get("license")})
        if kind == "registry":
            registry.append((path, entry))
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        fetched = dict(zip([p for p, _ in registry], pool.map(lambda pe: download(pe[1]),
                                                               registry)))
    download_wall = time.time() - t0
    # Parents before nested children, so a child's directory is never clobbered.
    t0 = time.process_time()
    by_path = {r["path"]: r for r in rows}
    for path in sorted(fetched, key=lambda p: p.count("node_modules/")):
        archive, algo, nbytes = fetched[path]
        row = by_path[path]
        row["integrity_algorithm"] = algo
        row["tarball_bytes"] = archive.stat().st_size
        row["skipped_members"] = unpack(archive, root_dir / path)
    unpack_cpu = time.process_time() - t0
    for row in rows:
        if row["kind"] == "bundled" and not (root_dir / row["path"]).is_dir():
            row["kind"], row["refused"] = "refused", "bundled package missing from parent tarball"
    record = {"project": project.id, "lock_sha256": lock_digest,
              "lockfile_version": lock.get("lockfileVersion"),
              "lock_packages": len(packages) - 1, "selected": len(selected),
              "roots": roots, "findings": findings, "packages": rows,
              "download_wall_s": download_wall, "unpack_cpu_s": unpack_cpu,
              "tarball_bytes": sum(r.get("tarball_bytes", 0) for r in rows)}
    record_path.write_text(json.dumps(record, indent=1, sort_keys=True))
    return record


def main():
    corpus = manifest.load_corpus()
    for project in corpus.projects:
        fetch_inputs(project)
        rec = install(project, corpus)
        kinds = {}
        for r in rec["packages"]:
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        scripts = sum(1 for r in rec["packages"] if r["has_install_script"])
        print(f"fetch {project.id}: {rec['selected']}/{rec['lock_packages']} lockfile packages "
              f"selected {kinds}; {rec['tarball_bytes'] / 2**20:.1f} MiB tarballs; "
              f"{scripts} declare install scripts (not run)", flush=True)
