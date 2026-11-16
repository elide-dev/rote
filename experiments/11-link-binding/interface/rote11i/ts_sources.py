"""TS consumers' own sources (build step, network: codeload.github.com only).

Experiment 00 never fetched the TS consumers' own code (it measured only
dependencies). The interface proof indexes exactly that code, so `build`
downloads the repository tarball at 00's pinned commit and keeps only the
consumer's own files (its tsconfig rootDir/include directory, tests excluded)
plus the manifests 00 already pinned (package.json, package-lock.json,
tsconfig.json, taken from 00's verified inputs, not from the tarball).

Pinning: corpus/ts-consumer-sources.toml records the sha256 of each tarball.
A missing entry is a maintainer lock step: the first fetch writes it (printed
loudly); every later build refuses a tarball whose sha256 differs.
"""

import hashlib
import io
import shutil
import tarfile
import tomllib
import urllib.request
from pathlib import Path

from . import paths

LOCK = paths.CORPUS / "ts-consumer-sources.toml"
CODELOAD = "https://codeload.github.com/{repo}/tar.gz/{commit}"
USER_AGENT = "rote-experiment-11 (local research harness)"
EXP00_CORPUS = paths.EXP00_TS / "corpus" / "projects-v1.toml"
EXP00_INPUTS = paths.EXP00_TS / "build" / "inputs"
DOWNLOADS = paths.ECO_BUILD["ts"] / "consumer-downloads"
SOURCES = paths.ECO_BUILD["ts"] / "sources"

# The TS-first consumers. winston and node-red are JavaScript projects (their
# own code is .js with no tsconfig'd TS sources); they are reported unmeasured.
PROJECTS = ("checkout", "setup-node", "cache", "upload-artifact", "probot", "octokit",
            "ioredis", "class-validator")
OWN_EXT = (".ts", ".tsx", ".mts", ".cts")
EXCLUDE_PARTS = {"__tests__", "__test__", "test", "tests", "node_modules", "__mocks__"}
EXCLUDE_SUFFIX = (".test.ts", ".spec.ts", ".test.mts", ".spec.mts")


def corpus00():
    return tomllib.loads(EXP00_CORPUS.read_text())


def project00(pid):
    for p in corpus00()["project"]:
        if p["id"] == pid:
            return p
    raise KeyError(pid)


def _strip_json_comments(text):
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    s = "".join(out)
    # trailing commas
    import re
    return re.sub(r",(\s*[}\]])", r"\1", s)


def own_dir(tsconfig_text):
    """The consumer's own source directory: tsconfig rootDir, else the first include dir."""
    import json
    cfg = json.loads(_strip_json_comments(tsconfig_text))
    co = cfg.get("compilerOptions", {})
    if co.get("rootDir"):
        d = co["rootDir"]
    else:
        inc = cfg.get("include") or ["src/**/*"]
        d = inc[0].split("*", 1)[0]
    d = d.strip().removeprefix("./").strip("/")
    return d or "src"


def is_own(rel, base):
    if not rel.startswith(base + "/"):
        return False
    parts = rel.split("/")
    if EXCLUDE_PARTS & set(parts[:-1]):
        return False
    return rel.endswith(OWN_EXT) and not rel.endswith(EXCLUDE_SUFFIX)


def _lock():
    return tomllib.loads(LOCK.read_text()) if LOCK.exists() else {}


def _write_lock(entries):
    lines = ["# sha256 of each TS consumer's GitHub tarball at experiment 00's pinned commit.",
             "# Written by the first `make build` (maintainer lock step); verified on every later build.",
             "# Source: https://codeload.github.com/<repo>/tar.gz/<commit>", ""]
    for pid in sorted(entries):
        e = entries[pid]
        lines += [f"[{pid}]", f'repo = "{e["repo"]}"', f'commit = "{e["commit"]}"',
                  f'sha256 = "{e["sha256"]}"', ""]
    LOCK.write_text("\n".join(lines))


def fetch():
    lock = _lock()
    changed = False
    for pid in PROJECTS:
        p = project00(pid)
        DOWNLOADS.mkdir(parents=True, exist_ok=True)
        target = DOWNLOADS / f"{pid}-{p['commit']}.tar.gz"
        pinned = lock.get(pid, {}).get("sha256")
        if pinned and pinned != "" and (lock[pid]["commit"] != p["commit"]):
            raise SystemExit(f"{pid}: lock commit {lock[pid]['commit']} != 00's {p['commit']}")
        data = target.read_bytes() if target.is_file() else None
        if data is None or (pinned and hashlib.sha256(data).hexdigest() != pinned):
            req = urllib.request.Request(CODELOAD.format(repo=p["repo"], commit=p["commit"]),
                                         headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
        digest = hashlib.sha256(data).hexdigest()
        if pinned and digest != pinned:
            raise SystemExit(f"{pid}: tarball sha256 {digest} != pinned {pinned}")
        if not pinned:
            print(f"LOCK: {pid} tarball sha256 {digest} recorded in {paths.rel(LOCK)} "
                  "(first fetch; review and commit)", flush=True)
            lock[pid] = {"repo": p["repo"], "commit": p["commit"], "sha256": digest}
            changed = True
        target.write_bytes(data)
        unpack(pid, data)
    if changed:
        _write_lock(lock)


def unpack(pid, data):
    dest = SOURCES / pid
    inputs = EXP00_INPUTS / pid
    for name in ("package.json", "package-lock.json", "tsconfig.json"):
        if not (inputs / name).is_file():
            raise SystemExit(f"missing 00 input {paths.rel(inputs / name)}; run: {paths.MAKE_00['ts']}")
    base = own_dir((inputs / "tsconfig.json").read_text())
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    n = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile():
                continue
            rel = m.name.split("/", 1)[1] if "/" in m.name else ""
            if not is_own(rel, base):
                continue
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(tar.extractfile(m).read())
            n += 1
    for name in ("package.json", "package-lock.json", "tsconfig.json"):
        shutil.copyfile(inputs / name, dest / name)
    (dest / ".own-dir").write_text(base + "\n")
    if n == 0:
        raise SystemExit(f"{pid}: no own source files under {base}/")
    print(f"sources {pid}: {n} own files under {base}/", flush=True)


def own_files(pid):
    dest = SOURCES / pid
    base = (dest / ".own-dir").read_text().strip()
    return sorted(str(p) for p in (dest / base).rglob("*") if p.is_file()
                  and is_own(str(p.relative_to(dest)), base))
