"""Load and validate the versioned evaluation contract."""

import hashlib
import tomllib

from . import paths
from .layout import Layout

DEFAULT = paths.CONFIG / "evaluation-v1.toml"


def load(path=DEFAULT):
    raw = path.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["_sha256"] = hashlib.sha256(raw).hexdigest()
    cfg["_path"] = path.name
    if cfg.get("status") not in ("draft", "frozen"):
        raise SystemExit(f"{path.name}: status must be draft or frozen")
    return cfg


def layouts(cfg, hit=None):
    seen = {}
    out = []
    for p in cfg["layouts"]:
        if p["id"] in seen:
            raise SystemExit(f"duplicate layout id {p['id']}: an identity cannot be reused")
        profile = {k: v for k, v in p.items() if k not in ("role", "simplicity")}
        lay = Layout(profile, cfg["limits"], cfg["encoding"]["id"], cfg["encoding"]["hash"], hit)
        lay.role = p.get("role", "")
        lay.simplicity = p.get("simplicity", 99)
        seen[p["id"]] = lay.identity
        out.append(lay)
    return out
