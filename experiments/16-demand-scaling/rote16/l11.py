"""Experiment 11 at a pinned commit: snapshot and JVM producer build (as 14 does).

11 is being extended concurrently (the Gradle-to-Maven/Elide migration), so
its working tree and `build/` are not stable inputs. `snapshot()` extracts
11's committed code at `PIN` into `build/l11/` (one path constant patched so
its inputs resolve to the real experiment 00), and `build()` re-runs 11's JVM
producer side there: intrinsic shards, interface tables, client inputs and
pairwise tables. The demand store (`store.py`) re-cuts those shards.
"""

import importlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

from . import common

PIN = "9dd1884f53b95178a72b4437fa96676043d5e8c0"  # 11 classpath soundness fix + classpath tables (was c6b646b); Maven/Elide corpus v3 + pairwise skip (was 43fe325)
PIN_PATHS = ("experiments/11-link-binding/rote11", "experiments/11-link-binding/config",
             "experiments/11-link-binding/pyproject.toml")
PATCH = ("EXPERIMENTS = HERE.parent\n",
         "EXPERIMENTS = HERE.parents[2]  # rote16 snapshot: build/l11 -> experiments\n")


def _git(*args):
    return subprocess.run(["git", *args], cwd=common.REPO, capture_output=True, check=True,
                          env={"PATH": os.environ.get("PATH", "")}).stdout


def snapshot():
    tree = _git("rev-parse", f"{PIN}:experiments/11-link-binding/rote11").decode().strip()
    stamp_path = common.L11 / "stamp.json"
    stamp = {"pin": PIN, "rote11_tree": tree, "patch": PATCH[1].strip()}
    if stamp_path.is_file() and json.loads(stamp_path.read_text()) == stamp:
        return stamp
    data = _git("archive", "--format=tar", PIN, *PIN_PATHS)
    common.L11.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for m in tar.getmembers():
            parts = Path(m.name).parts
            if len(parts) < 3 or not (m.isfile() or m.isdir()):
                continue
            dest = common.L11.joinpath(*parts[2:])
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.extractfile(m).read())
    cpath = common.L11 / "rote11" / "common.py"
    text = cpath.read_text()
    if text.count(PATCH[0]) != 1:
        raise SystemExit("11 snapshot: path constant to patch not found exactly once")
    cpath.write_text(text.replace(PATCH[0], PATCH[1]))
    stamp_path.write_text(json.dumps(stamp, indent=1, sort_keys=True))
    return stamp


def build(log=print):
    stamp = snapshot()
    summ = common.L11_BUILD / "build-summary.json"
    done = json.loads(summ.read_text()) if summ.is_file() else {}
    if (done.get("jvm") or {}).get("_rote16_pin") == PIN:
        log(f"l11: reusing 11's JVM producer outputs at {PIN[:12]}")
        return stamp
    # As 14: the allowlist without HOME (11 sets its own HOME for its tools; mise
    # locates the pinned JDK for pairwise tables from the account).
    env = {k: v for k, v in os.environ.items() if k in common.ENV_ALLOW or k.startswith("LC_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    log(f"l11: running 11's JVM producer build at {PIN[:12]} (niced)")
    subprocess.run(["nice", "-n", "10", sys.executable, "-m", "rote11", "build", "--only", "jvm"],
                   cwd=common.L11, env=env, check=True)
    done = json.loads(summ.read_text())
    done["jvm"]["_rote16_pin"] = PIN
    summ.write_text(json.dumps(done, indent=1, sort_keys=True))
    return stamp


def modules():
    sys.dont_write_bytecode = True
    if str(common.L11) not in sys.path:
        sys.path.insert(0, str(common.L11))
    return {"jvm": importlib.import_module("rote11.jvm"), "common": importlib.import_module("rote11.common"),
            "jvm_kotlin": importlib.import_module("rote11.jvm_kotlin")}


def clients():
    return sorted((common.L11_BUILD / "jvm" / "clients").glob("*.json.zst"))
