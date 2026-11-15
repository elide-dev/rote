"""Deterministic boundary rules and incremental re-cutting.

Every rule here is stateless across groups: whether a group ends after record i
depends only on the records from the group's first record through i. No rule
looks ahead. That property is what makes `recut` exact: once a fresh cut lands
on the first key of an unchanged old group, every later group is identical.

Rules (STORE-3, STORE-4):
  fixed-count  end when the group has `max` records. The positional reference.
  key-hash     end after a record whose profile-fixed key hash has `bits` low
               zero bits, once the group has `min` records; force at `max`.
  byte-aware   end after a hashing record once the group has `min_bytes`; force
               at `max_bytes` or `max_records`. A row larger than `max_bytes`
               ends its group immediately (oversized-row rule); the profile's
               object cap must exceed max_bytes + max_row_bytes.
"""

import bisect
import hashlib

CUT_SALT = b"rote02-cut-v0\x00"


def key_hash(key):
    return int.from_bytes(hashlib.sha256(CUT_SALT + key.encode()).digest()[:8], "big")


def hits(key, bits):
    return key_hash(key) & ((1 << bits) - 1) == 0


class Rule:
    def __init__(self, spec, hit=None):
        self.spec = dict(spec)
        self.kind = spec["rule"]
        self.hit = hit or (lambda key: hits(key, self.spec["bits"]))
        if self.kind == "fixed-count":
            self.max = spec["max"]
        elif self.kind == "key-hash":
            self.min, self.max = spec["min"], spec["max"]
            if not 1 <= self.min <= self.max:
                raise ValueError(f"bad clamps {spec}")
        elif self.kind == "byte-aware":
            self.min_bytes, self.max_bytes = spec["min_bytes"], spec["max_bytes"]
            self.max = spec["max_records"]
        else:
            raise ValueError(f"unknown cut rule {self.kind}")

    @property
    def max_count(self):
        return self.max

    def next_end(self, keys, size, start):
        """Exclusive end of the group that starts at `start`."""
        n = len(keys)
        if self.kind == "fixed-count":
            return min(start + self.max, n)
        if self.kind == "key-hash":
            for i in range(start, n):
                count = i - start + 1
                if count >= self.max or (count >= self.min and self.hit(keys[i])):
                    return i + 1
            return n
        acc = 0
        for i in range(start, n):
            acc += size(i)
            count = i - start + 1
            if count >= self.max or acc >= self.max_bytes or \
                    (acc >= self.min_bytes and self.hit(keys[i])):
                return i + 1
        return n

    def cut(self, keys, size=None):
        groups, i = [], 0
        while i < len(keys):
            e = self.next_end(keys, size, i)
            groups.append((i, e))
            i = e
        return groups


def recut(rule, keys, size, old_firsts, old_lens, dirty_keys):
    """Cut `keys` reusing unchanged old groups.

    old_firsts/old_lens describe the previous cut of the previous keys. A key
    in `dirty_keys` (inserted, deleted, or changed) dirties the old group whose
    interval holds it. Returns (groups, fresh_records), where each group is
    (start, end, old_index or None) and fresh_records counts records the rule
    had to examine again.
    """
    dirty = [False] * len(old_firsts)
    for d in dirty_keys:
        if old_firsts:
            dirty[max(bisect.bisect_right(old_firsts, d) - 1, 0)] = True
    first_index = {k: i for i, k in enumerate(old_firsts)}
    out, i, fresh, n = [], 0, 0, len(keys)
    while i < n:
        h = first_index.get(keys[i])
        if h is not None and not dirty[h] and i + old_lens[h] <= n:
            out.append((i, i + old_lens[h], h))
            i += old_lens[h]
            continue
        e = rule.next_end(keys, size, i)
        fresh += e - i
        out.append((i, e, None))
        i = e
    return out, fresh
