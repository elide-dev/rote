"""Canonical leaf encoder and the logical query oracle.

The encoder writes strict Bebop 2026 bytes for the two leaf roots of
schema/leaves-v1.json from the wire rules (fixed-width little-endian integers,
length-prefixed NUL-terminated strings, count-prefixed arrays, the indexed
message with minimal boundary width, bitmask directory and trailer byte), the
same rules experiment 01's independent encoder takes from truffledata's
gen.py. It shares no code with the Rust reader under test.

The oracle answers queries from logical rows (strings and integers), never
from encoded bytes, using experiment 00's answer semantics.
"""

import hashlib
import struct

MAX_COUNT = 1 << 20
REF_FIELDS = ("dictionary", "file", "line", "col", "len", "target")
EXPORT_FIELDS = ("dictionary", "name", "path", "kind")


def u8(v):
    return struct.pack("<B", v)


def u16(v):
    return struct.pack("<H", v)


def u32(v):
    return struct.pack("<I", v)


def string(s):
    b = s.encode("utf-8")
    return u32(len(b)) + b + b"\0"


def u32_array(values):
    return u32(len(values)) + struct.pack(f"<{len(values)}I", *values)


def message(fields):
    """Indexed message. fields: [(tag, bytes)] in ascending tag order, tags <= 8.

    Tags <= 8 always take the one-byte bitmask directory (kind 4) when any field
    is present, and no directory (kind 0) when none is.
    """
    tags = [t for t, _ in fields]
    assert tags == sorted(set(tags)) and all(1 <= t <= 8 for t in tags)
    payload = b"".join(b for _, b in fields)
    code = 0 if len(payload) <= 0xFF else 1 if len(payload) <= 0xFFFF else 2
    width = (u8, u16, u32)[code]
    starts, at = [], 0
    for _, b in fields:
        starts.append(at)
        at += len(b)
    boundaries = b"".join(width(s) for s in starts[1:])
    if not fields:
        kind, directory = 0, b""
    else:
        mask = 0
        for t in tags:
            mask |= 1 << (t - 1)
        kind, directory = 4, u8(mask)
    content = payload + boundaries + directory + u8(kind << 2 | code)
    return u32(len(content)) + content


def dictionary(strings):
    """Canonical set<string>: distinct entries in encoded-byte order (ENC-6).

    Returns (encoded field bytes, {string: index}). Encoded order compares the
    little-endian length prefix first, so it is not UTF-8 or length order.
    """
    encoded = sorted({string(s): s for s in strings}.items())
    if len(encoded) > MAX_COUNT:
        raise ValueError("dictionary exceeds count limit")
    index = {s: i for i, (_, s) in enumerate(encoded)}
    return u32(len(encoded)) + b"".join(e for e, _ in encoded), index


def ref_rows_sorted(rows):
    return sorted(rows, key=lambda r: (r[0], r[1], r[2], r[3], r[4]))


def encode_ref_leaf(rows):
    """rows: [(file, line, col, len, target)] already in row order."""
    if len(rows) > MAX_COUNT:
        raise ValueError("leaf exceeds row limit")
    dict_bytes, ids = dictionary([r[0] for r in rows] + [r[4] for r in rows])
    cols = [dict_bytes,
            u32_array([ids[r[0]] for r in rows]),
            u32_array([r[1] for r in rows]),
            u32_array([r[2] for r in rows]),
            u32_array([r[3] for r in rows]),
            u32_array([ids[r[4]] for r in rows])]
    return message(list(enumerate(cols, start=1)))


def export_name(path):
    return path.rsplit("::", 1)[-1]


def export_rows_sorted(rows):
    """rows: [(path, kind)] -> [(path, kind)] in (path, kind) order, unique."""
    out = sorted(set(rows))
    if len(out) != len(rows):
        raise ValueError("duplicate export key")
    return out


def encode_export_leaf(rows):
    """rows: [(path, kind)] already in row order. The name column is derived."""
    if len(rows) > MAX_COUNT:
        raise ValueError("leaf exceeds row limit")
    names = [export_name(p) for p, _ in rows]
    dict_bytes, ids = dictionary(names + [p for p, _ in rows] + [k for _, k in rows])
    cols = [dict_bytes,
            u32_array([ids[n] for n in names]),
            u32_array([ids[p] for p, _ in rows]),
            u32_array([ids[k] for _, k in rows])]
    return message(list(enumerate(cols, start=1)))


def ref_leaf_size(rows):
    """Exact encoded size without encoding (used to cut byte-bounded leaves)."""
    strings = {r[0] for r in rows} | {r[4] for r in rows}
    payload = 4 + sum(len(s.encode()) + 5 for s in strings) + 5 * (4 + 4 * len(rows))
    code_width = 1 if payload <= 0xFF else 2 if payload <= 0xFFFF else 4
    return 4 + payload + 5 * code_width + 1 + 1


def cut_by_bytes(rows, size_of, max_bytes):
    """Greedy byte-bounded cut in row order: each leaf holds as many rows as fit.

    A stand-in for experiment 02's byte-aware cut (4-32 KiB): same upper bound,
    no content-defined boundaries (this experiment never edits leaves). A single
    row larger than the bound becomes its own leaf. Returns lists of rows; an
    empty input gives one empty leaf so present-empty stays explicit.
    """
    if not rows:
        return [[]]
    leaves, start = [], 0
    while start < len(rows):
        lo, hi = start + 1, len(rows)
        # Largest end with size_of(rows[start:end]) <= max_bytes (size is monotone).
        if size_of(rows[start:hi]) <= max_bytes:
            end = hi
        else:
            end = lo
            while lo <= hi:
                mid = (lo + hi) // 2
                if size_of(rows[start:mid]) <= max_bytes:
                    end, lo = mid, mid + 1
                else:
                    hi = mid - 1
            end = max(end, start + 1)
        leaves.append(rows[start:end])
        start = end
    return leaves


def export_leaf_size(rows):
    names = [export_name(p) for p, _ in rows]
    strings = set(names) | {p for p, _ in rows} | {k for _, k in rows}
    payload = 4 + sum(len(s.encode()) + 5 for s in strings) + 3 * (4 + 4 * len(rows))
    code_width = 1 if payload <= 0xFF else 2 if payload <= 0xFFFF else 4
    return 4 + payload + 3 * code_width + 1 + 1


# ---------------------------------------------------------------- oracle

def answer_references(target, scope):
    """scope: [(crate, ref rows or None)] -> sorted (crate, file, line, col, len)."""
    hits = []
    for crate, rows in scope:
        for f, line, col, ln, t in rows or ():
            if t == target:
                hits.append((crate, f, line, col, ln))
    return sorted(hits)


def answer_prefix(prefix, scope):
    """scope: [(crate, export rows)] -> sorted (crate, path, kind)."""
    hits = []
    for crate, rows in scope:
        for path, kind in rows:
            if export_name(path).startswith(prefix):
                hits.append((crate, path, kind))
    return sorted(hits)


def answer_digest(hits):
    """Digest shared with the engine: fields joined by 0x1f, records by 0x1e."""
    text = "\x1e".join("\x1f".join(str(x) for x in h) for h in hits)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
