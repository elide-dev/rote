"""Outbound reference shards and target filters (registry side).

One *outbound shard* per release (11's intrinsic shard: Rust and TypeScript
per release, JVM per jar), holding every stored reference edge of the release
under every producer condition. Entries are keyed by target, not by site:

  key   = slot NUL sha256(symbolic target)[:8] symbolic target     (12's `ref` key)
  value = canonical JSON [[site, stored edge, variants], ...]

`slot` and `symbolic target` are `l11.key_of`: the dependency the edge goes
through (Rust `serde@~1`, TS `name@*` or `@global`, JVM `x`/`self`), then the
symbolic item. `stored edge` is the edge exactly as 11 stores it (Rust: with
its witness character). `variants` lists every stored variant of the site as
`[conditions, count of this edge, (JVM) the site's other edges]`, the
condition set as an index into the manifest's `conds` table: Rust
producer profiles, JVM `--release` values, TypeScript profiles. Keeping every
variant (count 0 included) lets the client apply 11's condition pick exactly
(e.g. Rust sandwich mode needs to know whether two profiles share a variant).

Entries are sorted and cut into pages of at most 64 KiB (12's `cut`), each
compressed on its own (zstd 19, no dictionary), with a Merkle tree over the
compressed pages (12's functions). The release's *outbound manifest* is 12's
entry-list format: `meta` (format, page count, Merkle root, counts, filter
digests, the release's own slot, the condition table) and one directory entry per leaf page (`d` NUL first key -> u32 page
id). Its SHA-256 is the release's outbound root (signed-root stand-in, as 12).

Filters, over `filters.key_hash(symbolic target)`:

* `ext`   xor8 over the release's keys whose slot names another release
          (`l11.external`): what a usage query needs to skip a release;
* `all`   xor8 over every key (comparison);
* `bloom` Bloom, 10 bits/key, k = 7, over the `ext` keys (comparison).

Optional derived index (`inbound`): per dependency slot, symbolic target ->
[[release, edge count], ...] over every release of the store.
"""

import base64
import hashlib
import json
import os
import struct
import sys
import time
from collections import Counter, defaultdict
from compression import zstd

from . import common, filters, l11

FORMAT = "rote14-outbound-v1"
PAGE_BYTES = 65536
LEVEL = 19


def layout():
    """12's layout module (entry lists, cuts, Merkle tree), imported read-only."""
    sys.dont_write_bytecode = True
    if str(common.EXP12) not in sys.path:
        sys.path.insert(0, str(common.EXP12))
    from rote12 import layout as lay
    return lay


def entry_key(slot, sym):
    return slot.encode() + b"\0" + hashlib.sha256(sym.encode()).digest()[:8] + sym.encode()


def split_key(k):
    slot, _, rest = k.partition(b"\0")
    return slot.decode(), rest[8:].decode()


# ------------------------------------------------------------------ per release

def shard_id(eco, sh):
    if eco == "jvm":
        # A Gradle variant pairing's shard (11: same jar, another release's sources jar) is
        # published under its own name, `<jar sha256>~<sources sha256>`.
        return f"{sh['sha']}~{sh['sources']}" if "paired_by" in sh else sh["sha"]
    return sh["release"]


def own_slot(eco, mods, sh):
    if eco == "rust":
        name, version = mods["rust"].split_release(sh["release"])
        return mods["rust"].slot_of(name, version)
    if eco == "ts":
        return mods["ts"].split_release(sh["release"])[0] + "@*"
    return "self"


def postings(eco, sh, conds_table=None):
    """{(slot, sym): [[site, stored, variants], ...]} of one 11 shard.

    With `conds_table` (a list, filled in), each variant's condition set is
    replaced by its index in the table (the manifest carries the table)."""
    out = defaultdict(list)
    cidx = {}
    for site, vals in sh["references"].items():
        counts = [Counter(stored) for stored, _ in vals]
        for s in sorted(set().union(*counts)):
            variants = []
            for (stored, conds), c in zip(vals, counts):
                cs = sorted(conds)
                if conds_table is not None:
                    t = tuple(cs)
                    if t not in cidx:
                        cidx[t] = len(conds_table)
                        conds_table.append(cs)
                    cs = cidx[t]
                v = [cs, c.get(s, 0)]
                if eco == "jvm" and c.get(s, 0):
                    others = [x for x in stored if x != s]
                    if others:
                        v.append(others)
                variants.append(v)
            for k in l11.keys_of(eco, s):
                out[k].append([site, s, variants])
    for v in out.values():
        v.sort()
    return out


def build_release(eco, mods, sh, lay):
    t0 = time.process_time()
    conds = []
    post = postings(eco, sh, conds)
    own = own_slot(eco, mods, sh)
    entries = sorted((entry_key(slot, sym), common.cbytes(v)) for (slot, sym), v in post.items())
    pages_raw, oversize = lay.cut(entries, PAGE_BYTES)
    raw = [lay.encode_entries(p) for p in pages_raw]
    pages = [zstd.compress(r, level=LEVEL) for r in raw]
    leaves = [lay.leaf_hash(p) for p in pages]
    levels = lay.merkle_levels(leaves) if pages else [[b"\0" * 32]]
    ext = sorted({filters.key_hash(sym) for (slot, sym) in post if l11.external(eco, slot, own)})
    allk = sorted({filters.key_hash(sym) for (slot, sym) in post})
    fx = filters.xor8_build(ext)
    fa = filters.xor8_build(allk)
    fb = filters.bloom_build(ext)
    meta = {"format": FORMAT, "release": shard_id(eco, sh), "own": own, "n_pages": len(pages),
            "merkle_root": levels[-1][0].hex(), "page_bytes": PAGE_BYTES, "conds": conds,
            "keys": len(post), "keys_external": len(ext),
            "edges": sum(len(v) for v in post.values()),
            "filters": {"ext": common.sha(fx), "all": common.sha(fa), "bloom": common.sha(fb)}}
    man_entries = [(b"d\0" + p[0][0], struct.pack("<I", i)) for i, p in enumerate(pages_raw)]
    manifest_raw = lay.encode_entries([(b"meta", common.cbytes(meta))] + man_entries)
    manifest = zstd.compress(manifest_raw, level=LEVEL)
    stats = {"keys": len(post), "keys_external": len(ext), "edges": meta["edges"],
             "sites": len(sh["references"]), "pages": len(pages), "oversize": oversize,
             "raw_bytes": sum(map(len, raw)), "z_bytes": sum(map(len, pages)),
             "manifest_raw": len(manifest_raw), "manifest_z": len(manifest),
             "filter_ext": len(fx), "filter_all": len(fa), "filter_bloom": len(fb),
             "cpu_s": time.process_time() - t0}
    rec = {"manifest": manifest, "pages": pages, "leaves": leaves, "filters":
           {"ext": fx, "all": fa, "bloom": fb}, "stats": stats, "own": own}
    return rec, post


def shard_files(eco):
    return sorted((common.L11_BUILD / eco / "shards").glob("*.json.zst"))


def build(eco, mods, log=print):
    """Write build/store/<eco>/{pages.bin,releases.json.zst,build.json} (+ inbound)."""
    lay = layout()
    out = common.STORE / eco
    out.mkdir(parents=True, exist_ok=True)
    t0, c0 = time.time(), time.process_time()
    index, rows = {}, []
    inbound = defaultdict(lambda: defaultdict(Counter))
    inbound_cpu = 0.0
    tmp = out / "pages.bin.tmp"
    with open(tmp, "wb") as fh:
        off = 0
        for i, f in enumerate(shard_files(eco)):
            sh = mods["common"].zload(f)
            rid = shard_id(eco, sh)
            rec, post = build_release(eco, mods, sh, lay)
            locs = []
            for p in rec["pages"]:
                fh.write(p)
                locs.append([off, len(p)])
                off += len(p)
            index[rid] = {"manifest": base64.b64encode(rec["manifest"]).decode(),
                          "pages": locs,
                          "leaves": [x.hex() for x in rec["leaves"]],
                          "filters": {k: base64.b64encode(v).decode()
                                      for k, v in rec["filters"].items()},
                          "own": rec["own"]}
            rows.append({"release": rid, **rec["stats"]})
            c1 = time.process_time()
            for (slot, sym), v in post.items():
                if not l11.external(eco, slot, rec["own"]):
                    continue
                if eco == "jvm":
                    # Derived index slot: the defining artifact the producer recorded.
                    for _, stored, _ in v:
                        coords = stored.split("|")[1]
                        inbound[mods["jvm"].ga(coords)][sym][rid] += 1
                else:
                    inbound[slot][sym][rid] += len(v)
            inbound_cpu += time.process_time() - c1
            if (i + 1) % 100 == 0:
                log(f"  {eco} outbound {i + 1} releases")
    tmp.rename(out / "pages.bin")
    common.zsave(out / "releases.json.zst", index, level=9)
    c1 = time.process_time()
    inbound_bytes, inbound_postings = 0, 0
    inbound_out = {}
    for slot in sorted(inbound):
        obj = {sym: sorted([r, n] for r, n in rs.items()) for sym, rs in sorted(inbound[slot].items())}
        data = zstd.compress(common.cbytes(obj), level=LEVEL)
        inbound_bytes += len(data)
        inbound_postings += sum(len(v) for v in obj.values())
        inbound_out[slot] = base64.b64encode(data).decode()
    inbound_cpu += time.process_time() - c1
    common.zsave(out / "inbound.json.zst", inbound_out, level=1)
    tot = lambda k: sum(r[k] for r in rows)  # noqa: E731
    summary = {"ecosystem": eco, "releases": len(rows), "wall_s": time.time() - t0,
               "cpu_s": time.process_time() - c0,
               "totals": {k: tot(k) for k in ("keys", "keys_external", "edges", "sites", "pages",
                                               "oversize", "raw_bytes", "z_bytes", "manifest_z",
                                               "filter_ext", "filter_all", "filter_bloom")},
               "inbound": {"slots": len(inbound_out), "postings": inbound_postings,
                           "bytes": inbound_bytes, "cpu_s": inbound_cpu},
               "rows": rows}
    common.save_json(out / "build.json", summary)
    log(f"  {eco} outbound: {len(rows)} releases, {summary['totals']['pages']} pages, "
        f"{summary['totals']['z_bytes'] / 2**20:.1f} MiB, {summary['cpu_s']:.0f} CPU-s")
    return summary


# ------------------------------------------------------------------ client / server access

class Store:
    """The published outbound store of one ecosystem.

    Server role: `fetch(rid, page)` returns the compressed page and its Merkle
    proof. Client role: `Release` objects hold a verified outbound manifest
    (directory) and filters; a fetched page is verified, decompressed and
    decoded on the client.
    """

    def __init__(self, eco):
        self.eco = eco
        self.dir = common.STORE / eco
        self.index = common.zload(self.dir / "releases.json.zst")
        self.fd = os.open(self.dir / "pages.bin", os.O_RDONLY)
        try:
            import fcntl
            fcntl.fcntl(self.fd, fcntl.F_NOCACHE, 1)
        except (ImportError, AttributeError, OSError):
            pass
        self.lay = layout()
        self._levels = {}

    def close(self):
        os.close(self.fd)

    def published(self, rid):
        """(manifest bytes, {filter: bytes}) a closure manifest would embed for `rid`."""
        e = self.index.get(rid)
        if e is None:
            return None
        return base64.b64decode(e["manifest"]), \
            {k: base64.b64decode(v) for k, v in e["filters"].items()}

    def root(self, rid):
        return hashlib.sha256(base64.b64decode(self.index[rid]["manifest"])).digest()

    def fetch(self, rid, pid):
        e = self.index[rid]
        if rid not in self._levels:
            self._levels[rid] = self.lay.merkle_levels([bytes.fromhex(x) for x in e["leaves"]])
        off, n = e["pages"][pid]
        page = os.pread(self.fd, n, off)
        return page, self.lay.proof(self._levels[rid], pid)


class Release:
    """Client view of one release: verified manifest, directory, filters."""

    __slots__ = ("rid", "meta", "firsts", "ids", "filters", "manifest_bytes", "filter_bytes")

    def __init__(self, rid, manifest, filter_bytes, root, lay):
        if hashlib.sha256(manifest).digest() != root:
            raise ValueError(f"outbound manifest of {rid} does not match its root")
        ents = lay.decode_entries(zstd.decompress(manifest))
        if not ents or ents[0][0] != b"meta":
            raise ValueError("manifest without meta")
        self.rid = rid
        self.meta = json.loads(ents[0][1])
        self.firsts = [k[2:] for k, _ in ents[1:]]
        self.ids = [struct.unpack("<I", v)[0] for _, v in ents[1:]]
        if self.firsts != sorted(self.firsts) or len(self.ids) != self.meta["n_pages"]:
            raise ValueError("directory out of order or incomplete")
        self.filters = {}
        for k, data in filter_bytes.items():
            if common.sha(data) != self.meta["filters"][k]:
                raise ValueError(f"filter {k} of {rid} does not match its manifest")
            self.filters[k] = filters.load(data)
        self.manifest_bytes = len(manifest)
        self.filter_bytes = {k: len(v) for k, v in filter_bytes.items()}

    def route(self, key):
        """Page id whose key range holds `key` (None for an empty shard)."""
        import bisect
        i = bisect.bisect_right(self.firsts, key) - 1
        return None if i < 0 else self.ids[i]


def open_page(rel, pid, page, proof, lay):
    """Verify a fetched page against the release's Merkle root and decode it."""
    root = bytes.fromhex(rel.meta["merkle_root"])
    if not lay.verify(page, pid, rel.meta["n_pages"], proof, root):
        raise ValueError(f"page {pid} of {rel.rid} failed verification")
    return lay.decode_entries(zstd.decompress(page))
