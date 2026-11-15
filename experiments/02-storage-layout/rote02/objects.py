"""Pluggable object encoding and content hash, each with a recorded identity.

Neither is a candidate. The codec is experiment 01's decision and the hash is
DEC-2's. Until they exist, every byte count in this experiment is measured in
`placeholder-json-v0` and every ObjectId uses `sha256-placeholder`. Counts of
objects, requests, round trips, records and rewritten objects do not depend on
the encoding; byte totals do, and are reported only as placeholder bytes.

To plug in a codec from 01: add a class with the same four members and register
it in ENCODINGS, then name it in config/evaluation-*.toml. Its id becomes part of
every layout's profile identity, so roots under different encodings never
collide.
"""

import hashlib
import json


def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class PlaceholderJson:
    """Canonical JSON: sorted object keys, no whitespace, UTF-8. Not a codec claim."""

    id = "placeholder-json-v0"

    @staticmethod
    def encode(header, body):
        return canonical_json([header, body])

    @staticmethod
    def decode(data):
        header, body = json.loads(data)
        return header, body

    @staticmethod
    def row_size(key, value):
        """Exact encoding input for byte-aware cuts (STORE-4): one canonical row."""
        return len(canonical_json([key, value]))


class Sha256Placeholder:
    """SHA-256 with an algorithm tag (MODEL-15). BLAKE3 is not in the stdlib."""

    id = "sha256-placeholder"

    @staticmethod
    def digest(data):
        return "sha256:" + hashlib.sha256(data).hexdigest()


ENCODINGS = {PlaceholderJson.id: PlaceholderJson}
HASHES = {Sha256Placeholder.id: Sha256Placeholder}
