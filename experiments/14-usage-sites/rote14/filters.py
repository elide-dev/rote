"""Per-release target filters: an xor filter (8-bit fingerprints) and a Bloom filter.

Both are built over 64-bit key hashes, `key_hash(k) = first 8 bytes of
SHA-256(k)` read little endian, so the client hashes a query key once and
checks every candidate release's filter with integer arithmetic.

Xor8 (Graf and Lemire, "Xor Filters", 2020): three blocks of `L` one-byte
slots, `3L = floor(1.23 n) + 32`; a key maps to one slot per block and its
fingerprint is the XOR of the three slots. No false negatives; false-positive
rate 2^-8 for a non-member. Construction peels the 3-hypergraph and retries
with the next seed when peeling fails.

Serialized as `b"X8" | u32 seed | u32 L | 3L bytes` (little endian).

Bloom (for comparison): `m = bits_per_key * n` bits rounded up to a byte,
`k` probes by double hashing `h1 + i*h2 mod m` with `h1`, `h2` the two 32-bit
halves of the key hash. Serialized as `b"BF" | u8 k | u32 m | bytes`.
"""

import hashlib
import struct

MASK64 = (1 << 64) - 1


def key_hash(key):
    if isinstance(key, str):
        key = key.encode()
    return int.from_bytes(hashlib.sha256(key).digest()[:8], "little")


def _mix(h, seed):
    """splitmix64 finalizer of (h + seed)."""
    z = (h + seed * 0x9E3779B97F4A7C15) & MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
    return z ^ (z >> 31)


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & MASK64


def _reduce(x, n):
    return ((x & 0xFFFFFFFF) * n) >> 32


def _slots(h, seed, L):
    m = _mix(h, seed)
    fp = (m ^ (m >> 32)) & 0xFF
    return (_reduce(m, L), _reduce(_rotl(m, 21), L) + L, _reduce(_rotl(m, 42), L) + 2 * L, fp)


def xor8_build(hashes, max_seeds=64):
    """Serialized xor8 filter over distinct 64-bit hashes."""
    hashes = sorted(set(hashes))
    n = len(hashes)
    L = (int(1.23 * n) + 32 + 2) // 3
    cap = 3 * L
    for seed in range(1, max_seeds + 1):
        slots = [_slots(h, seed, L) for h in hashes]
        count = [0] * cap
        xmask = [0] * cap
        for i, (a, b, c, _) in enumerate(slots):
            for s in (a, b, c):
                count[s] += 1
                xmask[s] ^= i
        queue = [s for s in range(cap) if count[s] == 1]
        stack = []
        while queue:
            s = queue.pop()
            if count[s] != 1:
                continue
            i = xmask[s]
            stack.append((i, s))
            for t in slots[i][:3]:
                count[t] -= 1
                xmask[t] ^= i
                if count[t] == 1:
                    queue.append(t)
        if len(stack) != n:
            continue
        B = bytearray(cap)
        for i, s in reversed(stack):
            a, b, c, fp = slots[i]
            B[s] = fp ^ B[a] ^ B[b] ^ B[c] ^ B[s]
        return b"X8" + struct.pack("<II", seed, L) + bytes(B)
    raise ValueError("xor8 construction failed for every seed")


class Xor8:
    __slots__ = ("seed", "L", "B")

    def __init__(self, data):
        if data[:2] != b"X8":
            raise ValueError("not an xor8 filter")
        self.seed, self.L = struct.unpack_from("<II", data, 2)
        self.B = data[10:]
        if len(self.B) != 3 * self.L:
            raise ValueError("xor8 length mismatch")

    def __contains__(self, h):
        a, b, c, fp = _slots(h, self.seed, self.L)
        B = self.B
        return fp == B[a] ^ B[b] ^ B[c]


def bloom_build(hashes, bits_per_key=10, k=7):
    hashes = sorted(set(hashes))
    m = max(8, ((bits_per_key * len(hashes) + 7) // 8) * 8)
    bits = bytearray(m // 8)
    for h in hashes:
        h1, h2 = h & 0xFFFFFFFF, (h >> 32) | 1
        for i in range(k):
            p = (h1 + i * h2) % m
            bits[p >> 3] |= 1 << (p & 7)
    return b"BF" + struct.pack("<BI", k, m) + bytes(bits)


class Bloom:
    __slots__ = ("k", "m", "bits")

    def __init__(self, data):
        if data[:2] != b"BF":
            raise ValueError("not a bloom filter")
        self.k, self.m = struct.unpack_from("<BI", data, 2)
        self.bits = data[7:]
        if len(self.bits) * 8 != self.m:
            raise ValueError("bloom length mismatch")

    def __contains__(self, h):
        h1, h2 = h & 0xFFFFFFFF, (h >> 32) | 1
        m, bits = self.m, self.bits
        for i in range(self.k):
            p = (h1 + i * h2) % m
            if not bits[p >> 3] >> (p & 7) & 1:
                return False
        return True


def load(data):
    return Xor8(data) if data[:2] == b"X8" else Bloom(data)
