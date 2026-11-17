"""Demand-addressed release objects (`rote16-demand-v1`), registry side.

Experiment 11 publishes one intrinsic shard per JVM release (jar sha256): a
zstd JSON object holding the release's interface tables, declarations,
exports and every reference site. A client that needs one class or one site
of kotlin-stdlib or Guava downloads, decompresses and parses all of it (1.2–1.8
MiB compressed; tens of MiB in memory). This module re-cuts each shard, with
no change of content, into independently fetched, independently verified
pages addressed by what a consumer asks for:

| Section | Key | Value | Asked by |
| --- | --- | --- | --- |
| `c` | mr NUL class | `[superclass, interfaces]` or `null` (an owner that only has members) | class-to-jar lookup, supertypes |
| `s` | mr NUL supertype NUL subtype | – | subtypes (name-family witness) |
| `m` | mr NUL member name NUL owner NUL key | digest | members by name (member check, family witness) |
| `k` | mr NUL member key | `[owner, digest, package-level]` | exact member, Kotlin package members |
| `w` | mr NUL simple name NUL key | digest | Kotlin name witness |
| `d` | declaration key | `[[value, mrs]]` | declaration lookup |
| `e` | export key | `[[value, mrs]]` | prefix answers |
| `n` | final path segment NUL export key | – | exported-name prefix |
| `r` | `--release` NUL site | stored targets | binding one reference site |
| `o` | `--release` NUL slot target NUL site | – | sites by target (usage queries) |
| `u` | `*` | unresolved exports | (bulk only) |

`mr` is the multi-release selection, `--release` the producer variant. The
slot target is the stored symbolic target with the producer's defining
coordinates removed (`x|sym|kind`), as in 14, because the binder decides the
defining jar.

Each section's sorted entries are cut into pages of at most `page_bytes`
(12's `cut`), and a directory of first keys is cut the same way. The manifest
holds the release metadata (sources, variants, multi-release selections) and,
per section, the first key of each directory page. Every page and the
manifest are zstd-compressed alone; a Merkle tree over the compressed pages
(12's) is rooted in the manifest, and the release root is H(compressed
manifest). A client verifies each page with its hash and ⌈log₂ n⌉ siblings.

Lookups cost a fixed number of pages per release (manifest, one directory
page, one leaf per key or prefix range), whatever the release's size.
"""

import bisect
import json
import struct
import time
from compression import zstd

from . import common, l11

FORMAT = "rote16-demand-v1"
SECTIONS = ("c", "s", "m", "k", "w", "d", "e", "n", "r", "o", "u")


def enc(s):
    return s.encode()


def _name_of(path):
    return path.rsplit("::", 1)[-1]


def entries_of(sh, jk):
    """Sorted entries per section of one 11 JVM shard. `jk` is 11's jvm_kotlin module."""
    out = {s: [] for s in SECTIONS}
    for mr, it in sh["iface"].items():
        classes = it["classes"]
        owners = set()
        for name, ms in it["members"].items():
            for owner, key, dig in ms:
                owners.add(owner)
                out["m"].append((enc(f"{mr}\0{name}\0{owner}\0{key}"), common.cbytes(dig)))
                pkg = owner.startswith("kotlin:") and owner not in classes
                out["k"].append((enc(f"{mr}\0{key}"), common.cbytes([owner, dig, pkg])))
                out["w"].append((enc(f"{mr}\0{jk.simple_name(key.rpartition('|')[0])}\0{key}"),
                                 common.cbytes(dig)))
        for cls, (sup, ifs) in classes.items():
            out["c"].append((enc(f"{mr}\0{cls}"), common.cbytes([sup, ifs])))
            out["w"].append((enc(f"{mr}\0{jk.simple_name(cls)}\0{cls}"), common.cbytes(None)))
            for x in [sup, *ifs]:
                if x:
                    out["s"].append((enc(f"{mr}\0{x}\0{cls}"), b""))
        for owner in owners - set(classes):
            out["c"].append((enc(f"{mr}\0{owner}"), common.cbytes(None)))
    for key, vals in sh["declarations"].items():
        out["d"].append((enc(key), common.cbytes(vals)))
    for key, vals in sh["exports"].items():
        out["e"].append((enc(key), common.cbytes(vals)))
        for path in sorted({v[0].get("path") if isinstance(v[0], dict) else json.loads(v[0])["path"]
                            for v in vals}):
            out["n"].append((enc(f"{_name_of(path)}\0{key}"), b""))
    out["u"].append((b"*", common.cbytes(sh["unresolved_exports"].get("*", []))))
    for site, vals in sh["references"].items():
        ns = sorted({n for _, cond in vals for n in cond})
        for n in ns:
            stored = [(t, sorted(c)) for t, c in vals if n in c]
            out["r"].append((enc(f"{n}\0{site}"), common.cbytes(stored[0][0])))
            for t in sorted(set(stored[0][0])):
                out["o"].append((enc(f"{n}\0{slot_target(t)}\0{site}"), b""))
    for s in out:
        out[s] = sorted(set(out[s]))
    return out


def slot_target(t):
    """`x|<coords>|sym|kind` -> `x|sym|kind` (the defining jar is witness data, not the fact)."""
    if t.startswith("x|"):
        _, _, rest = t.partition("|")
        return "x|" + rest.partition("|")[2]
    return t


def build_release(sh, jk, L, page_bytes, level):
    """Pages + manifest for one shard. Returns (manifest bytes, [page bytes], stats)."""
    pages, dirs = [], {}
    raw_bytes = 0
    for s, entries in entries_of(sh, jk).items():
        if not entries:
            continue
        leaves, _ = L.cut(entries, page_bytes)
        directory = []
        for leaf in leaves:
            raw = L.encode_entries(leaf)
            raw_bytes += len(raw)
            directory.append((leaf[0][0], struct.pack("<I", len(pages))))
            pages.append(zstd.compress(raw, level=level))
        top = []
        for dpage in L.cut(directory, page_bytes)[0]:
            top.append([dpage[0][0].decode(), len(pages)])
            pages.append(zstd.compress(L.encode_entries(dpage), level=level))
        dirs[s] = top
    levels = L.merkle_levels([L.leaf_hash(p) for p in pages])
    meta = {"format": FORMAT, "release": sh["release"], "sha": sh["sha"], "sources": sh["sources"],
            "variants": sh["variants"], "mrs": sorted(sh["iface"]), "pages": len(pages),
            "table_only": bool(sh.get("table_only")),
            # Every declaration/export condition (11's decl_cond reads this set).
            "conds": sorted({c for part in ("declarations", "exports") for vals in sh[part].values()
                             for _, cs in vals for c in cs}),
            "root": levels[-1][0].hex() if pages else None, "dirs": dirs}
    manifest = zstd.compress(common.cbytes(meta), level=level)
    return manifest, pages, levels, {"raw_bytes": raw_bytes}


def write_release(sha, manifest, pages, levels, L):
    """One file per release: manifest then pages; a server-side index (offsets, proofs)."""
    d = common.STORE / "objects"
    d.mkdir(parents=True, exist_ok=True)
    offsets, pos = [], len(manifest)
    with open(d / f"{sha}.r16", "wb") as f:
        f.write(manifest)
        for p in pages:
            f.write(p)
            offsets.append([pos, len(p)])
            pos += len(p)
    proofs = [[x.hex() for x in L.proof(levels, i)] for i in range(len(pages))]
    common.zsave(d / f"{sha}.idx.json.zst", {"manifest": len(manifest), "pages": offsets, "proofs": proofs},
                 level=3)
    return pos


def _recut(f, page_bytes, level):
    m = l11.modules()
    L = common.layout12()
    sh = common.zload(f)
    manifest, pages, levels, st = build_release(sh, m["jvm_kotlin"], L, page_bytes, level)
    total = write_release(sh["sha"], manifest, pages, levels, L)
    return sh["sha"], {"release": sh["release"], "shard_bytes": f.stat().st_size, "object_bytes": total,
                       "manifest_bytes": len(manifest), "pages": len(pages),
                       "table_only": bool(sh.get("table_only")), **st}


def build(page_bytes=32768, level=19, log=print, workers=8):
    """Producer side; cost not optimised. Shards are re-cut in `workers` processes."""
    from concurrent.futures import ProcessPoolExecutor
    l11.build(log)
    shards = sorted((common.L11_BUILD / "jvm" / "shards").glob("*.json.zst"))
    stats = {}
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for sha, st in pool.map(_recut, shards, [page_bytes] * len(shards), [level] * len(shards)):
            stats[sha] = st
    out = {"format": FORMAT, "page_bytes": page_bytes, "level": level, "pin": l11.PIN,
           "releases": stats, "wall_s": time.time() - t0}
    (common.STORE / "store.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    log(f"store: {len(stats)} releases re-cut in {out['wall_s']:.0f} s")
    return out


# ------------------------------------------------------------------ server side (fetch)

class Server:
    """The registry: serves a release's manifest and a page with its Merkle proof."""

    def __init__(self):
        self._idx = {}
        self._fd = {}

    def _index(self, sha):
        if sha not in self._idx:
            p = common.STORE / "objects" / f"{sha}.idx.json.zst"
            self._idx[sha] = common.zload(p) if p.is_file() else None
        return self._idx[sha]

    def has(self, sha):
        return self._index(sha) is not None

    def _read(self, sha, off, n):
        if sha not in self._fd:
            self._fd[sha] = common.open_nocache(str(common.STORE / "objects" / f"{sha}.r16"))
        return __import__("os").pread(self._fd[sha], n, off)

    def manifest(self, sha):
        idx = self._index(sha)
        return self._read(sha, 0, idx["manifest"])

    def page(self, sha, i):
        idx = self._index(sha)
        off, n = idx["pages"][i]
        return self._read(sha, off, n), [bytes.fromhex(x) for x in idx["proofs"][i]]


def lookup_dir(top, key):
    """Index of the directory page whose first key is <= key (bisect over first keys)."""
    keys = [k for k, _ in top]
    i = bisect.bisect_right(keys, key) - 1
    return max(i, 0)
