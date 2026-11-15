"""The operator's versioned support and retirement policy (FRESH-2, EVOLVE-3, DEC-7).

Loaded from config/support-v1.toml. Release numbers are a logical clock: the
policy states windows in releases, because exact durations are operator policy
(FRESH-2) and DEC-7 leaves them open.
"""

import tomllib

from . import paths
from .model import SPECS

POLICY = paths.CONFIG / "support-v1.toml"


class Policy:
    def __init__(self, data):
        self.data = data
        self.revision = data["revision"]
        self.schemas = data["schemas"]
        self.algorithms = data["algorithms"]
        self.key_schemes = set(data["key_schemes"])
        self.descriptors = set(data["descriptors"])
        self.toolchains = set(data.get("toolchains", ()))
        unknown = set(self.schemas) - set(SPECS)
        if unknown:
            raise SystemExit(f"support policy names unknown schemas: {sorted(unknown)}")

    @classmethod
    def load(cls, path=POLICY):
        with open(path, "rb") as handle:
            return cls(tomllib.load(handle))

    def publish_problem(self, variant, release):
        if variant.descriptor not in self.descriptors:
            return "unsupported-descriptor"
        for scheme, toolchain, _ in variant.context:
            if scheme not in self.key_schemes:
                return "unsupported-key-scheme"
            if self.toolchains and toolchain not in self.toolchains:
                return "unsupported-toolchain"
        names = [n for _, n in variant.schemas] + [n for n, _ in variant.annotations]
        for name in names:
            entry = self.schemas.get(name)
            if entry is None or release < entry["introduced"]:
                return "unsupported-schema"
        for oid in variant.object_ids():
            entry = self.algorithms.get(oid.partition(":")[0])
            if entry is None or release < entry["introduced"]:
                return "unsupported-algorithm"
        return None

    def retire_not_before(self, kind, name):
        table = self.schemas if kind == "spec" else self.algorithms
        entry = table.get(name)
        return None if entry is None else entry.get("retire_not_before")

    def combinations(self):
        """Supported (schema set x algorithm x key scheme x toolchain) combinations."""
        return {"schemas": sorted(self.schemas), "algorithms": sorted(self.algorithms),
                "key_schemes": sorted(self.key_schemes), "toolchains": sorted(self.toolchains)}
