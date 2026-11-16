"""Release manifests, closure manifests (`r13-closure-v1`), client verification and tier-3 assembly.

Release manifest (one per bound store object; what a registry publishes per
release and condition; the unit of a tier-3 batched fetch):

    "R13R" | u32 n | 12's compressed per-release manifest (n bytes)
           | u32 dirs | per directory page: u32 id, u32 n, page, u8 k, k x 32-byte proof
           | u32 n | link rows (zstd canonical JSON; JVM: the jar's class names)

  A client verifies it against the signed release root alone: H(manifest)
  must equal the root, and each directory page must verify by its Merkle path
  against the root's `merkle_root`.

Closure manifest (one per resolution):

    "R13C" | u32 n | header (zstd canonical JSON) | u32 count | release manifests

  header: format, ecosystem, configuration, lock key, the instance table
  (subtree node key, instance id, release, slot label, condition assignment,
  bound objects with their release roots, slot bindings as instance indexes),
  the root's slot bindings, binding-table references (JVM pairwise tables of
  experiment 11, the TypeScript global merge table key), the per-closure link
  tables (JVM class -> instance in closure order; TypeScript merge key and
  environment; Rust features in each condition) and the merged exported-name
  prefix index directory: per closure name page, its first key, SHA-256 and
  size. Name pages ("name NUL path NUL kind NUL u16 instance") are fetched
  separately, cut and compressed like 12's pages, and verified by the hash in
  the header.

Verification: everything embedded verifies against the signed release roots.
The merged name index and the class -> jar table are derivations; they are
verified by recomputation from the instances' own name pages and class lists
(`make check` does this for every manifest) and their recomputation cost is
reported.
"""

import hashlib
import json
import struct
import time
from compression import zstd

from . import closure, common

FORMAT = "r13-closure-v1"
ZLEVEL = 19


# ------------------------------------------------------------------ framing

def _u32(n):
    return struct.pack("<I", n)


class Reader:
    def __init__(self, data, pos=0):
        self.d, self.p = data, pos

    def u32(self):
        (n,) = struct.unpack_from("<I", self.d, self.p)
        self.p += 4
        return n

    def u8(self):
        n = self.d[self.p]
        self.p += 1
        return n

    def take(self, n):
        if self.p + n > len(self.d):
            raise ValueError("truncated")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b


# ------------------------------------------------------------------ release manifests (registry side)

def release_manifest(store, digest, link=None):
    man = store.manifest_bytes(digest)
    meta, secs = store.decoded_manifest(digest)
    dir_ids = sorted({pid for s in secs.values() for _, pid in s})
    out = bytearray(b"R13R" + _u32(len(man)) + man + _u32(len(dir_ids)))
    for pid in dir_ids:
        page = store.page_bytes(digest, pid)
        proof = store.proof(digest, pid)
        out += _u32(pid) + _u32(len(page)) + page + bytes([len(proof)]) + b"".join(proof)
    lz = zstd.compress(common.cbytes(link or {}), ZLEVEL)
    out += _u32(len(lz)) + lz
    return bytes(out)


def open_release_manifest(data, root, store):
    """Client side: verify one release manifest against its signed root and decode it."""
    r = Reader(data)
    if r.take(4) != b"R13R":
        raise ValueError("not a release manifest")
    man = r.take(r.u32())
    if hashlib.sha256(man).digest() != root:
        raise ValueError("release manifest does not match its signed root")
    ents = store.lay.decode_entries(store.decompress(man))
    if not ents or ents[0][0] != b"meta":
        raise ValueError("manifest without meta")
    meta = json.loads(ents[0][1])
    mroot = bytes.fromhex(meta["merkle_root"])
    want = {}
    for k, v in ents[1:]:
        sec, _, first = k[2:].partition(b"\0")
        want.setdefault(struct.unpack("<I", v)[0], []).append(sec.decode())
    dirs = {}
    seen = set()
    for _ in range(r.u32()):
        pid = r.u32()
        page = r.take(r.u32())
        proof = [r.take(32) for _ in range(r.u8())]
        if pid not in want or not store.lay.verify(page, pid, meta["n_pages"], proof, mroot):
            raise ValueError("directory page fails verification")
        seen.add(pid)
        for first, leaf in store.lay.decode_entries(store.decompress(page)):
            for sec in want[pid]:
                dirs.setdefault(sec, []).append((first, struct.unpack("<I", leaf)[0]))
    if seen != set(want):
        raise ValueError("directory pages missing")
    link = json.loads(zstd.decompress(r.take(r.u32())))
    if r.p != len(data):
        raise ValueError("trailing bytes")
    for sec in dirs:
        dirs[sec].sort()
    return {"meta": meta, "merkle_root": mroot, "dirs": dirs, "link": link}


# ------------------------------------------------------------------ binding instances to store objects

def bind_objects(eco, graph, run_scopes, rules):
    """instance id -> {part: relpath}: 12's captured binding for this run when the
    instance appears in a query scope, else the experiment-12 rule (`rules`)."""
    out, source = {}, {"captured": 0, "rule": 0, "none": 0}
    for iid, n in graph["nodes"].items():
        parts = {}
        for part, rels in (run_scopes.get(n["release"]) or {}).items():
            cand = sorted(rels)
            if eco == "rust":
                plat = n["condition"]["platform"]
                cand = [c for c in cand if c.split("/")[4].endswith(plat)] or cand
            if cand:
                parts[part] = cand[0]
        if parts:
            source["captured"] += 1
        else:
            parts = rules(n)
            source["rule" if parts else "none"] += 1
        out[iid] = parts
    return out, source


# ------------------------------------------------------------------ closure manifests (any party)

def name_entries(store, digest, idx):
    meta, secs = store.decoded_manifest(digest)
    out = []
    for _, dpid in secs.get("name", ()):
        for _, leaf in store.entries(store.page_bytes(digest, dpid)):
            lid = struct.unpack("<I", leaf)[0]
            for k, _ in store.entries(store.page_bytes(digest, lid)):
                out.append(k + b"\0" + struct.pack("<H", idx))
    return out


def build_closure_manifest(eco, cid, graph, objects, store, lock_key, links, link_rows):
    """Returns (closure manifest bytes, name pages [bytes], stats)."""
    keys, cyclic = closure.node_keys(graph)
    order = sorted(graph["nodes"], key=lambda i: (graph["nodes"][i]["release"], i))
    index = {iid: n for n, iid in enumerate(order)}
    instances, embedded, names = [], {}, []
    roots, named = {}, set()
    for iid in order:
        n = graph["nodes"][iid]
        objs = {}
        for part, rel in (objects.get(iid) or {}).items():
            dg = store.objects[rel]
            root = store.shards[dg]["root"]
            objs[part] = {"digest": dg, "root": root}
            roots[dg] = root
            if dg not in embedded:
                link = link_rows.get(n["release"]) if part in ("main", "iface") else None
                embedded[dg] = release_manifest(store, dg, link)
            if part in ("main", "iface") and dg not in named:
                named.add(dg)  # one instance per object carries its names (queries map by object)
                names += name_entries(store, dg, index[iid])
        instances.append({"key": keys[iid], "id": iid, "release": n["release"], "label": n["label"],
                          "condition": n["condition"], "objects": objs,
                          "slots": [[s[0], index[s[1]]] for s in n["slots"] if s[1] in index]})
    names.sort()
    lay = store.lay
    pages_raw, _ = lay.cut([(k, b"") for k in names], 65536)
    name_pages, name_dir = [], []
    for p in pages_raw:
        z = zstd.compress(lay.encode_entries(p), ZLEVEL, zstd_dict=store.zdict)
        name_pages.append(z)
        name_dir.append([p[0][0].hex(), hashlib.sha256(z).hexdigest(), len(z)])
    header = {"format": FORMAT, "ecosystem": eco, "config": cid, "lock_key": lock_key,
              "instances": instances,
              "root": [[s[0], index[s[1]]] for s in graph["root"] if s[1] in index],
              "links": links_for(eco, instances, links, link_rows), "name_index": name_dir,
              "cyclic_components": cyclic}
    hz = zstd.compress(common.cbytes(header), ZLEVEL)
    blob = bytearray(b"R13C" + _u32(len(hz)) + hz + _u32(len(embedded)))
    for dg in sorted(embedded):
        blob += bytes.fromhex(dg) + _u32(len(embedded[dg])) + embedded[dg]
    stats = {"instances": len(instances), "embedded_release_manifests": len(embedded),
             "header_bytes": len(hz), "embedded_bytes": sum(len(x) for x in embedded.values()),
             "manifest_bytes": len(blob), "name_entries": len(names),
             "name_pages": len(name_pages), "name_bytes": sum(len(p) for p in name_pages),
             "cyclic_components": cyclic}
    return bytes(blob), name_pages, stats, embedded


def links_for(eco, instances, links, link_rows):
    if eco == "jvm":
        cls = {}
        for i, inst in enumerate(instances):
            for c in (link_rows.get(inst["release"]) or {}).get("classes", ()):
                cls.setdefault(c, i)
        return {"class_to_instance": cls, "pairwise_tables": links.get("pairwise", [])}
    if eco == "ts":
        return {"merge_key": links.get("merge_key"), "env": links.get("env", []),
                "merge_table": links.get("merge_table")}
    return {"features": "in each instance's condition"}


# ------------------------------------------------------------------ client: load a closure manifest

def open_closure_manifest(blob, trusted_roots, store):
    """Verify every embedded release manifest against its signed root and decode."""
    r = Reader(blob)
    if r.take(4) != b"R13C":
        raise ValueError("not a closure manifest")
    header = json.loads(zstd.decompress(r.take(r.u32())))
    rel = {}
    for _ in range(r.u32()):
        dg = r.take(32).hex()
        data = r.take(r.u32())
        root = trusted_roots.get(dg)
        if root is None:
            raise ValueError("embedded release manifest without a signed root")
        rel[dg] = open_release_manifest(data, bytes.fromhex(root), store)
    if r.p != len(blob):
        raise ValueError("trailing bytes")
    for inst in header["instances"]:
        for o in inst["objects"].values():
            if o["digest"] not in rel or trusted_roots.get(o["digest"]) != o["root"]:
                raise ValueError("instance object not covered by a verified release manifest")
    return {"header": header, "releases": rel,
            "name_firsts": [bytes.fromhex(x[0]) for x in header["name_index"]]}


def assemble_tier3(eco, cid, graph, objects_digest, batch, trusted_roots, store, links):
    """Client tier 3: verify per-release manifests fetched in one batch and join them
    with the lock-only closure graph into a closure manifest (no merged name index:
    prefix queries use each instance's own name directory)."""
    rel = {}
    for dg, data in batch.items():
        rel[dg] = open_release_manifest(data, bytes.fromhex(trusted_roots[dg]), store)
    keys, cyclic = closure.node_keys(graph)
    order = sorted(graph["nodes"], key=lambda i: (graph["nodes"][i]["release"], i))
    index = {iid: n for n, iid in enumerate(order)}
    instances = []
    for iid in order:
        n = graph["nodes"][iid]
        objs = {part: {"digest": dg, "root": trusted_roots[dg]}
                for part, dg in (objects_digest.get(iid) or {}).items()}
        instances.append({"key": keys[iid], "id": iid, "release": n["release"], "label": n["label"],
                          "condition": n["condition"], "objects": objs,
                          "slots": [[s[0], index[s[1]]] for s in n["slots"] if s[1] in index]})
    rows = {}
    for inst in instances:
        for part, o in inst["objects"].items():
            if part in ("main", "iface"):
                rows[inst["release"]] = rel[o["digest"]]["link"]
    header = {"format": FORMAT, "ecosystem": eco, "config": cid, "lock_key": None,
              "instances": instances,
              "root": [[s[0], index[s[1]]] for s in graph["root"] if s[1] in index],
              "links": links_for(eco, instances, links, rows), "name_index": None,
              "cyclic_components": cyclic}
    return {"header": header, "releases": rel, "name_firsts": None}


def timed(fn, *a, reps=3):
    """(result, median CPU s, median wall s) over `reps` calls."""
    cpus, walls, res = [], [], None
    for _ in range(reps):
        c0, w0 = time.process_time(), time.perf_counter()
        res = fn(*a)
        cpus.append(time.process_time() - c0)
        walls.append(time.perf_counter() - w0)
    return res, common.median(cpus), common.median(walls)
