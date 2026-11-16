"""Cold queries through a closure manifest, with a modeled network.

The query semantics are experiment 12's (and so 00's): the same captured
queries, scopes and expected answers. What changes is where routing comes
from: the closure manifest already holds every instance's verified
directory, so a declaration or references lookup is one round trip (the leaf
pages, fetched in parallel), and a prefix lookup is one round trip to the
merged name pages (tier 1 / cached manifest) or to each scope instance's own
name leaves (tier-3 manifests have no merged index).

Local work is measured (Python, single thread, pages read with F_NOCACHE,
verified, decompressed, decoded, looked up); the network is modeled:
latency = local + round trips x RTT + bytes / bandwidth.
"""

import bisect
import hashlib
import json
import struct
import time

PROOF_HASH = 32


def route(firsts, k, prefix):
    """12's routing: pages that may hold k exactly, or any key starting with k."""
    n_le = bisect.bisect_right(firsts, k)
    out = []
    if not prefix:
        if n_le > 0:
            out.append(n_le - 1)
        return out
    j = n_le
    if n_le > 0:
        out.append(n_le - 1)
    while j < len(firsts) and firsts[j].startswith(k):
        out.append(j)
        j += 1
    return out


class Phases:
    __slots__ = ("bytes", "pages", "rtt", "local_s")

    def __init__(self):
        self.bytes = 0
        self.pages = 0
        self.rtt = 0
        self.local_s = 0.0


class Client:
    def __init__(self, store, cm, name_pages=None):
        self.store = store
        self.cm = cm
        self.name_pages = name_pages
        self.cache = {}
        self.by_digest = {}
        for i, inst in enumerate(cm["header"]["instances"]):
            for o in inst["objects"].values():
                self.by_digest.setdefault(o["digest"], i)

    def reset(self):
        self.cache.clear()

    # -- pages
    def leaf(self, digest, lid, ph):
        key = (digest, lid)
        if key in self.cache:
            return self.cache[key]
        rm = self.cm["releases"][digest]
        page = self.store.page_bytes(digest, lid)
        proof = self.store.proof(digest, lid)        # server side
        ph.bytes += len(page) + PROOF_HASH * len(proof)
        ph.pages += 1
        if not self.store.lay.verify(page, lid, rm["meta"]["n_pages"], proof, rm["merkle_root"]):
            raise ValueError("leaf page fails verification")
        ents = self.store.lay.decode_entries(self.store.decompress(page))
        self.cache[key] = ents
        return ents

    def name_page(self, i, ph):
        key = ("names", i)
        if key in self.cache:
            return self.cache[key]
        page = self.name_pages[i]
        ph.bytes += len(page)
        ph.pages += 1
        if hashlib.sha256(page).hexdigest() != self.cm["header"]["name_index"][i][1]:
            raise ValueError("name page fails verification")
        ents = self.store.lay.decode_entries(self.store.decompress(page))
        self.cache[key] = ents
        return ents

    def leaves(self, digest, section, k, prefix):
        dirs = self.cm["releases"][digest]["dirs"].get(section) or []
        firsts = [d[0] for d in dirs]
        return [dirs[j][1] for j in route(firsts, k, prefix)]

    # -- operations
    def answer(self, op, arg, scope, ph, merged=True):
        t0 = time.perf_counter()
        try:
            return self._answer(op, arg, scope, ph, merged)
        finally:
            ph.local_s += time.perf_counter() - t0

    def _answer(self, op, arg, scope, ph, merged):
        objs = self.store.objects
        if op == "declaration":
            dg = objs[scope[0][1]]
            name = arg.encode()
            found = None
            ls = self.leaves(dg, "decl", name, False)
            for lid in ls:
                ents = self.leaf(dg, lid, ph)
                ks = [e[0] for e in ents]
                i = bisect.bisect_left(ks, name)
                if i < len(ks) and ks[i] == name:
                    found = json.loads(ents[i][1])
            ph.rtt = 1 if ls else 0
            return found
        if op == "prefix":
            p = arg.encode()
            hits = []
            if merged and self.name_pages is not None:
                want = {}
                for label, rel in scope:
                    want[self.by_digest[objs[rel]]] = label
                firsts = self.cm["name_firsts"]
                idxs = route(firsts, p, True)
                for i in idxs:
                    ents = self.name_page(i, ph)
                    ks = [e[0] for e in ents]
                    j = bisect.bisect_left(ks, p)
                    while j < len(ks) and ks[j].startswith(p):
                        k = ks[j]
                        inst = struct.unpack("<H", k[-2:])[0]
                        if inst in want:
                            _, path, kind = k[:-3].decode().split("\0")
                            hits.append([want[inst], path, kind])
                        j += 1
                ph.rtt = 1 if idxs else 0
            else:
                fetched = False
                for label, rel in scope:
                    dg = objs[rel]
                    for lid in self.leaves(dg, "name", p, True):
                        fetched = True
                        ents = self.leaf(dg, lid, ph)
                        ks = [e[0] for e in ents]
                        j = bisect.bisect_left(ks, p)
                        while j < len(ks) and ks[j].startswith(p):
                            _, path, kind = ks[j].decode().split("\0")
                            hits.append([label, path, kind])
                            j += 1
                ph.rtt = 1 if fetched else 0
            hits.sort()
            return hits
        # references
        key = self.store.lay.ref_key(arg)
        hits, missing, fetched = [], [], False
        for label, rel in scope:
            if rel is None:
                missing.append(label)
                continue
            dg = objs[rel]
            if not self.cm["releases"][dg]["meta"].get("has_refs"):
                missing.append(label)
                continue
            for lid in self.leaves(dg, "ref", key, False):
                fetched = True
                ents = self.leaf(dg, lid, ph)
                ks = [e[0] for e in ents]
                i = bisect.bisect_left(ks, key)
                if i < len(ks) and ks[i] == key:
                    for o in json.loads(ents[i][1]):
                        hits.append([label, o[0], o[1], o[2], o[3]])
        ph.rtt = 1 if fetched else 0
        if missing:
            return {"refused": "facts not produced", "units": sorted(missing)}
        hits.sort()
        return hits


def modeled_ms(local_s, rtt, nbytes, profile):
    return 1000.0 * local_s + rtt * profile["rtt_ms"] + nbytes * 8 / (profile["mbit_s"] * 1e3)
