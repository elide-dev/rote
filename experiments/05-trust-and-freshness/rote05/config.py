"""Load and validate the versioned evaluation contract."""

import hashlib
import tomllib

from . import paths

DEFAULT = paths.CONFIG / "evaluation-v1.toml"
CAND_FIELDS = {"id", "status_validity_h", "checkpoint_interval_min", "checkpoint_validity_h",
               "stale_grace_h", "renew_fraction", "refresh_fraction", "witnesses",
               "witness_threshold", "inclusion_on_renewal"}


def load(path=DEFAULT):
    raw = path.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["_sha256"] = hashlib.sha256(raw).hexdigest()
    cfg["_path"] = path.name
    if cfg.get("status") not in ("draft", "frozen"):
        raise SystemExit(f"{path.name}: status must be draft or frozen")
    ids = set()
    for c in cfg["candidates"]:
        missing = CAND_FIELDS - set(c)
        if missing:
            raise SystemExit(f"{path.name}: candidate {c.get('id')} lacks {sorted(missing)}")
        if c["id"] in ids:
            raise SystemExit(f"{path.name}: duplicate candidate {c['id']}")
        ids.add(c["id"])
        if not 0 < c["renew_fraction"] < 1 or not 0 < c["refresh_fraction"] < 1:
            raise SystemExit(f"{path.name}: {c['id']}: fractions must be in (0, 1)")
    return cfg
