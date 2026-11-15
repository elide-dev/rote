"""Download root crates, verify registry checksums, unpack, and prefetch locked closures.

Network access: crates.io index and static.crates.io only. Every byte is verified
against the checksum pinned in the corpus manifest before it is unpacked.
"""

import hashlib
import io
import os
import subprocess
import tarfile
import urllib.request

from . import manifest, paths, toolchain

STATIC = "https://static.crates.io/crates/{name}/{name}-{version}.crate"
USER_AGENT = "rote-experiment-00 (local research harness)"


def _download(name, version, digest):
    target = paths.DOWNLOADS / f"{name}-{version}.crate"
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
        return target
    request = urllib.request.Request(STATIC.format(name=name, version=version),
                                     headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        data = response.read()
    actual = hashlib.sha256(data).hexdigest()
    if actual != digest:
        raise SystemExit(f"checksum mismatch for {name} {version}: {actual} != {digest}")
    paths.DOWNLOADS.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def _unpack(archive, project):
    dest = paths.PROJECTS / project.id
    if (dest / "Cargo.toml").is_file():
        return dest
    prefix = f"{project.name}-{project.version}/"
    with tarfile.open(fileobj=io.BytesIO(archive.read_bytes()), mode="r:gz") as tar:
        members = []
        for member in tar.getmembers():
            if not member.name.startswith(prefix) or not (member.isfile() or member.isdir()):
                raise SystemExit(f"unexpected archive member {member.name!r} in {archive.name}")
            member.name = member.name[len(prefix):]
            if member.name:
                members.append(member)
        tmp = dest.with_suffix(".tmp")
        tar.extractall(tmp, members=members, filter="data")
    tmp.rename(dest)
    if not (dest / "Cargo.lock").is_file():
        raise SystemExit(f"{project.id}: published crate has no Cargo.lock; not a locked closure")
    return dest


def cargo_env():
    env = dict(os.environ)
    env["CARGO_HOME"] = str(paths.CARGO_HOME)
    env.pop("RUSTC_WRAPPER", None)
    env.pop("RUSTC_WORKSPACE_WRAPPER", None)
    env.pop("RUSTFLAGS", None)
    env.pop("RUSTDOCFLAGS", None)
    env.pop("CARGO_BUILD_TARGET", None)
    env.pop("CARGO_TARGET_DIR", None)
    return env


def main():
    tc = toolchain.require()
    corpus = manifest.load_corpus()
    for project in corpus.projects:
        archive = _download(project.name, project.version, project.checksum)
        dest = _unpack(archive, project)
        print(f"fetch {project.id}: {archive.name} verified", flush=True)
        targets = sorted({c.target for c in project.configs})
        cmd = [tc.cargo, "fetch", "--locked"]
        for target in targets:
            cmd += ["--target", target]
        subprocess.run(cmd, cwd=dest, env=cargo_env(), check=True)
