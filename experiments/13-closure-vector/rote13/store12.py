"""Read-only access to experiment 12's paged store (`rote12-paged-v1`, dictionary variant).

12's per-release objects are this experiment's shards: their release roots
(H(compressed per-release manifest)) are the trusted, signed-root stand-ins;
their directory and leaf pages are what closure manifests point into. 12's own
layout module (entry encoding, cuts, Merkle tree) is imported read-only so the
two experiments cannot drift apart.
"""

import fcntl
import hashlib
import json
import os
import struct
import sys
from compression import zstd

from . import common

VARIANT = "paged-dict"
F_NOCACHE = 48  # macOS fcntl: do not keep this file's reads in the buffer cache


def layout():
    sys.dont_write_bytecode = True
    if str(common.EXP12) not in sys.path:
        sys.path.insert(0, str(common.EXP12))
    from rote12 import layout as lay  # noqa: PLC0415
    return lay


def require(ecos=common.ECOSYSTEMS):
    need = []
    for eco in ecos:
        need += [common.EXP12 / "build" / "store" / eco / VARIANT / "index.json",
                 common.EXP12 / "build" / "store" / eco / "dict.zdict",
                 common.EXP12 / "build" / "workload" / f"{eco}.json.zst"]
    common.require(need, "make -C experiments/12-shard-layout build")


class Store:
    """One ecosystem's paged store: index, page reads, page hashes, proofs."""

    def __init__(self, eco):
        self.eco = eco
        base = common.EXP12 / "build" / "store" / eco
        self.index = json.loads((base / VARIANT / "index.json").read_text())
        self.objects = self.index["objects"]          # relpath -> shard digest
        self.shards = self.index["shards"]            # digest -> {manifest, pages, n_leaf_pages, root}
        self.dict_bytes = (base / "dict.zdict").read_bytes()
        self.zdict = zstd.ZstdDict(self.dict_bytes)
        self.path = base / VARIANT / "pages.bin"
        self.fd = os.open(self.path, os.O_RDONLY)
        self.lay = layout()
        self._levels = {}

    def close(self):
        os.close(self.fd)

    def nocache(self, on=True):
        try:
            fcntl.fcntl(self.fd, F_NOCACHE, 1 if on else 0)
        except OSError:
            pass

    def read(self, off_len):
        off, n = off_len
        return os.pread(self.fd, n, off)

    def manifest_bytes(self, digest):
        return self.read(self.shards[digest]["manifest"])

    def page_bytes(self, digest, i):
        return self.read(self.shards[digest]["pages"][i])

    def decompress(self, data):
        return zstd.decompress(data, zstd_dict=self.zdict)

    def entries(self, data):
        return self.lay.decode_entries(self.decompress(data))

    def levels(self, digest):
        """Server side: the shard's Merkle levels over its compressed pages."""
        lv = self._levels.get(digest)
        if lv is None:
            pages = [self.page_bytes(digest, i) for i in range(len(self.shards[digest]["pages"]))]
            lv = self.lay.merkle_levels([self.lay.leaf_hash(p) for p in pages])
            self._levels[digest] = lv
        return lv

    def proof(self, digest, i):
        return self.lay.proof(self.levels(digest), i)

    def decoded_manifest(self, digest):
        """(meta, {section: [(first key, dir page id)]}) of a shard's own manifest."""
        ents = self.entries(self.manifest_bytes(digest))
        meta = json.loads(ents[0][1])
        secs = {}
        for k, v in ents[1:]:
            sec, _, first = k[2:].partition(b"\0")
            secs.setdefault(sec.decode(), []).append((first, struct.unpack("<I", v)[0]))
        return meta, secs


def release_root(manifest):
    return hashlib.sha256(manifest).digest()
