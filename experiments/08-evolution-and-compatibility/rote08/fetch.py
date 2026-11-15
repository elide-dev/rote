"""Stage the toolchain-axis subset and prefetch its locked closures.

Root crates are copied from experiment 00's verified downloads (read-only) and
re-verified against 00's corpus checksums. Dependencies are fetched by Cargo
with `--locked` into this experiment's own CARGO_HOME. Network access:
crates.io index and static.crates.io only, and only here. `run` is offline.
"""

import hashlib
import io
import os
import subprocess
import tarfile

from . import config, paths, toolchain

# The same allowlist as 00's rote00/fetch.py: the wrapper records each
# invocation's environment, so nothing else from the caller's shell may reach it.
AMBIENT_ENV = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG",
    "RUSTUP_HOME", "SDKROOT", "DEVELOPER_DIR", "MACOSX_DEPLOYMENT_TARGET",
    "CC", "CXX", "AR", "LD", "CFLAGS", "CXXFLAGS", "LDFLAGS", "CPPFLAGS",
    "PKG_CONFIG", "PKG_CONFIG_PATH",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
}
AMBIENT_PREFIXES = ("LC_",)


def cargo_env():
    env = {k: v for k, v in os.environ.items()
           if k in AMBIENT_ENV or k.startswith(AMBIENT_PREFIXES)}
    env["CARGO_HOME"] = str(paths.CARGO_HOME)
    return env


def subset():
    """[(project id, project entry, config entry)] for the configured subset."""
    corpus = config.corpus_00()
    out = []
    for item in config.evaluation()["toolchain_subset"]["configs"]:
        project, _, cfg = item.partition("/")
        if project not in corpus or cfg not in corpus[project]["configs"]:
            raise SystemExit(f"toolchain subset entry {item} is not in 00's corpus")
        out.append((project, corpus[project], corpus[project]["configs"][cfg]))
    return out


def stage(project, entry):
    archive = paths.EXP00_DOWNLOADS / f"{project}.crate"
    if not archive.is_file():
        paths.require_00("downloads")
        raise SystemExit(f"{archive.name} missing from 00's downloads; run 00's build first")
    data = archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["checksum"]:
        raise SystemExit(f"{archive.name}: checksum does not match 00's corpus manifest")
    dest = paths.PROJECTS / project
    if (dest / "Cargo.toml").is_file():
        return dest
    prefix = f"{project}/"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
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
        raise SystemExit(f"{project}: published crate has no Cargo.lock")
    return dest


def main():
    paths.require_00("facts and downloads")
    tcs = toolchain.require_all()
    for project, entry, cfg in subset():
        dest = stage(project, entry)
        print(f"fetch {project}: staged from 00's verified download", flush=True)
        # Every toolchain's own Cargo reads the same locked closure offline later.
        cmd = [tcs[0].cargo, "fetch", "--locked", "--target", cfg["target"]]
        subprocess.run(cmd, cwd=dest, env=cargo_env(), check=True)
