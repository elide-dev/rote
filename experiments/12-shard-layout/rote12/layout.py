"""The paged release layout (`rote12-paged-v1`): encoding, cuts, Merkle tree.

One *shard* is one producer object of experiment 00 (a release under one
profile: Rust/TS all parts; JVM an interface object or a references object).
It is re-cut into sections of sorted entries:

  decl  key = declaration key ("path|kind")           value = canonical JSON fact
  name  key = last path segment NUL path NUL kind      value = empty
  ref   key = head NUL sha256(target)[:8] target       value = JSON [[file,line,col,len],...]
  misc  key = "unresolved_exports"                     value = canonical JSON list

`head` is the target's first `|` field: the defining dependency (or `toolchain`,
`unresolved`, ...). References are thus partitioned by dependency, then by a hash
prefix of the symbolic target (plan 2.3); a references query routes to the one
leaf whose key range holds its target.

Every page is a sorted entry list: u32 count, then per entry u32 key length,
key, u32 value length, value (little endian). Leaf pages are cut greedily so
that the encoded page is at most `page_bytes` (an entry larger than that gets a
page of its own and is counted). A directory page lists (first key of leaf,
u32 leaf page id); directory pages are cut the same way. The manifest is one
more entry list: `meta` (canonical JSON) and, per section, `s:<section>NUL<first
key of directory page>` -> u32 directory page id.

Pages are numbered leaf pages first (section order decl, name, ref, misc), then
directory pages. Each page is compressed on its own (zstd, optionally with the
ecosystem dictionary). The Merkle tree is over the compressed pages in id
order: leaf node H(0x00 || page), inner node H(0x01 || left || right), an odd
last node promoted unchanged. The manifest's meta holds the tree root; the
release root is H(compressed manifest). A client that trusts the release root
verifies the manifest by one hash, then any page by its own hash plus a path of
ceil(log2 n) sibling hashes.
"""

import hashlib
import json
import struct

FORMAT = "rote12-paged-v1"
SECTIONS = ("decl", "name", "ref", "misc")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def h(data):
    return hashlib.sha256(data).digest()


# ------------------------------------------------------------------ entries

def encode_entries(entries):
    out = bytearray(struct.pack("<I", len(entries)))
    for k, v in entries:
        out += struct.pack("<I", len(k)) + k + struct.pack("<I", len(v)) + v
    return bytes(out)


def decode_entries(data):
    (n,) = struct.unpack_from("<I", data, 0)
    pos, out = 4, []
    for _ in range(n):
        (kl,) = struct.unpack_from("<I", data, pos)
        k = data[pos + 4:pos + 4 + kl]
        pos += 4 + kl
        (vl,) = struct.unpack_from("<I", data, pos)
        v = data[pos + 4:pos + 4 + vl]
        pos += 4 + vl
        out.append((bytes(k), bytes(v)))
    if pos != len(data):
        raise ValueError("trailing bytes")
    return out


def entry_size(k, v):
    return 8 + len(k) + len(v)


def cut(entries, page_bytes):
    """Greedy byte-bounded cut of sorted entries. Returns (pages, oversize count)."""
    pages, cur, size, oversize = [], [], 4, 0
    for k, v in entries:
        s = entry_size(k, v)
        if cur and size + s > page_bytes:
            pages.append(cur)
            cur, size = [], 4
        cur.append((k, v))
        size += s
        if len(cur) == 1 and size > page_bytes:
            oversize += 1
    if cur:
        pages.append(cur)
    return pages, oversize


# ------------------------------------------------------------------ section keys

def name_of(path):
    return path.rsplit("::", 1)[-1]


def ref_key(target):
    head = target.split("|", 1)[0]
    return head.encode() + b"\0" + h(target.encode())[:8] + target.encode()


def sections(facts):
    """Sorted entries per section, from one object's facts (00's shape)."""
    decl = sorted((k.encode(), canonical(v)) for k, v in (facts.get("declarations") or {}).items())
    name = sorted(((name_of(e["path"]) + "\0" + e["path"] + "\0" + e["kind"]).encode(), b"")
                  for e in (facts.get("exports") or {}).values())
    refs = facts.get("references")
    by_target = {}
    for o in refs or ():
        by_target.setdefault(o["target"], []).append([o["file"], o["line"], o["col"], o["len"]])
    ref = sorted((ref_key(t), canonical(v)) for t, v in by_target.items())
    misc = [(b"unresolved_exports", canonical(facts.get("unresolved_exports") or []))]
    return {"decl": decl, "name": name, "ref": ref, "misc": misc}, refs is not None


# ------------------------------------------------------------------ Merkle

def merkle_levels(leaf_hashes, hf=h):
    levels = [list(leaf_hashes)]
    while len(levels[-1]) > 1:
        cur, nxt = levels[-1], []
        for i in range(0, len(cur), 2):
            nxt.append(hf(b"\x01" + cur[i] + cur[i + 1]) if i + 1 < len(cur) else cur[i])
        levels.append(nxt)
    return levels


def leaf_hash(page, hf=h):
    return hf(b"\x00" + page)


def proof(levels, i):
    out = []
    for lvl in levels[:-1]:
        sib = i ^ 1
        if sib < len(lvl):
            out.append(lvl[sib])
        i //= 2
    return out


def verify(page, i, n, path, root, hf=h):
    node = leaf_hash(page, hf)
    width, path = n, list(path)
    while width > 1:
        if i % 2 == 1 or i + 1 < width:
            if not path:
                return False
            sib = path.pop(0)
            node = hf(b"\x01" + sib + node) if i % 2 == 1 else hf(b"\x01" + node + sib)
        i //= 2
        width = (width + 1) // 2
    return not path and node == root


# ------------------------------------------------------------------ one shard

def build(facts, page_bytes, compress):
    """Paged shard: (manifest bytes, compressed pages, stats). `compress(raw) -> bytes`."""
    secs, has_refs = sections(facts)
    leaf_raw, firsts, oversize = [], {}, 0
    for s in SECTIONS:
        pages, ov = cut(secs[s], page_bytes)
        oversize += ov
        firsts[s] = []
        for p in pages:
            firsts[s].append((p[0][0], len(leaf_raw)))
            leaf_raw.append(encode_entries(p))
    dir_raw, man_entries = [], []
    next_id = len(leaf_raw)
    for s in SECTIONS:
        dpages, ov = cut([(k, struct.pack("<I", pid)) for k, pid in firsts[s]], page_bytes)
        oversize += ov
        for dp in dpages:
            man_entries.append(((f"s:{s}\0").encode() + dp[0][0],
                                struct.pack("<I", next_id + len(dir_raw))))
            dir_raw.append(encode_entries(dp))
    raw_pages = leaf_raw + dir_raw
    pages = [compress(p) for p in raw_pages]
    levels = merkle_levels([leaf_hash(p) for p in pages])
    meta = {"format": FORMAT, "has_refs": has_refs, "n_pages": len(pages),
            "n_leaf_pages": len(leaf_raw), "page_bytes": page_bytes,
            "merkle_root": levels[-1][0].hex(),
            "counts": {s: len(secs[s]) for s in SECTIONS}}
    manifest_raw = encode_entries([(b"meta", canonical(meta))] + sorted(man_entries))
    manifest = compress(manifest_raw)
    stats = {"leaf_pages": len(leaf_raw), "dir_pages": len(dir_raw),
             "leaf_raw": sum(map(len, leaf_raw)), "dir_raw": sum(map(len, dir_raw)),
             "leaf_z": sum(len(p) for p in pages[:len(leaf_raw)]),
             "dir_z": sum(len(p) for p in pages[len(leaf_raw):]),
             "manifest_raw": len(manifest_raw), "manifest_z": len(manifest),
             "merkle_nodes": sum(len(lv) for lv in levels), "oversize_entries": oversize,
             "max_proof_hashes": len(levels) - 1}
    return manifest, pages, levels[-1][0], stats


def release_root(manifest):
    return h(manifest)
