"""`make check` (after the unit tests): manifests verify, tampering is rejected, derivations recompute.

1. Every closure manifest opens: each embedded release manifest hashes to its
   signed root and each embedded directory page verifies by its Merkle path.
2. Tampering, per ecosystem on every manifest: a flipped byte in an embedded
   release manifest, in an embedded directory page, in a proof hash, a wrong
   signed root, a truncated blob, and a flipped merged-name page must all be
   rejected.
3. Recomputation: every manifest's instance table (subtree node keys, slot
   bindings) equals one recomputed from the lock with the published tables;
   the merged name index equals one rebuilt from each instance's own name
   leaves; JVM class -> instance tables equal a rebuild from per-jar class lists.
4. Determinism: rebuilding one manifest per ecosystem gives identical bytes.
5. Every captured query's answer through the manifest equals 00's expected
   answer (merged and per-instance prefix paths).
"""

import json
import sys

from . import build, closure, common, evaluate, manifest, query, store12


def _reject(fn):
    try:
        fn()
    except (ValueError, KeyError, IndexError, Exception):  # noqa: BLE001 — any rejection counts
        return True
    return False


def tamper(eco, store, cid, roots):
    blob = (build.MANIFESTS / eco / f"{cid}.r13c").read_bytes()
    cm = manifest.open_closure_manifest(blob, roots, store)
    r = manifest.Reader(blob)
    r.take(4)
    r.take(r.u32())
    r.u32()
    first_dg = r.take(32).hex()
    n = r.u32()
    start = r.p
    rm = blob[start:start + n]
    rr = manifest.Reader(rm)
    rr.take(4)
    mlen = rr.u32()
    man_off = start + 8
    dir_off = start + 8 + mlen + 4 + 8      # first directory page's bytes
    attacks = {}

    def flip(at):
        b = bytearray(blob)
        b[at] ^= 0x40
        return bytes(b)
    attacks["release manifest byte"] = lambda: manifest.open_closure_manifest(flip(man_off + 3), roots, store)
    attacks["directory page byte"] = lambda: manifest.open_closure_manifest(flip(dir_off + 5), roots, store)
    plen = int.from_bytes(rm[8 + mlen + 4 + 4:8 + mlen + 4 + 8], "little")
    attacks["proof hash byte"] = lambda: manifest.open_closure_manifest(
        flip(dir_off + plen + 1 + 3), roots, store)
    wrong = dict(roots)
    other = next(k for k in roots if k != first_dg)
    wrong[first_dg] = roots[other]
    attacks["wrong signed root"] = lambda: manifest.open_closure_manifest(blob, wrong, store)
    attacks["truncated"] = lambda: manifest.open_closure_manifest(blob[:-7], roots, store)
    names = (build.MANIFESTS / eco / f"{cid}.names").read_bytes()
    sizes = json.loads((build.MANIFESTS / eco / f"{cid}.names.json").read_text())
    if sizes:
        bad = bytearray(names[:sizes[0]])
        bad[len(bad) // 2] ^= 1

        def name_flip():
            cl = query.Client(store, cm, [bytes(bad)] + [b""] * (len(sizes) - 1))
            cl.name_page(0, query.Phases())
        attacks["merged name page byte"] = name_flip
    out = {k: _reject(fn) for k, fn in attacks.items()}
    out["control"] = not _reject(lambda: manifest.open_closure_manifest(blob, roots, store))
    return out


def recompute(eco, store, cid, cm, tables, lockfile):
    cdir = common.CLIENTS / eco / cid
    cfg = build.establish(eco, build.load_client(eco, cdir), tables, lockfile)
    graph = closure.graph_of(eco, cfg)
    keys, _ = closure.node_keys(graph)
    order = sorted(graph["nodes"], key=lambda i: (graph["nodes"][i]["release"], i))
    same_keys = [keys[i] for i in order] == [x["key"] for x in cm["header"]["instances"]]
    index = {iid: n for n, iid in enumerate(order)}
    same_slots = all([[s[0], index[s[1]]] for s in graph["nodes"][iid]["slots"] if s[1] in index]
                     == cm["header"]["instances"][index[iid]]["slots"] for iid in order)
    # Merged name index from each instance's own name leaves.
    names, named = [], set()
    for n, inst in enumerate(cm["header"]["instances"]):
        for part, o in inst["objects"].items():
            if part in ("main", "iface") and o["digest"] not in named:
                named.add(o["digest"])
                names += manifest.name_entries(store, o["digest"], n)
    data = (build.MANIFESTS / eco / f"{cid}.names").read_bytes()
    sizes = json.loads((build.MANIFESTS / eco / f"{cid}.names.json").read_text())
    got, pos = [], 0
    for sz in sizes:
        got += [k for k, _ in store.lay.decode_entries(store.decompress(data[pos:pos + sz]))]
        pos += sz
    same_names = sorted(names) == got
    same_classes = True
    if eco == "jvm":
        rows = build.jvm_link_rows(cfg)
        cls = {}
        for i, inst in enumerate(cm["header"]["instances"]):
            for c in (rows.get(inst["release"]) or {}).get("classes", ()):
                cls.setdefault(c, i)
        same_classes = cls == cm["header"]["links"]["class_to_instance"]
    return {"node_keys": same_keys, "slots": same_slots, "name_index": same_names,
            "class_table": same_classes}


def main(only):
    bad, summary = [], {}
    for eco in only:
        store = store12.Store(eco)
        roots = {dg: s["root"] for dg, s in store.shards.items()}
        tables = build.load_tables(eco)
        lockfile = build.npm._lockfile_mod() if eco == "ts" else None
        tam, rec = {}, {}
        for cdir in build.clients(eco):
            cid = cdir.name
            blob = (build.MANIFESTS / eco / f"{cid}.r13c").read_bytes()
            cm = manifest.open_closure_manifest(blob, roots, store)
            tam[cid] = tamper(eco, store, cid, roots)
            rec[cid] = recompute(eco, store, cid, cm, tables, lockfile)
        accepted = sum(1 for t in tam.values() for k, v in t.items() if k != "control" and not v)
        control = sum(1 for t in tam.values() if not t["control"])
        recomputed_bad = {k: sum(1 for r in rec.values() if not r[k]) for k in
                          ("node_keys", "slots", "name_index", "class_table")}
        # Determinism: rebuild the first configuration's manifest.
        first = build.clients(eco)[0].name
        before = (build.MANIFESTS / eco / f"{first}.r13c").read_bytes()
        build.build([eco], log=lambda m: None)
        after = (build.MANIFESTS / eco / f"{first}.r13c").read_bytes()
        mans = evaluate.manifests(eco, store, 1, log=lambda m: None)
        q, _ = evaluate.queries(eco, store, mans, 0, [], log=lambda m: None)
        attempts = sum(len(t) - 1 for t in tam.values())
        print(f"check {eco}: {len(tam)} manifests verify; tampering rejected "
              f"{attempts - accepted}/{attempts} (control failures {control}); recomputation "
              f"mismatches {recomputed_bad}; deterministic rebuild {before == after}; answer "
              f"mismatches {q['mismatches'] or 0} over {q['answered']} queries", flush=True)
        summary[eco] = {"tamper_attempts": attempts, "tamper_accepted": accepted,
                        "control_failures": control, "recompute_mismatches": recomputed_bad,
                        "deterministic": before == after, "answers": q}
        if accepted or control:
            bad.append(f"{eco}: tampering accepted {accepted}, control failures {control}")
        if any(recomputed_bad.values()):
            bad.append(f"{eco}: recomputation mismatches {recomputed_bad}")
        if before != after:
            bad.append(f"{eco}: manifest rebuild not deterministic")
        if q["mismatches"]:
            bad.append(f"{eco}: answer mismatches {q['mismatches']}")
        store.close()
    common.save_json(common.BUILD / "check" / "summary.json", summary)
    if bad:
        print("CHECK FAILED:\n  " + "\n  ".join(bad), file=sys.stderr)
        raise SystemExit(1)
    print("check: manifests verify, tampering rejected, derivations recompute, answers equal 00's")
