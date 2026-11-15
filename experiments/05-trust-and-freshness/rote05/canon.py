"""Placeholder canonical encoding and digests.

`placeholder-json-v0`: UTF-8 JSON, sorted keys, no insignificant whitespace.
It stands in for the undecided wire format (DEC-1) and canonical Bebop
predicate; byte counts are placeholder bytes. Digests are SHA-256 (hashlib):
TRUST-12 fixes SHA-256 for artifacts; BindingRecordId's algorithm waits on DEC-2.
"""

import base64
import hashlib
import json

ENCODING = "placeholder-json-v0"
HASH = "sha256"


def enc(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def dec(b: bytes):
    return json.loads(b.decode("utf-8"))


def sha256(b: bytes) -> bytes:
    return hashlib.sha256(b).digest()


def hexdigest(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def b64e(b: bytes) -> str:
    return base64.standard_b64encode(b).decode()


def b64d(s: str) -> bytes:
    return base64.b64decode(s.encode(), validate=True)
