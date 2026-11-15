"""Ed25519 signing identities via the pinned `cryptography` package.

A key identity is the SHA-256 of the raw 32-byte public key. Test keys are
either random (written under build/keys by `make build`) or derived from a
seed label for reproducible fixtures. None is a real secret.
"""

import hashlib
import os

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

ALG = "ed25519"


def key_id(raw_pub: bytes) -> str:
    return hashlib.sha256(raw_pub).hexdigest()


class Signer:
    def __init__(self, priv: Ed25519PrivateKey, label: str = ""):
        self._priv = priv
        self.label = label
        self.raw_pub = priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.kid = key_id(self.raw_pub)

    def sign(self, msg: bytes) -> bytes:
        return self._priv.sign(msg)

    def pem(self) -> bytes:
        return self._priv.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption())

    def __repr__(self):
        return f"Signer({self.label}:{self.kid[:8]})"


def seeded(label: str, seed: int | str = 0) -> Signer:
    sk = hashlib.sha256(f"rote05-test-key|{seed}|{label}".encode()).digest()
    return Signer(Ed25519PrivateKey.from_private_bytes(sk), label)


def random_signer(label: str) -> Signer:
    return Signer(Ed25519PrivateKey.from_private_bytes(os.urandom(32)), label)


def load_pem(data: bytes, label: str) -> Signer:
    k = serialization.load_pem_private_key(data, password=None)
    if not isinstance(k, Ed25519PrivateKey):
        raise ValueError(f"{label}: not an Ed25519 key")
    return Signer(k, label)


def verify(raw_pub: bytes, sig: bytes, msg: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(raw_pub).verify(sig, msg)
        return True
    except (InvalidSignature, ValueError):
        return False
