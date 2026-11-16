"""`make check` data checks (after the unit tests).

1. **Split binder = 11's binder.** For every configuration, 11's own
   `Binder.bind_all()` (full shards, unchanged code at the pin) and the split
   binder over the outbound store (every page of every closure release
   decoded, every posting bound per unit) must give the same bound values per
   reference site and the same unbound sites. This proves both that the
   outbound shards hold every stored edge with its conditions and that the
   per-edge binding reproduces 11's decisions.
2. **Filters and routing.** Every key of every release is routed by its
   directory to the page that holds it; every external key passes the `ext`
   filter and every key the `all` filter and every external key the Bloom
   filter (no false negatives).
3. **Tampering.** For sampled releases: a flipped page byte, a page served at
   another position, a flipped proof hash, a dropped proof hash, a flipped
   manifest byte and a flipped filter byte must each be rejected; untampered
   pages must verify.
4. **Determinism.** Sampled releases rebuilt from 11's shards give byte-equal
   manifests, pages and filters.
"""

import json
import random
import time
from collections import Counter
from compression import zstd

from . import common, filters, l11, outbound, query


def store_postings(store, rid):
    """{key bytes: postings} of one release, from every page (verified)."""
    pub = store.published(rid)
    rel = outbound.Release(rid, pub[0], pub[1], store.root(rid), store.lay)
    out = {}
    for pid in range(rel.meta["n_pages"]):
        data, proof = store.fetch(rid, pid)
        for k, v in outbound.open_page(rel, pid, data, proof, store.lay):
            out[k] = (pid, json.loads(v))
    return rel, out


def split_bind(eco, link, units, store, cache):
    """{unit: {site: Counter}} and {unit: set(unbound sites)} via the split binder."""
    bound, unbound = {}, {}
    for ukey, rid in units.items():
        if rid not in cache:
            cache[rid] = store_postings(store, rid) if rid in store.index else (None, {})
        rel, posts = cache[rid]
        b, u = {}, set()
        seen = set()
        if rel is None:
            bound[ukey], unbound[ukey] = b, u
            continue
        conds = rel.meta["conds"]
        for _, (_, plist) in posts.items():
            for site, stored, variants in plist:
                mark = (site,) if eco == "jvm" else (site, stored)
                if mark in seen:
                    continue
                vs = [[conds[v[0]], *v[1:]] for v in variants]
                got = link.bind_site(ukey, site, stored, vs)
                if got:
                    seen.add(mark)
                for val, cause, n in got:
                    if val is None:
                        u.add(site)
                    else:
                        b.setdefault(site, Counter())[val] += n
        bound[ukey], unbound[ukey] = b, u
    return bound, unbound


def equivalence(eco, mods, store, log):
    res = {"configs": 0, "units": 0, "sites_bound": 0, "sites_unbound": 0, "differ_units": 0,
           "examples": []}
    cache = {}
    for cf in l11.clients(eco):
        client = common.zload(cf)
        ref = mods[eco].Binder(client).bind_all()
        link = l11.link(eco, client, mods)
        units = link.units()
        b, u = split_bind(eco, link, units, store, cache)
        res["configs"] += 1
        for ukey in units:
            r = ref.get(ukey) or {}
            parts = r.get("parts") or {}
            res["units"] += 1
            if "references" in parts:
                rb = {s: Counter(c) for s, c in parts["references"]["bound"].items() if c}
                ru = set(parts["references"]["unbound"])
            else:
                rb, ru = {}, None  # unit-level cause: every edge must be unbound
            mb = {s: c for s, c in b[ukey].items() if c}
            ok = rb == mb and (ru == u[ukey] if ru is not None else not mb)
            res["sites_bound"] += len(mb)
            res["sites_unbound"] += len(u[ukey])
            if not ok:
                res["differ_units"] += 1
                if len(res["examples"]) < 5:
                    ds = sorted(set(rb) ^ set(mb))[:3] or \
                        [s for s in rb if rb[s] != mb.get(s)][:3]
                    res["examples"].append({"config": client["config"], "unit": ukey,
                                            "sites": ds,
                                            "unbound_only_11": sorted((ru or set()) - u[ukey])[:3],
                                            "unbound_only_split": sorted(u[ukey] - (ru or set()))[:3]})
        log(f"  check {eco} {client['config']}: split binder vs 11, "
            f"{res['differ_units']} differing units so far")
        cache.clear() if len(cache) > 400 else None
    return res


def filters_and_routing(eco, store):
    fn = Counter()
    keys = misroute = 0
    for rid in sorted(store.index):
        rel, posts = store_postings(store, rid)
        own = store.index[rid]["own"]
        for k, (pid, _) in posts.items():
            keys += 1
            if rel.route(k) != pid:
                misroute += 1
            slot, sym = outbound.split_key(k)
            h = filters.key_hash(sym)
            if h not in rel.filters["all"]:
                fn["all"] += 1
            if l11.external(eco, slot, own):
                if h not in rel.filters["ext"]:
                    fn["ext"] += 1
                if h not in rel.filters["bloom"]:
                    fn["bloom"] += 1
    return {"keys": keys, "misrouted": misroute, "false_negatives": dict(fn),
            "filter_false_negatives": sum(fn.values())}


def tamper(eco, store, rng, n=24):
    rids = sorted(store.index)
    rids = [r for r in rids if len(store.index[r]["pages"]) >= 2]
    sample = rng.sample(rids, min(n, len(rids)))
    rejected = attempts = control_fail = 0
    for rid in sample:
        man, fl = store.published(rid)
        root = store.root(rid)
        rel = outbound.Release(rid, man, fl, root, store.lay)
        pid = rng.randrange(rel.meta["n_pages"])
        page, proof = store.fetch(rid, pid)
        try:
            outbound.open_page(rel, pid, page, proof, store.lay)
        except ValueError:
            control_fail += 1
        other = (pid + 1) % rel.meta["n_pages"]
        flip = bytearray(page)
        flip[rng.randrange(len(flip))] ^= 0x01
        bad_proof = [bytearray(x) for x in proof]
        bad_proof[0][0] ^= 0x01
        cases = [lambda: outbound.open_page(rel, pid, bytes(flip), proof, store.lay),
                 lambda: outbound.open_page(rel, other, page, proof, store.lay),
                 lambda: outbound.open_page(rel, pid, page, [bytes(x) for x in bad_proof],
                                            store.lay),
                 lambda: outbound.open_page(rel, pid, page, proof[1:], store.lay)]
        mflip = bytearray(man)
        mflip[rng.randrange(len(mflip))] ^= 0x01
        cases.append(lambda: outbound.Release(rid, bytes(mflip), fl, root, store.lay))
        fflip = bytearray(fl["ext"])
        fflip[rng.randrange(10, len(fflip))] ^= 0x01
        cases.append(lambda: outbound.Release(rid, man, {**fl, "ext": bytes(fflip)}, root,
                                              store.lay))
        for case in cases:
            attempts += 1
            try:
                case()
            except (ValueError, zstd.ZstdError):
                rejected += 1
    return {"releases": len(sample), "attempts": attempts, "rejected": rejected,
            "control_failures": control_fail}


def determinism(eco, mods, store, rng, n=12):
    lay = outbound.layout()
    files = outbound.shard_files(eco)
    differ = 0
    for f in rng.sample(files, min(n, len(files))):
        sh = mods["common"].zload(f)
        rec, _ = outbound.build_release(eco, mods, sh, lay)
        rid = outbound.shard_id(eco, sh)
        man, fl = store.published(rid)
        pages = [store.fetch(rid, i)[0] for i in range(len(store.index[rid]["pages"]))]
        if rec["manifest"] != man or rec["pages"] != pages or rec["filters"] != fl:
            differ += 1
    return {"rebuilt": min(n, len(files)), "differ": differ}


def main(ecos, log=print):
    mods = l11.modules()
    out = {}
    for eco in ecos:
        t0 = time.time()
        store = outbound.Store(eco)
        rng = random.Random(f"20261113:{eco}:check")
        r = {"equivalence": equivalence(eco, mods, store, log)}
        r.update(filters_and_routing(eco, store))
        r["tamper"] = tamper(eco, store, rng)
        r["determinism"] = determinism(eco, mods, store, rng)
        r["wall_s"] = time.time() - t0
        store.close()
        out[eco] = r
        log(f"check {eco}: {json.dumps({k: v for k, v in r.items() if k != 'equivalence'})}")
        log(f"check {eco}: equivalence {json.dumps(r['equivalence'])[:600]}")
    prev = common.BUILD / "check.json"
    old = json.loads(prev.read_text()) if prev.is_file() else {}
    old.update(out)
    common.save_json(prev, old)
    bad = [e for e, r in out.items() if r["equivalence"]["differ_units"] or r["misrouted"]
           or r["filter_false_negatives"] or r["tamper"]["rejected"] != r["tamper"]["attempts"]
           or r["tamper"]["control_failures"] or r["determinism"]["differ"]]
    if bad:
        raise SystemExit(f"check failed for {', '.join(bad)} (see build/check.json)")
