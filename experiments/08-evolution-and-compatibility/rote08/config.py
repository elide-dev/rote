"""Load the versioned evaluation contract (with its digest) and 00's corpus manifest."""

import hashlib
import tomllib

from . import paths

EVALUATION = paths.CONFIG / "evaluation-v1.toml"


def _load(path):
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode())
    data["_path"] = str(path.relative_to(paths.HERE))
    data["_sha256"] = hashlib.sha256(raw).hexdigest()
    return data


def evaluation():
    return _load(EVALUATION)


def digest_of(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def corpus_00():
    """Experiment 00's corpus manifest (read-only): {project id: (name, version, checksum, configs)}."""
    with paths.EXP00_CORPUS.open("rb") as handle:
        data = tomllib.load(handle)
    out = {}
    for p in data["project"]:
        out[f"{p['name']}-{p['version']}"] = {
            "name": p["name"], "version": p["version"], "checksum": p["checksum"],
            "configs": {c["id"]: c for c in p["config"]}}
    return out
