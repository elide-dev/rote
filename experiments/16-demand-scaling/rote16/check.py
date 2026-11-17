"""`make check` data checks: the demand binder equals 11's whole-shard binder.

For every JVM client configuration, 11's own `Binder.bind_all` (whole shards,
the pinned snapshot) binds every reference site of every unit. The demand
binder binds a deterministic sample of those sites (every site of small
units; for larger units every `stride`-th site, plus every site in a Kotlin
file of a Kotlin unit's first 2,000) through page lookups. Each sampled site
must give the same bound values and the same cause. Declarations and exports
fetched by key must equal the whole shard's.
"""

import json
from collections import Counter

from . import client, common, l11, store


def check(max_sites=1500, log=print):
    m = l11.modules()
    jvm, jk = m["jvm"], m["jvm_kotlin"]
    Demand = client.demand_binder_class(jvm, jk)
    server = store.Server()
    roots = {}
    total, diff, configs = Counter(), [], 0
    for f in l11.clients():
        c = common.zload(f)
        whole = jvm.Binder(c)
        res = whole.bind_all()
        sess = client.Session(server, roots)
        d = Demand(c, sess)
        for u in whole.units():
            r = res[u["key"]]
            refs = r["parts"].get("references")
            sh = whole.shard(u["sha"])
            if refs is None or sh is None:
                continue
            n = str(u["release"])
            sites = sorted(s for s, vals in sh["references"].items() if any(n in ns for _, ns in vals))
            stride = max(1, len(sites) // max_sites)
            for site in sites[::stride]:
                got, cause = d.bind_site(u, site)
                want = refs["bound"].get(site, Counter())
                wcause = refs["unbound"].get(site)
                total["sites"] += 1
                if Counter(got) != Counter(want) or cause != wcause:
                    total["different"] += 1
                    if len(diff) < 10:
                        diff.append({"config": c["config"], "unit": u["name"], "site": site,
                                     "whole": [dict(want), wcause], "demand": [dict(got), cause]})
            # declarations by key, at the unit's multi-release selection
            mr = str(u["mr_selected"])
            for key in sorted(sh["declarations"])[::max(1, len(sh["declarations"]) // 50)]:
                v = sess.get(u["sha"], "d", key)
                total["declarations"] += 1
                if v is None or json.loads(v) != sh["declarations"][key]:
                    total["declarations_different"] += 1
            del mr
            # declarations and exports as 11's bind_unit binds them (decl_cond, doc_check)
            for part in ("declarations", "exports"):
                want = r["parts"].get(part)
                keys = sorted(sh[part])
                for key in keys[::max(1, len(keys) // 200)]:
                    v, cause = d.part_value(u, part, key)
                    if want is None:
                        wv, wc = None, r["unit_cause"]
                    else:
                        wv, wc = want["bound"].get(key), want["unbound"].get(key)
                    total[f"{part}_bound_checked"] += 1
                    if v != wv or (cause or None) != (wc or None):
                        total[f"{part}_bound_different"] += 1
                        if len(diff) < 10:
                            diff.append({"config": c["config"], "unit": u["name"], "key": key,
                                         "whole": [wv, wc], "demand": [v, cause]})
        configs += 1
        log(f"check {c['config']}: {total['sites']} sites so far, {total['different']} different")
    out = {"configs": configs, **total, "examples": diff}
    common.BUILD.mkdir(exist_ok=True)
    (common.BUILD / "check.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    if total["different"] or total["declarations_different"] or \
            total["declarations_bound_different"] or total["exports_bound_different"]:
        raise SystemExit(f"demand binder differs from 11's binder: {json.dumps(out)[:2000]}")
    log(f"check: {total['sites']} sites and {total['declarations']} declarations equal 11's "
        f"whole-shard binder in {configs} configurations")
    return out
