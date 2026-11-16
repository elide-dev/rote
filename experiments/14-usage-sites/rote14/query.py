"""Client side: closure-wide references through outbound shards, filters and 11's binder.

For a target `t` whose defining unit is `D`, in one consumer configuration:

1. **Candidates.** The binder's dependency units whose closure in the lock
   graph (11's client inputs) contains `D`, or that are `D`: 00's scope rule
   evaluated on the client's own graph. Grouped by release (outbound shard).
2. **Filter.** Per candidate release, the query keys in a slot naming
   another release are checked against the release's `ext` xor filter,
   which the closure manifest carries. Keys in the release's own slot are
   fetched unfiltered in `D`'s own release (its references to itself) and
   skipped in every other release (there they bind to that release, not to
   `D`).
3. **Fetch.** One page per remaining (release, key), routed by the release's
   directory (also in the closure manifest), all in one round trip; each page
   is verified by its Merkle path, decompressed and decoded.
4. **Bind.** Every posting under a query key is bound per candidate unit of
   that release with 11's rules (`l11`), and kept when it binds to `t`.
   Edges that do not bind are recorded with 11's cause and never guessed.

Query keys: Rust `name@~compat|item` (the defining release's slot), or for a
link to D's documentation `url|<D's html_root_url><page>` the stored form
`url|@root:name@~compat|<page>`; JVM
`x|sym|kind`, plus `self|sym|kind` in `D`'s own jar; TypeScript the target
with each component's release replaced by its import slot `name@*`
(components sorted), plus `@global:<chain>` for every chain the consumer's
merge table renders as `t`.

Cost model (13's): the closure manifest is cached; a query costs one round
trip if any page is fetched, one more if a dependent lookup was needed (a
Rust or TypeScript route witness over a dependency's interface, a JVM
pairwise table), plus bytes (pages and Merkle proofs) over bandwidth, plus the
measured local work.
"""

import bisect
import json
import time
from collections import Counter, defaultdict

from . import common, l11, outbound


def slotted(eco, mods, t):
    if eco == "rust":
        head, sep, rest = t.partition("|")
        name, version = mods["rust"].split_release(head)
        return mods["rust"].slot_of(name, version) + sep + rest
    if eco == "ts":
        out = []
        for c in t.split(" & "):
            owner, sep, rest = c.partition("|")
            if owner == "toolchain" or not sep:
                out.append(c)
                continue
            try:
                name, _ = mods["ts"].split_release(owner)
            except Exception:  # not a release owner
                out.append(c)
                continue
            out.append(f"{name}@*{sep}{rest}")
        return " & ".join(sorted(out))
    return "x|" + t.partition("|")[2]


class Client:
    def __init__(self, eco, client, store, mods):
        self.eco, self.mods, self.store = eco, mods, store
        c0 = time.process_time()
        self.link = l11.link(eco, client, mods)
        self.link_cpu_s = time.process_time() - c0
        c0 = time.process_time()
        self.units = self.link.units()                     # unit key -> outbound shard id
        self.graph(client)
        self.releases = {}
        self.own_slot = {}
        self.missing = set()
        man_bytes = flt_bytes = 0
        for rid in sorted(set(self.units.values())):
            pub = store.published(rid)
            if pub is None:
                self.missing.add(rid)
                continue
            rel = outbound.Release(rid, pub[0], {"ext": pub[1]["ext"]}, store.root(rid),
                                   store.lay)
            rel.filters["all"] = outbound.filters.load(pub[1]["all"])
            rel.filters["bloom"] = outbound.filters.load(pub[1]["bloom"])
            self.releases[rid] = rel
            self.own_slot[rid] = rel.meta["own"]
            man_bytes += rel.manifest_bytes
            flt_bytes += rel.filter_bytes["ext"]
        self.manifest_cpu_s = time.process_time() - c0
        self.manifest_bytes, self.filter_bytes = man_bytes, flt_bytes
        self.pages = {}

    # -- the client's own lock graph (11's client inputs)
    def graph(self, client):
        eco = self.eco
        units = client["units"]
        self.rows = {u["key"]: u for u in units if u.get("key")}
        self.memo = {}
        if eco == "rust":
            self.rustc = {u["key"]: u for u in units if u["tool"] == "rustc"}
            def ident(u):
                p = u.get("package") or {}
                return (p.get("name"), p.get("version"), u["target"], u["crate"])
            by = defaultdict(list)
            for u in self.rustc.values():
                by[ident(u)].append(u["key"])
            self.self_keys = {k: set(by.get(ident(self.rows[k]), ())) for k in self.units}
            self.def_release = {k: f"{u['package']['name']}@{u['package']['version']}"
                                for k, u in self.rustc.items() if (u.get("package") or {}).get("name")}
        elif eco == "jvm":
            self.def_release = {k: u["sha"] for k, u in self.rows.items()}
        else:
            env = set(client["env"])
            self.env = self._close([u["key"] for u in units
                                    if f"{u['name']}@{u['version']}" in env])
            self.def_release = {k: f"{u['name']}@{u['version']}" for k, u in self.rows.items()}

    def _close(self, start):
        seen, stack = set(), list(start)
        while stack:
            k = stack.pop()
            if k in seen or k not in self.rows:
                continue
            seen.add(k)
            stack.extend(self.rows[k]["externs"])
        return frozenset(seen)

    def closure(self, k):
        if k not in self.memo:
            u = self.rows[k]
            if self.eco == "rust":
                seen, stack = set(), [x for x in u["externs"] if x in self.rustc]
                while stack:
                    x = stack.pop()
                    if x in seen:
                        continue
                    seen.add(x)
                    stack.extend(y for y in self.rustc[x]["externs"] if y in self.rustc)
                self.memo[k] = frozenset(seen)
            elif self.eco == "jvm":
                self.memo[k] = frozenset(u.get("closure_keys") or ())
            else:
                self.memo[k] = self._close([k]) | self.env
        return self.memo[k]

    def candidates(self, d):
        if self.eco == "rust":
            return sorted(k for k in self.units if d in self.self_keys[k] or d in self.closure(k))
        return sorted(k for k in self.units if k == d or d in self.closure(k))

    def keys(self, t, rid, own, d_rel):
        eco = self.eco
        if eco == "rust" and t.startswith("url|"):
            # A link to D's documentation (rustdoc renders a dependency item with an
            # html_root_url as a URL): stored as `url|@root:<D's slot>|<page>`.
            root = (self.link.b.releases.get(d_rel) or {}).get("html_root")
            if not root or not t.startswith("url|" + root):
                return []
            name, version = self.mods["rust"].split_release(d_rel)
            slot = self.mods["rust"].slot_of(name, version)
            return [(slot, f"url|@root:{slot}|{t[len('url|') + len(root):]}")]
        ks = [slotted(eco, self.mods, t)]
        if eco == "jvm" and own:
            ks = ["self|" + t.partition("|")[2]] + ks
        if eco == "ts":
            ks += ["@global:" + q for q in self.link.inverse.get(t, ())]
        return [(l11.key_of(eco, k if eco != "rust" else "p" + k)[0] if eco != "jvm"
                 else k.partition("|")[0], k) for k in ks]

    # -- pages
    def page(self, rid, pid, st):
        got = self.pages.get((rid, pid))
        if got is not None:
            return got
        t0 = time.perf_counter()
        data, proof = self.store.fetch(rid, pid)
        t1 = time.perf_counter()
        ents = outbound.open_page(self.releases[rid], pid, data, proof, self.store.lay)
        keys = [k for k, _ in ents]
        t2 = time.perf_counter()
        st["read_s"] += t1 - t0
        st["open_s"] += t2 - t1
        st["pages"] += 1
        st["bytes"] += len(data) + 32 * len(proof)
        self.pages[(rid, pid)] = (keys, ents)
        return keys, ents

    def query(self, t, d, warm=False):
        """Answer one closure-wide references query. Returns (answer multiset, stats)."""
        if not warm:
            self.pages = {}
        st = Counter()
        st["read_s"] = st["open_s"] = 0.0
        wit0 = getattr(self.link, "witness_lookups", 0)
        tab0 = sum(getattr(self.link, "table_fetches", Counter()).values())
        tbytes0 = getattr(self.link, "table_bytes", 0)
        t0 = time.perf_counter()
        cands = self.candidates(d)
        d_rel = self.def_release.get(d)
        by_rel = defaultdict(list)
        for k in cands:
            by_rel[self.units[k]].append(k)
        answer, unbound = Counter(), {}
        info = {"cand_units": len(cands), "cand_releases": len(by_rel), "no_outbound": 0,
                "filtered_out": 0, "checked": 0, "passed": 0, "fp": 0, "members": 0,
                "nonmembers": 0, "fp_all": 0, "fp_bloom": 0, "using_producer": 0, "using_answer": set()}
        hashes, seen = {}, set()
        for rid in sorted(by_rel):
            rel = self.releases.get(rid)
            if rel is None:
                info["no_outbound"] += 1
                for k in by_rel[rid]:
                    unbound[(k, None)] = "release has no outbound shard (not produced)"
                continue
            own = rid == d_rel
            own_slot = self.own_slot[rid]
            keys = self.keys(t, rid, own, d_rel)
            ext_keys = [x for x in keys if l11.external(self.eco, x[0], own_slot)]
            # Keys in the release's own slot can only bind to its own items: fetched
            # unfiltered in D's own release, never elsewhere (another version's self
            # references bind to that version, not to the consumer's D).
            fetch = [x for x in keys if x not in ext_keys] if own else []
            passed = False
            if ext_keys:
                info["checked"] += 1
                hs = [hashes.setdefault(k, outbound.filters.key_hash(k)) for _, k in ext_keys]
                passed = any(h in rel.filters["ext"] for h in hs)
                if passed:
                    info["passed"] += 1
                    fetch += ext_keys
                else:
                    info["filtered_out"] += 1
                    info["nonmembers"] += 1
                    info["fp_all"] += any(h in rel.filters["all"] for h in hs)
                    info["fp_bloom"] += any(h in rel.filters["bloom"] for h in hs)
            if not fetch:
                continue
            info["keys_max"] = max(info.get("keys_max", 0), len(ext_keys))
            found, found_ext = [], False
            for slot, k in fetch:
                ek = outbound.entry_key(slot, k)
                pid = rel.route(ek)
                if pid is None:
                    continue
                before = st["pages"]
                pkeys, ents = self.page(rid, pid, st)
                is_ext = (slot, k) in ext_keys
                if is_ext:
                    info["pages_filtered"] = info.get("pages_filtered", 0) + st["pages"] - before
                else:
                    info["pages_own"] = info.get("pages_own", 0) + st["pages"] - before
                i = bisect.bisect_left(pkeys, ek)
                if i < len(pkeys) and pkeys[i] == ek:
                    found.append(ents[i][1])
                    found_ext |= is_ext
            if found:
                info["using_producer"] += 1
            if passed:
                if found_ext:
                    info["members"] += 1
                else:
                    info["fp"] += 1
                    info["nonmembers"] += 1
                    info["fp_all"] += any(h in rel.filters["all"] for h in hs)
                    info["fp_bloom"] += any(h in rel.filters["bloom"] for h in hs)
            conds = rel.meta["conds"]
            for raw in found:
                posts = json.loads(raw)
                for ukey in by_rel[rid]:
                    for site, stored, variants in posts:
                        # An edge published under two query keys is bound once; a JVM
                        # site is bound as a whole (its pairwise path needs every edge).
                        mark = (ukey, site) if self.eco == "jvm" else (ukey, site, stored)
                        if mark in seen:
                            continue
                        vs = [[conds[v[0]], *v[1:]] for v in variants]
                        got = self.link.bind_site(ukey, site, stored, vs)
                        if got:  # a posting absent under this unit's condition binds nothing
                            seen.add(mark)
                        for val, cause, n in got:
                            if val is None:
                                unbound.setdefault((ukey, site), cause)
                            elif val == t:
                                answer[(ukey, site)] += n
                                info["using_answer"].add(rid)
        st["total_s"] = time.perf_counter() - t0
        info["using_answer"] = len(info["using_answer"])
        info.setdefault("keys_max", 0)
        info.setdefault("pages_filtered", 0)
        info.setdefault("pages_own", 0)
        info["witness_lookups"] = getattr(self.link, "witness_lookups", 0) - wit0
        info["table_fetches"] = sum(getattr(self.link, "table_fetches", Counter()).values()) - tab0
        st["bytes"] += getattr(self.link, "table_bytes", 0) - tbytes0
        info["rounds"] = (1 if st["pages"] else 0) + \
            (1 if info["witness_lookups"] or info["table_fetches"] else 0)
        return answer, unbound, info, st


def split_site(site):
    f, line, col, ln = site.rsplit(":", 3)
    return f, int(line), int(col), int(ln)
