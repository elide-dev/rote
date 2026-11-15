"""RFC 9162 §2.1 Merkle tree hash, inclusion and consistency proofs (SHA-256).

Rote does not claim CT wire compatibility; it reuses the tree algorithm
(`rfc9162-sha256`). The log keeps every complete perfect subtree, so append is
O(log n) and any MTH(D[lo:hi]) the RFC's recursive split needs is O(log^2 n).
Verification follows the RFC's iterative algorithms literally; the tests check
generation and verification against a brute-force recursive MTH.
"""

import hashlib

ALG = "rfc9162-sha256"


def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


EMPTY_ROOT = hashlib.sha256(b"").digest()


def _split(n):
    k = 1
    while k << 1 < n:
        k <<= 1
    return k


class Log:
    def __init__(self):
        self.levels = [[]]      # levels[h][i] = hash of perfect subtree [i*2^h, (i+1)*2^h)
        self.leaves = []        # leaf data, kept to serve tiles / count bytes

    @property
    def size(self):
        return len(self.levels[0])

    def append(self, data: bytes) -> int:
        idx = self.size
        self.leaves.append(data)
        h = leaf_hash(data)
        self.levels[0].append(h)
        lvl, i = 0, idx
        while i & 1:
            if len(self.levels) <= lvl + 1:
                self.levels.append([])
            h = node_hash(self.levels[lvl][i - 1], h)
            self.levels[lvl + 1].append(h)
            lvl, i = lvl + 1, i >> 1
        return idx

    def _sub(self, lo, hi):
        n = hi - lo
        if n == 1:
            return self.levels[0][lo]
        if n & (n - 1) == 0 and lo % n == 0:
            h = n.bit_length() - 1
            if h < len(self.levels) and lo // n < len(self.levels[h]):
                return self.levels[h][lo // n]
        k = _split(n)
        return node_hash(self._sub(lo, lo + k), self._sub(lo + k, hi))

    def root(self, n=None):
        n = self.size if n is None else n
        if not 0 <= n <= self.size:
            raise ValueError("tree size out of range")
        return EMPTY_ROOT if n == 0 else self._sub(0, n)

    def inclusion(self, m, n=None):
        n = self.size if n is None else n
        if not 0 <= m < n <= self.size:
            raise ValueError("inclusion out of range")
        return self._path(m, 0, n)

    def _path(self, m, lo, hi):
        n = hi - lo
        if n == 1:
            return []
        k = _split(n)
        if m < k:
            return self._path(m, lo, lo + k) + [self._sub(lo + k, hi)]
        return self._path(m - k, lo + k, hi) + [self._sub(lo, lo + k)]

    def consistency(self, m, n=None):
        n = self.size if n is None else n
        if not 0 <= m <= n <= self.size:
            raise ValueError("consistency out of range")
        if m == 0 or m == n:
            return []
        return self._subproof(m, 0, n, True)

    def _subproof(self, m, lo, hi, b):
        n = hi - lo
        if m == n:
            return [] if b else [self._sub(lo, hi)]
        k = _split(n)
        if m <= k:
            return self._subproof(m, lo, lo + k, b) + [self._sub(lo + k, hi)]
        return self._subproof(m - k, lo + k, hi, False) + [self._sub(lo, lo + k)]


def verify_inclusion(leaf_data: bytes, index: int, size: int, path, root: bytes) -> bool:
    if index >= size or index < 0:
        return False
    fn, sn, r = index, size - 1, leaf_hash(leaf_data)
    for p in path:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            r = node_hash(p, r)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            r = node_hash(r, p)
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == root


def verify_consistency(first: int, second: int, first_root: bytes, second_root: bytes,
                       proof) -> bool:
    if first < 0 or second < first:
        return False
    if first == second:
        return not proof and first_root == second_root
    if first == 0:
        return not proof     # every tree extends the empty tree
    proof = list(proof)
    if first & (first - 1) == 0:
        proof = [first_root] + proof
    if not proof:
        return False
    fn, sn = first - 1, second - 1
    while fn & 1:
        fn >>= 1
        sn >>= 1
    fr = sr = proof[0]
    for c in proof[1:]:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            fr = node_hash(c, fr)
            sr = node_hash(c, sr)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            sr = node_hash(sr, c)
        fn >>= 1
        sn >>= 1
    return fr == first_root and sr == second_root and sn == 0
