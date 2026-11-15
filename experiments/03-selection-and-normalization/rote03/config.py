"""Load and validate the versioned evaluation contract."""

import hashlib
import tomllib

from . import paths
from .tree import Profile

DEFAULT = paths.CONFIG / "evaluation-v1.toml"


def load(path=DEFAULT):
    raw = path.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["_sha256"] = hashlib.sha256(raw).hexdigest()
    cfg["_path"] = path.name
    if cfg.get("status") not in ("draft", "frozen"):
        raise SystemExit(f"{path.name}: status must be draft or frozen")
    ops = {w["op"] for w in cfg["workloads"]}
    if not ops <= {"decl", "prefix", "refs"}:
        raise SystemExit(f"{path.name}: unknown workload op in {sorted(ops)}")
    return cfg


def profile(cfg):
    return Profile(cfg["layout"], cfg["encoding"]["id"], cfg["encoding"]["hash"])
