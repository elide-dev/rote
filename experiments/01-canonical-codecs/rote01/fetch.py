"""`make build` inputs: verify toolchains, export truffledata at the pinned commit, fetch and
verify the pinned jars, generate the Cap'n Proto schema, and record everything in
build/inputs.json.

Network: the jars come from the pinned Maven repository (skipped when already present with the
pinned digest). truffledata is read with `git archive` from TRUFFLEDATA_REPO when that names a
local clone that contains the pinned commit, otherwise the commit is fetched from the pinned
GitHub repository into build/truffledata.git.
"""

import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tomllib
import urllib.error
import urllib.request

from . import capnp_gen, paths


def sh(*args, **kw):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kw).stdout.strip()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def toolchains(pins):
    capnp = sh("capnp", "--version")
    if capnp != pins["capnp"]["compiler_version"]:
        raise SystemExit(f"capnp: expected {pins['capnp']['compiler_version']!r}, found {capnp!r}")
    java = subprocess.run(["java", "-version"], capture_output=True, text=True).stderr.strip().splitlines()
    return {
        "capnp": capnp,
        "java": java,
        "javac": sh("javac", "-version"),
        "rustc": sh("rustc", "--version"),
        "cargo": sh("cargo", "--version"),
        "python": platform.python_version(),
        "os": platform.platform(),
        "machine": platform.machine(),
    }


def export_truffledata(pins):
    td = pins["truffledata"]
    commit = td["commit"]
    dest = paths.TRUFFLEDATA
    stamp = dest.parent / "commit"
    if stamp.exists() and dest.exists():
        recorded = stamp.read_text().splitlines()
        if recorded and recorded[0] == commit:
            return (recorded[1] if len(recorded) > 1 else "unknown") + " (earlier export)"
    local = os.environ.get("TRUFFLEDATA_REPO")
    if local and subprocess.run(["git", "-C", local, "cat-file", "-e", f"{commit}^{{commit}}"]).returncode == 0:
        git_dir, source = local, f"local clone ({os.path.basename(os.path.abspath(local))})"
    else:
        git_dir = str(paths.BUILD / "truffledata.git")
        if not os.path.exists(git_dir):
            sh("git", "init", "--bare", "-q", git_dir)
        if subprocess.run(["git", "-C", git_dir, "cat-file", "-e", f"{commit}^{{commit}}"]).returncode != 0:
            sh("git", "-C", git_dir, "fetch", "-q", "--depth", "1", td["repository"], commit)
        source = td["repository"]
    tar = subprocess.run(["git", "-C", git_dir, "archive", "--format=tar", commit, *td["paths"]],
                         check=True, capture_output=True).stdout
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(dest, filter="data")
    stamp.write_text(f"{commit}\n{source}\n")
    return source


def fetch_jars(pins):
    paths.JARS.mkdir(parents=True, exist_ok=True)
    out = {}
    for coord, digest in pins["maven"]["jars"].items():
        group, artifact, version = coord.split(":")
        jar = paths.JARS / f"{artifact}-{version}.jar"
        if not jar.exists() or sha256(jar) != digest:
            data = None
            for repo in pins["maven"]["repositories"]:
                url = f"{repo}{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}.jar"
                # One repository refuses Python's default User-Agent.
                req = urllib.request.Request(url, headers={"User-Agent": "rote-experiment-01"})
                try:
                    with urllib.request.urlopen(req, timeout=120) as r:
                        data = r.read()
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        continue
                    raise
                if hashlib.sha256(data).hexdigest() != digest:
                    raise SystemExit(f"{coord}: digest mismatch from {url}")
                break
            if data is None:
                raise SystemExit(f"{coord}: not found in any pinned repository")
            jar.write_bytes(data)
        out[coord] = digest
    return out


def main(argv):
    pins = tomllib.loads(paths.UPSTREAMS.read_text())
    paths.BUILD.mkdir(exist_ok=True)
    tools = toolchains(pins)
    source = export_truffledata(pins)
    jars = fetch_jars(pins)
    schema_doc = json.loads(paths.SCHEMA.read_text())
    paths.GEN.mkdir(parents=True, exist_ok=True)
    text = capnp_gen.generate(schema_doc)
    if not paths.CAPNP_SCHEMA.exists() or paths.CAPNP_SCHEMA.read_text() != text:
        paths.CAPNP_SCHEMA.write_text(text)
    inputs = {
        "toolchains": tools,
        "truffledata": {"commit": pins["truffledata"]["commit"], "source": source},
        "jars": jars,
        "schema_sha256": sha256(paths.SCHEMA),
        "capnp_schema_sha256": sha256(paths.CAPNP_SCHEMA),
        "fixtures_sha256": {p.name: sha256(p) for p in sorted((paths.TRUFFLEDATA / "bebop/fixtures").glob("*.json"))},
    }
    paths.INPUTS.write_text(json.dumps(inputs, indent=1) + "\n")
    print(f"inputs: truffledata {pins['truffledata']['commit'][:12]} from {source}; {len(jars)} jars verified; "
          f"{tools['capnp']}; {tools['rustc']}")
    return 0
