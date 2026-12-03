"""Committed snapshots of experiment 11 that experiment 15 runs.

* **11/interface** (the analyzer-consumable interface artifacts: JVM ABI stub
  jars, TypeScript declaration bundles, Rust stub crates, and the own-code
  clients over them) is extracted with `git archive` at `IFACE_PIN` into
  `build/l11i/` and its producer side is re-run there. One path constant is
  patched so the snapshot resolves experiment 00 from its new location. 11's
  working tree and `build/` are never read: another worker is extending 11.
* **11's binder** is the one experiment 14 pinned (`L11_PIN`) and built its
  outbound reference shards from. 15 reads 14's `build/l11/` (code + producer
  outputs) so binder, usage shards and link state are one consistent version.
  `build` refuses a 14 snapshot at another pin.
"""

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

from . import common

IFACE_PIN = "14f0b8aa3dc41f9a86c0e14539fb8e1738a69628"  # Kotlin consumers + abi-v2 stubz + lazy pages, Maven/Elide corpus (was b65a8604)
IFACE_PATH = "experiments/11-link-binding/interface"
IFACE_PATCHES = (
    ("rote11i/paths.py",
     "EXP11 = HERE.parent\nEXPERIMENTS = EXP11.parent\n",
     "EXPERIMENTS = HERE.parents[2]  # rote15 snapshot: build/l11i -> experiments\n"
     "EXP11 = EXPERIMENTS / \"11-link-binding\"\n"),
    # 00's doclet and index gained a helper after the pin (JavaSymbols); compile it too.
    ("rote11i/jvm.py",
     "(\"RoteIndex.java\", \"RoteDoclet.java\", \"Json.java\")]\n",
     "(\"RoteIndex.java\", \"RoteDoclet.java\", \"Json.java\", \"JavaSymbols.java\")]  # rote15 snapshot\n"),
)
L11_PIN = "9dd1884f53b95178a72b4437fa96676043d5e8c0"  # was c6b646b


def _git(*args):
    return subprocess.run(["git", *args], cwd=common.REPO, capture_output=True, check=True,
                          env={"PATH": os.environ.get("PATH", "")}).stdout


def iface_stamp():
    commit = _git("rev-parse", IFACE_PIN).decode().strip()
    tree = _git("rev-parse", f"{commit}:{IFACE_PATH}").decode().strip()
    return {"pin": commit, "interface_tree": tree,
            "patch": "\n".join(new.strip() for _, _, new in IFACE_PATCHES)}


def iface_snapshot():
    """Extract 11/interface at the pin into build/l11i (idempotent). Returns the stamp."""
    stamp = iface_stamp()
    sp = common.L11I / "stamp.json"
    if sp.is_file() and json.loads(sp.read_text()) == stamp:
        return stamp
    data = _git("archive", "--format=tar", stamp["pin"], IFACE_PATH)
    common.L11I.mkdir(parents=True, exist_ok=True)
    depth = len(Path(IFACE_PATH).parts)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for m in tar.getmembers():
            parts = Path(m.name).parts
            if len(parts) <= depth or not (m.isfile() or m.isdir()):
                continue
            dest = common.L11I.joinpath(*parts[depth:])
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.extractfile(m).read())
            os.chmod(dest, m.mode & 0o755 | 0o600)
    for rel, old, new in IFACE_PATCHES:
        pp = common.L11I / rel
        text = pp.read_text()
        if text.count(old) != 1:
            raise SystemExit(f"11/interface snapshot: text to patch in {rel} not found exactly once")
        pp.write_text(text.replace(old, new))
    common.save_json(sp, stamp)
    return stamp


def iface_build(ecos, log=print):
    """Run 11/interface's producer side in the snapshot unless already built at the pin."""
    stamp = iface_snapshot()
    done_p = common.L11I / "build" / "rote15-built.json"
    done = json.loads(done_p.read_text()) if done_p.is_file() else {}
    todo = [e for e in ecos if done.get(e) != stamp["interface_tree"]]
    if not todo:
        log(f"l11i: reusing 11/interface producer outputs at {stamp['pin'][:12]}")
        return stamp
    env = {k: v for k, v in os.environ.items()
           if k in common.AMBIENT_ENV or k.startswith(common.AMBIENT_PREFIXES)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    log(f"l11i: running 11/interface producer build at {stamp['pin'][:12]} for {', '.join(todo)} (niced)")
    subprocess.run(["nice", "-n", "10", sys.executable, "-B", "-m", "rote11i", "build",
                    "--only", ",".join(todo)], cwd=common.L11I, env=env, check=True)
    for e in todo:
        done[e] = stamp["interface_tree"]
    common.save_json(done_p, done)
    return stamp


def l11_check():
    """14's build/l11 must exist and be at L11_PIN."""
    sp = common.L11 / "stamp.json"
    common.require([sp, common.L11 / "build" / "build-summary.json"], common.MAKE["14"])
    st = json.loads(sp.read_text())
    if st.get("pin") != L11_PIN:
        raise SystemExit(f"14's build/l11 is at {st.get('pin')}, 15 expects {L11_PIN}; "
                         f"rebuild 14 at its committed pin: {common.MAKE['14']}")
    return st


def iface_modules():
    """11/interface's modules from the snapshot (bytecode writing disabled)."""
    import importlib
    common.import_path(common.L11I)
    return {m: importlib.import_module(f"rote11i.{m}")
            for m in ("harness", "paths", "jvm", "jvm_kotlin", "ts", "ts_sources", "ts_producer", "rust",
                      "rust_plan", "rust_scip", "rust_truth")}
