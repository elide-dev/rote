"""Consumer side: demand-paged release objects and a demand binder.

`Session` fetches pages from the registry (`store.Server`) only when a lookup
needs them, verifies each against the release root it trusts (12's Merkle
proofs) and counts bytes, pages and round-trip levels. Nothing is fetched
per release beyond its manifest unless a lookup asks for it.

`DemandBinder` is experiment 11's JVM `Binder` with every whole-release table
replaced by a lookup: 11's own `bind_target` runs unchanged, over

* a lazy shard (`LazyShard`): `["iface"][mr]["members"].get(name)` and
  `["classes"]` membership are page lookups;
* a lazy class-to-jar table: the first jar in classpath order whose `c`
  section has the class (or member owner), instead of a dict of every class of
  every closure jar;
* lazy hierarchy: supertypes from `c`, subtypes from `s`, with 11's
  first-jar-wins rule for supertypes, so `related()` is exact;
* the name-family witness, Kotlin name witness and Kotlin package members of
  11 (`jvm_kotlin`), as lookups of `m`, `w` and `k`.

`check.py` proves the result is 11's: every sampled site binds to the same
values with the same cause as 11's whole-shard binder.
"""

import bisect
import json
import os
import time
from collections import Counter
from compression import zstd

from . import common, store


class Session:
    """One client session: a page cache, counters, and the trusted release roots."""

    def __init__(self, server, roots, cache=True):
        self.server, self.roots, self.cache = server, roots, cache
        self.L = common.layout12()
        self.manifests, self.pages = {}, {}
        self.stats = Counter()
        self.fetched = set()

    def manifest(self, sha):
        if sha not in self.manifests:
            if not self.server.has(sha):
                self.manifests[sha] = None
                return None
            data = self.server.manifest(sha)
            self.stats["bytes"] += len(data)
            self.stats["manifests"] += 1
            if self.roots.get(sha) is not None and common.sha(data) != self.roots[sha]:
                raise ValueError(f"manifest of {sha[:12]} does not match its release root")
            self.manifests[sha] = json.loads(zstd.decompress(data))
        return self.manifests[sha]

    def page(self, sha, i):
        key = (sha, i)
        if key in self.pages:
            self.stats["cache_hits"] += 1
            return self.pages[key]
        m = self.manifest(sha)
        data, proof = self.server.page(sha, i)
        self.stats["bytes"] += len(data) + 32 * len(proof)
        self.stats["pages"] += 1
        self.fetched.add(key)
        if not self.L.verify(data, i, m["pages"], proof, bytes.fromhex(m["root"])):
            raise ValueError(f"page {i} of {sha[:12]} failed verification")
        entries = self.L.decode_entries(zstd.decompress(data))
        entries = (entries, [k.decode() for k, _ in entries])   # entries and their keys, decoded once
        if self.cache:
            self.pages[key] = entries
        return entries

    def _leaves(self, sha, section, lo, hi=None):
        """Leaf pages that can hold keys in [lo, hi] (hi None: the key lo only)."""
        m = self.manifest(sha)
        top = (m or {}).get("dirs", {}).get(section)
        if not top:
            return []
        hi = lo if hi is None else hi
        firsts = [k for k, _ in top]
        di = max(0, bisect.bisect_right(firsts, lo) - 1)
        dj = max(0, bisect.bisect_right(firsts, hi) - 1)
        leaves = []
        if di == dj:
            entries, keys = self.page(sha, top[di][1])
            a = max(0, bisect.bisect_right(keys, lo) - 1)
            b = max(0, bisect.bisect_right(keys, hi) - 1)
            return [int.from_bytes(entries[i][1], "little") for i in range(a, b + 1)]
        for d in range(di, dj + 1):
            entries, keys = self.page(sha, top[d][1])
            leaves += [(k, int.from_bytes(v, "little")) for k, (_, v) in zip(keys, entries)]
        keys = [k for k, _ in leaves]
        a = max(0, bisect.bisect_right(keys, lo) - 1)
        b = max(0, bisect.bisect_right(keys, hi) - 1)
        return [leaves[i][1] for i in range(a, b + 1)]

    def get(self, sha, section, key):
        for leaf in self._leaves(sha, section, key):
            entries, keys = self.page(sha, leaf)
            i = bisect.bisect_left(keys, key)
            if i < len(keys) and keys[i] == key:
                return entries[i][1]
        return None

    def prefix(self, sha, section, prefix):
        hi = prefix + "\U0010ffff"
        out = []
        for leaf in self._leaves(sha, section, prefix, hi):
            entries, keys = self.page(sha, leaf)
            i = bisect.bisect_left(keys, prefix)
            while i < len(keys) and keys[i].startswith(prefix):
                out.append((keys[i], entries[i][1]))
                i += 1
        return out


# ------------------------------------------------------------------ lazy shard views

class LazyMembers:
    def __init__(self, s, sha, mr):
        self.s, self.sha, self.mr = s, sha, mr
        self._c = {}

    def get(self, name, default=None):
        if name not in self._c:
            p = f"{self.mr}\0{name}\0"
            rows = [[k[len(p):].split("\0", 1)[0], k[len(p):].split("\0", 1)[1], json.loads(v)]
                    for k, v in self.s.prefix(self.sha, "m", p)]
            self._c[name] = sorted(rows) or None
        v = self._c[name]
        return v if v is not None else default


class LazyClasses:
    """`it["classes"]` membership / lookup (real classes only, not member-only owners)."""

    def __init__(self, s, sha, mr):
        self.s, self.sha, self.mr = s, sha, mr
        self._c = {}

    def entry(self, cls):
        """None: absent; ("owner",): an owner with members only; ("class", [sup, ifs])."""
        if cls not in self._c:
            v = self.s.get(self.sha, "c", f"{self.mr}\0{cls}")
            self._c[cls] = None if v is None else (("owner",) if json.loads(v) is None
                                                   else ("class", json.loads(v)))
        return self._c[cls]

    def __contains__(self, cls):
        e = self.entry(cls)
        return e is not None and e[0] == "class"

    def get(self, cls, default=None):
        e = self.entry(cls)
        return e[1] if e is not None and e[0] == "class" else default


class LazyIface(dict):
    def __init__(self, s, sha, mr):
        super().__init__(members=LazyMembers(s, sha, mr), classes=LazyClasses(s, sha, mr))
        self.s, self.sha, self.mr = s, sha, mr

    def subtypes(self, x):
        p = f"{self.mr}\0{x}\0"
        return [k[len(p):] for k, _ in self.s.prefix(self.sha, "s", p)]

    def key(self, key):
        v = self.s.get(self.sha, "k", f"{self.mr}\0{key}")
        return None if v is None else json.loads(v)

    def names(self, simple):
        p = f"{self.mr}\0{simple}\0"
        return {(k[len(p):], json.loads(v)) for k, v in self.s.prefix(self.sha, "w", p)}


class LazyShard(dict):
    def __init__(self, s, sha, m):
        ifaces = {mr: LazyIface(s, sha, mr) for mr in m["mrs"]}
        super().__init__(release=m["release"], sha=sha, sources=m["sources"], variants=m["variants"],
                         iface=ifaces, table_only=m.get("table_only", False), conds=m.get("conds"))


# ------------------------------------------------------------------ demand binder

def demand_binder_class(jvm, jk):
    """A subclass of 11's JVM Binder (from the pinned snapshot) whose tables are lookups."""

    class DemandBinder(jvm.Binder):
        def __init__(self, client, session):
            self.session = session
            super().__init__(client, use_tables=True)
            self.links = {}
            self.table_stats = Counter()

        def shard(self, sha):
            if sha not in self.shards:
                m = self.session.manifest(sha) if sha else None
                self.shards[sha] = None if m is None else LazyShard(self.session, sha, m)
            return self.shards[sha]

        # -- 11 `bind_unit` conditions and `bind_refs` context, with lookups for tables
        def link(self, u):
            if u["key"] in self.links:
                return self.links[u["key"]]
            st = self._link(u)
            self.links[u["key"]] = st
            return st

        def _link(self, u):
            sh = self.shard(u["sha"])
            if sh is None or sh.get("table_only"):
                return {"cause": "release not produced"}
            if u["sources"] != sh["sources"]:
                return {"cause": "sources jar is not the release's own"}
            mr = str(u["mr_selected"])
            if mr not in sh["iface"]:
                return {"cause": "multi-release selection not produced"}
            n = str(u["release"])
            var = sh["variants"].get(n)
            if var is None or not var["refs"]:
                return {"cause": "no producer references at this --release"}
            order = [u] + [self.by_key[k] for k in u["closure_keys"] if k in self.by_key]
            unknown = [j["name"] for j in order if self.iface(j) is None]
            b = self

            class Table:
                """Class-to-jar: the first jar in classpath order with the class or member owner."""
                def __init__(self):
                    self.c = {}

                def get(self, cls, default=None):
                    if cls not in self.c:
                        self.c[cls] = next((j for j in order if (it := b.iface(j)) is not None
                                            and it["classes"].entry(cls) is not None), None)
                    return self.c[cls] if self.c[cls] is not None else default

            parents_c, children_c, related_c = {}, {}, {}

            def parents(cls):
                if cls not in parents_c:
                    ps = None
                    for j in order:
                        it = b.iface(j)
                        v = None if it is None else it["classes"].get(cls)
                        if v is not None:
                            sup, ifs = v
                            ps = [x for x in [sup, *ifs] if x]
                            break
                    parents_c[cls] = ps
                return parents_c[cls]

            def children(x):
                if x not in children_c:
                    cands = set()
                    for j in order:
                        it = b.iface(j)
                        if it is not None:
                            cands.update(it.subtypes(x))
                    children_c[x] = [c for c in sorted(cands) if x in (parents(c) or ())]
                return children_c[x]

            def related(cls):
                if cls not in related_c:
                    subs, stack = {cls}, [cls]
                    while stack:
                        for c in children(stack.pop()):
                            if c not in subs:
                                subs.add(c)
                                stack.append(c)
                    out_, stack = set(subs), list(subs)
                    while stack:
                        for x in parents(stack.pop()) or ():
                            if x not in out_:
                                out_.add(x)
                                stack.append(x)
                    related_c[cls] = out_
                return related_c[cls]

            class Kpkg:
                def __init__(self):
                    self.c = {}

                def get(self, key, default=None):
                    if key not in self.c:
                        hit = None
                        for j in order:
                            it = b.iface(j)
                            v = None if it is None else it.key(key)
                            if v is not None and v[2]:
                                hit = j
                                break
                        self.c[key] = hit
                    return self.c[key] if self.c[key] is not None else default

            kpkg = Kpkg()

            def make_ctx(classpath):
                prod_shas = {b.sha_of.get(c) for c in classpath}
                prod_by_ga = {jvm.ga(c): c for c in classpath}
                changed = [j for j in order[1:] if j["sha"] not in prod_shas]
                same = not changed and not unknown and \
                    {j["sha"] for j in order[1:]} == prod_shas - {None}
                by_ga = {j["name"]: j for j in order[1:]}
                # 11 (f06551e): a producer jar with no jar of its group:artifact on the closure.
                removed = sorted(g for g in prod_by_ga if g not in by_ga and g != u["name"])
                fam_cache = {}

                def prod_iface(coords):
                    psh = None if coords is None else b._shard_by_coords(coords)
                    return None if psh is None else psh["iface"].get(b._prod_mr(psh, n))

                def family_ok(name, cls):
                    key = (name, cls)
                    if key not in fam_cache:
                        ok, rel, blame = True, None, None
                        for j in changed:
                            it = b.iface(j)
                            if it is None:
                                ok = False
                                break
                            fc = it["members"].get(name) or []
                            if not fc:
                                continue
                            if rel is None:
                                rel = related(cls)
                            fc = sorted(tuple(x) for x in fc if x[0] in rel)
                            if not fc:
                                continue
                            pit = prod_iface(prod_by_ga.get(j["name"]))
                            if pit is None or fc != sorted(tuple(x) for x in pit["members"].get(name) or []
                                                           if x[0] in rel):
                                ok, blame = False, j["sha"]
                                break
                        fam_cache[key] = (ok, blame)
                    ok, blame = fam_cache[key]
                    if not ok:
                        b._blame = blame
                    return ok

                kcache = {}

                def kotlin_ok(name):
                    """11's jvm_kotlin.name_witness, over `w` lookups."""
                    if name not in kcache:
                        res = (True, None)
                        want = jk.spellings(name)
                        for j in changed:
                            it = b.iface(j)
                            if it is None:
                                res = (False, j["sha"])
                                break
                            mine = set().union(*(it.names(s) for s in want))
                            if not mine:
                                continue
                            pit = prod_iface(prod_by_ga.get(j["name"]))
                            theirs = set() if pit is None else set().union(*(pit.names(s) for s in want))
                            if mine != theirs:
                                res = (False, j["sha"])
                                break
                        kcache[name] = res
                    return kcache[name]
                return {"changed": changed, "same": same, "removed": removed, "family_ok": family_ok,
                        "by_ga": by_ga, "kotlin_ok": kotlin_ok, "kpkg": kpkg}

            base = make_ctx(var["classpath"])
            table = Table()
            leaves = None
            if base["removed"]:
                # 11's `removed_files` rule (bind_refs), decided per file on demand: a file whose
                # code reaches a removed jar (a target in it, or a class whose supertypes leave
                # the consumer closure) binds none of its sites.
                gone = set(base["removed"])
                gone_its, gone_unknown = [], False
                for c in var["classpath"]:
                    if jvm.ga(c) in gone:
                        psh = b._shard_by_coords(c)
                        it = None if psh is None else psh["iface"].get(b._prod_mr(psh, n))
                        if it is None:
                            gone_unknown = True
                        else:
                            gone_its.append(it)
                hier_cache = {}

                def leaves(cls):
                    if cls not in hier_cache:
                        hier_cache[cls] = False
                        stack, seen = [cls], set()
                        while stack:
                            c = stack.pop()
                            if c in seen:
                                continue
                            seen.add(c)
                            if any(c in it["classes"] for it in gone_its):
                                hier_cache[cls] = True
                                break
                            ps = parents(c)
                            if table.get(c) is None and ps is None:
                                if gone_unknown and not c.startswith(jvm.JDK_PREFIXES):
                                    hier_cache[cls] = True
                                    break
                                continue
                            stack.extend(ps or ())
                    return hier_cache[cls]
                leaves.gone = gone
            return {"u": u, "n": n, "table": table, "unknown": unknown, "leaves": leaves,
                    "base": base, "make_ctx": make_ctx, "ctx_cache": {}, "files": {}}

        def _bind_targets(self, st, targets, ctx):
            got, cause, blames = Counter(), None, set()
            for t in targets:
                self._blame = None
                v, c = self.bind_target(t, st["u"], st["table"], st["unknown"], ctx)
                if v is None:
                    cause = c
                    blames.add(self._blame)
                else:
                    got[v] += 1
            return got, cause, blames

        def stored(self, u, site):
            """The stored targets of one site at the unit's --release (one `r` lookup)."""
            v = self.session.get(u["sha"], "r", f"{u['release']}\0{site}")
            return None if v is None else json.loads(v)

        def file_sites(self, u, f):
            """{site: stored targets} of one source file of unit `u` (one `r` range)."""
            p = f"{u['release']}\0{f}:"
            return {k[len(f"{u['release']}\0"):]: json.loads(v)
                    for k, v in self.session.prefix(u["sha"], "r", p)
                    if jvm.file_of(k[len(f"{u['release']}\0"):]) == f}

        def file_removed(self, st, f):
            """11's removed_files membership for file `f`, from that file's sites only."""
            leaves = st["leaves"]
            if leaves is None:
                return False
            key = ("removed", f)
            if key not in st["files"]:
                hit = False
                for stored in self.file_sites(st["u"], f).values():
                    for t in stored:
                        owner, _, rest = t.partition("|")
                        if owner == "x":
                            coords, _, symkind = rest.partition("|")
                            sym = symkind.rpartition("|")[0]
                        elif owner in ("self", "toolchain"):
                            coords, sym = None, rest.rpartition("|")[0]
                        else:
                            hit = True
                            break
                        if coords and jvm.ga(coords) in leaves.gone:
                            hit = True
                            break
                        if not sym.startswith("src:") and leaves(sym.split("#", 1)[0]):
                            hit = True
                            break
                    if hit:
                        break
                st["files"][key] = hit
            return st["files"][key]

        def file_tainted(self, st, f):
            """11's tainted_files membership: some site of file `f` is unbound."""
            key = ("tainted", f)
            if key not in st["files"]:
                st["files"][key] = False
                for s, stored in self.file_sites(st["u"], f).items():
                    if self.bind_targets_at(st["u"], s, stored)[1]:
                        st["files"][key] = True
                        break
            return st["files"][key]

        def bind_site(self, u, site, targets=None):
            """(Counter of bound values, cause) for one reference site of unit `u`, as 11 binds it."""
            st = self.link(u)
            if "cause" in st:
                return Counter(), st["cause"]
            if targets is None:
                targets = self.stored(u, site)
            if targets is None:
                return Counter(), "site not stored at this --release"
            got, cause = self.bind_targets_at(u, site, targets)
            if got and not st["base"]["same"] and \
                    any(t.startswith("self|src:") for t in targets) and \
                    self.file_tainted(st, jvm.file_of(site)):
                return Counter(), "local target in a file with an unbound site"
            return got, cause

        def bind_targets_at(self, u, site, targets):
            """11's per-site binding (removed files, base context, pairwise table); no taint rule."""
            st = self.link(u)
            if self.file_removed(st, jvm.file_of(site)):
                return Counter(), "producer classpath jar absent from the consumer closure"
            ctx = jk.site_ctx(site, st["base"])
            got, cause, blames = self._bind_targets(st, targets, ctx)
            if cause and len(blames) == 1 and None not in blames:
                d_sha = next(iter(blames))
                key = (u["sha"], int(st["n"]), d_sha)
                path = jvm.PAIRWISE / f"{jvm.pairwise_key(*key)}.json.zst"
                if path.is_file():
                    data = path.read_bytes()
                    self.session.stats["bytes"] += len(data)
                    self.session.stats["pairwise_tables"] += 1
                    tab = json.loads(zstd.decompress(data))
                    if site not in set(tab["removed"]):
                        if key not in st["ctx_cache"]:
                            st["ctx_cache"][key] = st["make_ctx"](tab["classpath"])
                        got2, cause2, _ = self._bind_targets(st, tab["delta"].get(site, targets),
                                                             jk.site_ctx(site, st["ctx_cache"][key]))
                        if cause2 is None and got2:
                            return got2, None
            return (got, cause) if cause else (got, None)

        # -- declarations and exports (11 `bind_unit` without references), by key and prefix
        def unit_decl(self, u):
            """{"cause": ...} or {"dc": condition, "doc_ok": fn or None} for unit `u`."""
            k = ("decl", u["key"])
            if k not in self.links:
                sh = self.shard(u["sha"])
                mr = str(u["mr_selected"])
                if sh is None or sh.get("table_only"):
                    st = {"cause": "release not produced"}
                elif u["sources"] != sh["sources"]:
                    st = {"cause": "sources jar is not the release's own"}
                elif mr not in sh["iface"]:
                    st = {"cause": "multi-release selection not produced"}
                else:
                    conds = set(sh["conds"])
                    rel = f"{mr}@{u['release']}"
                    dc = rel if rel in conds else (None if any(c.startswith(f"{mr}@") for c in conds)
                                                   else mr)
                    if dc is None:
                        st = {"cause": "declarations not produced at this --release"}
                    else:
                        st = {"dc": dc, "doc_ok": self.doc_check_demand(u, sh) if "@" in dc else None}
                self.links[k] = st
            return self.links[k]

        def part_value(self, u, part, key):
            """(value, None) bound; (None, cause) unbound; (None, None) absent at this condition."""
            st = self.unit_decl(u)
            if "cause" in st:
                return None, st["cause"]
            raw = self.session.get(u["sha"], "d" if part == "declarations" else "e", key)
            if raw is None:
                return None, None
            v = next((x for x, ms in json.loads(raw) if st["dc"] in ms), None)
            if v is None:
                return None, None
            cause = st["doc_ok"](key, v) if st["doc_ok"] else None
            return (None, cause) if cause else (v, None)

        def exports_under(self, u, prefix):
            """(bound {key: value}, unbound {key: cause}) of exports whose name starts with prefix."""
            bound, unbound = {}, {}
            keys = sorted({k.split("\0", 1)[1] for k, _ in self.session.prefix(u["sha"], "n", prefix)})
            for key in keys:
                v, cause = self.part_value(u, "exports", key)
                if v is not None:
                    bound[key] = v
                elif cause:
                    unbound[key] = cause
            return bound, unbound

        def doc_check_demand(self, u, sh):
            """11's `Binder.doc_check` with class lists as lookups (same rule, same answers)."""
            var = sh["variants"].get(str(u["release"]))
            order = [self.by_key[k] for k in u["closure_keys"] if k in self.by_key]
            if var is None:
                return lambda key, v: "producer classpath of this --release unknown"
            pshas = {self.sha_of.get(c) for c in var["classpath"]}
            if None not in pshas and {j["sha"] for j in order} == pshas:
                return None
            own = self.iface(u)
            cons_its = [self.iface(j) for j in order]
            prod_its = []
            for c in var["classpath"]:
                psh = self._shard_by_coords(c)
                prod_its.append(None if psh is None else
                                psh["iface"].get(self._prod_mr(psh, str(u["release"]))))
            by_sha = {j["sha"]: it for j, it in zip(order, cons_its) if it is not None}
            prod_its = [it if it is not None else by_sha.get(self.sha_of.get(c))
                        for c, it in zip(var["classpath"], prod_its)]
            c_unknown = any(it is None for it in cons_its)
            p_unknown = any(it is None for it in prod_its)
            cons_l = [it for it in cons_its if it is not None]
            prod_l = [it for it in prod_its if it is not None]
            cache, mine_c = {}, {}

            def mine(c):
                if own is None:
                    return False
                if c not in mine_c:
                    mine_c[c] = c in own["classes"]
                return mine_c[c]

            def same(t):
                if mine(t) or t.startswith("java."):
                    return True
                if t not in cache:
                    ic = any(t in it["classes"] for it in cons_l)
                    ip = any(t in it["classes"] for it in prod_l)
                    cache[t] = ic == ip and not (not ic and c_unknown) and not (not ip and p_unknown)
                return cache[t]

            def supers_ok(cls):
                seen, stack = set(), [cls]
                while stack:
                    c = stack.pop()
                    if c in seen:
                        continue
                    seen.add(c)
                    if not same(c):
                        return False
                    if mine(c):
                        sup, ifs = own["classes"].get(c)
                        stack.extend(x for x in [sup, *ifs] if x)
                        if "$" in c:
                            stack.append(c.rsplit("$", 1)[0])
                return True

            sib_cache, one_cache = {}, {}

            def siblings(base):
                if base not in sib_cache:
                    sib_cache[base] = [(k, json.loads(v)[0][0])
                                       for k, v in self.session.prefix(u["sha"], "d", base)
                                       if "#" in k.rpartition("|")[0]
                                       and k.rpartition("|")[0].split("(", 1)[0] == base]
                return sib_cache[base]

            def check(key, value):
                path = key.rpartition("|")[0]
                sibs = siblings(path.split("(", 1)[0]) if "#" in path else []
                for k, v in sibs or [(key, value)]:
                    if k not in one_cache:
                        one_cache[k] = check_one(k, v)
                    if one_cache[k]:
                        return one_cache[k]
                return check_one(key, value)

            def check_one(key, value):
                path = key.rpartition("|")[0]
                cls, _, mem = path.partition("#")
                types = [cls]
                if "(" in mem:
                    params = mem.split("(", 1)[1].rstrip(")")
                    types += [t.split("<", 1)[0].rstrip("[]. ") for t in params.split(",") if t]
                sig = json.dumps((json.loads(value) or {}).get("signature"))
                types += [m.replace("/", ".") for m in jvm.DESC_CLASS.findall(sig)]
                if all(supers_ok(t) if t == cls else same(t) for t in types):
                    return None
                return "a type of the declaration resolves differently on the consumer classpath"
            return check

        def sites_for(self, u, slot_target):
            """Sites of unit `u` whose stored targets include `slot_target` (one `o` range)."""
            p = f"{u['release']}\0{slot_target}\0"
            return [k[len(p):] for k, _ in self.session.prefix(u["sha"], "o", p)]

    return DemandBinder


def now():
    return time.perf_counter(), time.process_time()


def elapsed(t):
    return time.perf_counter() - t[0], time.process_time() - t[1]


def rss_bytes():
    import resource
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r if os.uname().sysname == "Darwin" else r * 1024
