"""JVM (Maven Central): intrinsic shards, interface tables, class-to-jar binding.

Producer side (`build`), from experiment 00's producer-backfill store only
(`00-useful-coverage/jvm/build/producer/facts/`, plus `jvm/corpus/producer/
maven-lock.json` naming closure jars by sha256):

* **Intrinsic shard** per release (one jar): declarations, exports and
  unresolved exports stored once per distinct value with the multi-release
  selections (`META-INF/versions/N`) it occurs under; references per
  `--release` variant, in symbolic form. A target `rel:<jar>|<symbol>|<kind>`
  becomes `self|...` for the release's own jar and `x|<producer's defining
  coordinates>|<symbol>|<kind>` otherwise; the defining jar is not part of the
  fact, only of the witness.
* **Interface table** per (release, multi-release selection): the classes it
  defines (binary names, superclass, interfaces) and its members by simple
  name, each with a signature-level digest.

Client side (`bind`): the condition is the consumer's multi-release selection
and `--release`; symbolic targets bind through a class-to-jar table built
from the closure's interface tables in classpath order (the unit's own jar,
then its closure as resolved); member references carry a name-family
witness: no jar the consumer has and the producer did not (by sha256) may
declare a member of that name unless the producer's version of the same
artifact declared exactly the same ones (no new override or overload).
"""

import functools
import glob
import json
import os
import re
from collections import Counter

from . import common, jvm_kotlin

NAME = "jvm"
ROOT = common.EXP00 / "jvm" / "build"


def producer_lock():
    """00's producer closure lock for the corpus revision its build tree holds (v1 or v2)."""
    rec = ROOT / "corpus-revision"
    rev = rec.read_text().strip() if rec.is_file() else "v3"
    return common.EXP00 / "jvm" / "corpus" / "producer" / f"maven-lock-{rev}.json"


OUT = common.BUILD / "jvm"
SHARDS = OUT / "shards"
CLIENTS = OUT / "clients"
MAKE = "make -C experiments/00-useful-coverage/jvm build run"
REL = re.compile(r"^rel:([0-9a-f]{64})\|(.*)$")
TYPE_KINDS = {"class", "interface", "enum", "annotation", "record"}


def require():
    common.require([ROOT / "facts", ROOT / "producer" / "facts" / "producer.json", producer_lock()], MAKE)


def safe_id(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


def coords_to_ident(coords):
    g, a, v = coords.split(":")[:3]
    return f"{g}:{a}@{v}"


JDK_PREFIXES = ("java.", "javax.", "jdk.", "sun.", "com.sun.", "org.w3c.", "org.xml.",
                "org.ietf.")


DESC_CLASS = re.compile(r"L([A-Za-z0-9_/$]+)[;<]")


def ga(coords):
    return ":".join(coords.split(":")[:2])


def sha_table(prod):
    """jar sha256 -> coordinates, for inventory releases and producer closure jars."""
    out = {rec["jar_sha256"]: rec["release"] for rec in prod["releases"]}
    for comps in json.loads(producer_lock().read_text()).get("releases", {}).values():
        for coords, files in comps.items():
            for fname, sha in files.items():
                if fname.endswith(".jar") and not fname.endswith("-sources.jar"):
                    out.setdefault(sha, coords)
    return out


def member_name(sym):
    """Simple member name of `pkg.Class#name(params)` (or None for a type)."""
    if "#" not in sym:
        return None
    return sym.split("#", 1)[1].split("(", 1)[0]


def iface_entry(fact):
    return common.digest({k: fact.get(k) for k in ("kind", "signature", "attrs", "deprecation")})


def interface_table(decls, jvm_names=None):
    classes, members = {}, {}
    for key, fact in decls.items():
        path, _, kind = key.rpartition("|")
        if "#" in path:
            members.setdefault(member_name(path), []).append(
                [path.split("#", 1)[0], key, iface_entry(fact)])
        elif kind in TYPE_KINDS:
            sig = fact.get("signature") or {}
            classes[path] = [sig.get("superclass"), sorted(sig.get("interfaces") or ())]
    jvm_kotlin.extend_table(classes, members, decls, jvm_names)
    for v in members.values():
        v.sort()
    return {"classes": classes, "members": members}


def build_release(rec, by_sha, pdir):
    rid = rec["release"]
    shard = {"release": rid, "sha": rec["jar_sha256"], "sources": rec.get("sources_sha256"),
             "variants": {}, "iface": {}, "declarations": {}, "exports": {},
             "unresolved_exports": {}, "references": {}}
    for v in rec.get("variants") or ():
        n, mr = v.get("release"), v.get("mr_selected")
        mrk = str(mr)
        iface = common.zload(pdir / safe_id(rid) / v["iface"])
        if mrk not in shard["iface"]:
            shard["iface"][mrk] = interface_table(iface.get("declarations") or {}, iface.get("jvm_names"))
        # Declarations of a release with Java sources join javadoc's doc comments and spans,
        # and javadoc resolves the sources at --release n: a member whose signature names a
        # newer platform type (java.util.concurrent.Flow at --release 8) is not documented.
        # So their condition is (multi-release selection, --release); class-file-only
        # declarations depend on the selection alone.
        dcond = mrk if n is None else f"{mrk}@{n}"
        for part in ("declarations", "exports"):
            for key, fact in (iface.get(part) or {}).items():
                _merge(shard[part], key, common.canonical(fact), dcond)
        unr = sorted(common.canonical(u) for u in iface.get("unresolved_exports") or ())
        _merge(shard["unresolved_exports"], "*", unr, dcond)
        cp = [by_sha_coords for by_sha_coords in (v.get("classpath") or rec.get("closure") or ())]
        shard["variants"][str(n)] = {"mr": mrk, "refs": bool(v.get("refs")), "classpath": cp}
        if v.get("refs"):
            refs = common.zload(pdir / safe_id(rid) / v["refs"])["references"]
            sites = {}
            for r in refs:
                sites.setdefault(common.site_of(r), []).append(symbolic(r["target"], rec, by_sha))
            for site, targets in sites.items():
                _merge(shard["references"], site, sorted(targets), str(n))
    for part in common.PARTS:
        shard[part] = {k: [[v, sorted(p)] for v, p in vals] for k, vals in shard[part].items()}
    size = common.zsave(SHARDS / f"{rec['jar_sha256']}.json.zst", shard)
    return {"bytes": size, "variants": len(shard["variants"]),
            "facts": {p: len(shard[p]) for p in common.PARTS}}


def build_classpath_tables(pdir, produced):
    """Interface-only shards for producer classpath jars that are not produced releases.

    00's producer publishes their class and member lists (`producer/facts/tables/`,
    ClassFacts over the jar, no facts). They let the binder compare classpaths where the
    producer compiled against such a jar (javadoc joins, name and family witnesses); a
    unit whose jar has only such a table is still "release not produced"."""
    out = {}
    for f in sorted((pdir / "tables").glob("*.json.zst")):
        t = common.zload(f)
        if t["sha"] in produced or not t["iface"]:
            continue
        shard = {"release": t["coords"], "sha": t["sha"], "sources": None, "table_only": True,
                 "variants": {n: {"mr": sel, "refs": False, "classpath": []}
                              for n, sel in t["variants"].items()},
                 "iface": {sel: interface_table(it["declarations"], it.get("jvm_names"))
                           for sel, it in t["iface"].items()}}
        for part in common.PARTS:
            shard.setdefault(part, {})
        out[t["sha"]] = common.zsave(SHARDS / f"{t['sha']}.json.zst", shard)
    return out


def symbolic(target, rec, by_sha):
    m = REL.match(target)
    if not m:
        return target  # toolchain|..., unresolved|...
    sha, rest = m[1], m[2]
    if sha == rec["jar_sha256"]:
        return "self|" + rest
    return f"x|{by_sha.get(sha, 'sha:' + sha)}|{rest}"


def _merge(table, key, value, cond):
    vals = table.setdefault(key, [])
    for v in vals:
        if v[0] == value:
            v[1].add(cond)
            return
    vals.append((value, {cond}))


def decl_cond(sh, mr, release):
    """The condition under which a unit's declarations/exports were produced, or None.

    `mr@N` when the release's declarations were joined with javadoc at --release N
    (Java sources), else the multi-release selection alone."""
    conds = {c for part in ("declarations", "exports") for vals in sh[part].values() for _, cs in vals
             for c in cs}
    if f"{mr}@{release}" in conds:
        return f"{mr}@{release}"
    if any(c.startswith(f"{mr}@") for c in conds):
        return None
    return mr


def file_of(site):
    return site.rsplit(":", 3)[0]


def build_clients(by_sha):
    out = 0
    for f in sorted(glob.glob(str(ROOT / "facts" / "*" / "*" / "units.json"))):
        d = json.loads(open(f).read())
        units = []
        for r in d["units"]:
            pkg = r.get("package") or {}
            m = r.get("material") or {}
            units.append({"key": r.get("key"), "kind": pkg.get("kind"), "name": pkg.get("name"),
                          "version": pkg.get("version"), "sha": pkg.get("checksum"),
                          "closure_keys": r.get("closure_keys") or [],
                          "release": m.get("release") if m.get("release") is not None
                          else d.get("jvm"),
                          "mr_selected": m.get("mr_selected"),
                          "sources": m.get("sources_sha256"),
                          "documented": bool(r.get("facts")),
                          "java_files": r.get("java_files")})
        client = {"config": f"{d['project']}/{d['config']}", "jvm": d.get("jvm"), "units": units}
        common.zsave(CLIENTS / f"{d['project']}__{d['config']}.json.zst", client)
        out += 1
    return out


def build(workers, log=print):
    require()
    prod = json.loads((ROOT / "producer" / "facts" / "producer.json").read_text())
    by_sha = sha_table(prod)
    pdir = ROOT / "producer" / "facts"
    stats = {}
    for i, rec in enumerate(prod["releases"], 1):
        if rec.get("status") != "ok":
            continue
        stats[rec["release"]] = build_release(rec, by_sha, pdir)
        if i % 25 == 0:
            log(f"jvm shards {i}/{len(prod['releases'])}")
    tables = build_classpath_tables(pdir, {r["jar_sha256"] for r in prod["releases"]
                                           if r.get("status") == "ok"})
    common.zsave(OUT / "tables" / "jars.json.zst", by_sha)
    clients = build_clients(by_sha)
    out = {"shards": len(stats), "shard_bytes": sum(s["bytes"] for s in stats.values()),
           "variants": sum(s["variants"] for s in stats.values()), "clients": clients,
           "classpath_tables": len(tables), "classpath_table_bytes": sum(tables.values())}
    out.update(build_pairwise(log))
    return out


def client_files():
    return sorted(CLIENTS.glob("*.json.zst"))


# ------------------------------------------------------------------ client: binder

class Binder:
    def __init__(self, client, use_tables=True):
        self.client = client
        self.use_tables = use_tables
        self.demand = Counter()
        self.tables_used = Counter()
        self.by_key = {u["key"]: u for u in client["units"] if u["key"]}
        self.jars = common.zload(OUT / "tables" / "jars.json.zst")
        self.sha_of = {}
        for sha, coords in sorted(self.jars.items()):
            self.sha_of.setdefault(coords, sha)
        self.shards = {}
        self.stats = Counter()
        self._blame = None

    def shard(self, sha):
        if sha not in self.shards:
            p = SHARDS / f"{sha}.json.zst"
            self.shards[sha] = common.zload(p) if sha and p.is_file() else None
        return self.shards[sha]

    def units(self):
        return [u for u in self.client["units"] if u["documented"] and u["kind"] == "registry"]

    def bind_all(self):
        return {u["key"]: self.bind_unit(u) for u in self.units()}

    def summary(self):
        return {"pairwise_tables_used": dict(self.tables_used),
                "pairwise_demand": {pairwise_key(*k): v for k, v in self.demand.items()}}

    def iface(self, unit):
        sh = self.shard(unit["sha"])
        if sh is None:
            return None
        return sh["iface"].get(str(unit["mr_selected"]))

    def bind_unit(self, u):
        res = {"release": f"{u['name']}@{u['version']}", "parts": {}, "unit_cause": None,
               "profile": None, "extra": {}}
        sh = self.shard(u["sha"])
        if sh is None or sh.get("table_only"):
            res["unit_cause"] = "release not produced"
            return res
        if u["sources"] != sh["sources"]:
            res["unit_cause"] = "sources jar is not the release's own"
            return res
        mr = str(u["mr_selected"])
        if mr not in sh["iface"]:
            res["unit_cause"] = "multi-release selection not produced"
            return res
        res["profile"] = f"mr={mr}"
        dc = decl_cond(sh, mr, u["release"])
        if dc is None:
            res["unit_cause"] = "declarations not produced at this --release"
            return res
        doc_ok = self.doc_check(u, sh) if "@" in dc else None
        for part in ("declarations", "exports"):
            bound, unbound = {}, {}
            for key, vals in sh[part].items():
                v = next((x for x, ms in vals if dc in ms), None)
                if v is None:
                    continue
                cause = doc_ok(key, v) if doc_ok else None
                if cause:
                    unbound[key] = cause
                else:
                    bound[key] = v
            res["parts"][part] = {"bound": bound, "unbound": unbound, "complete": not unbound}
        unr = next((x for x, ms in sh["unresolved_exports"].get("*", []) if dc in ms), [])
        res["parts"]["unresolved_exports"] = {"bound": {"*": Counter(unr)}, "unbound": {},
                                              "complete": True}
        res["parts"]["references"] = self.bind_refs(u, sh, res)
        return res

    def doc_check(self, u, sh):
        """Javadoc-joined declarations (Java sources) depend on the classpath.

        Javadoc documents a member (doc comment, span) only when the types its
        signature names, and the supertypes of its class, resolve. A
        declaration binds when every such type resolves on the consumer's
        closure exactly when it resolved on the producer's classpath (JDK types
        resolve on neither table, at the same --release). Returns a function
        from declaration key to an unbound cause or None."""
        var = sh["variants"].get(str(u["release"]))
        order = [self.by_key[k] for k in u["closure_keys"] if k in self.by_key]
        if var is None:
            return lambda key, v: "producer classpath of this --release unknown"
        pshas = {self.sha_of.get(c) for c in var["classpath"]}
        if None not in pshas and {j["sha"] for j in order} == pshas:
            return None  # byte-identical classpath
        own = self.iface(u) or {"classes": {}}

        def classes(its):
            out = set()
            for it in its:
                out.update(it["classes"])
            return out
        cons_its = [self.iface(j) for j in order]
        prod_its = []
        for c in var["classpath"]:
            psh = self._shard_by_coords(c)
            prod_its.append(None if psh is None else
                            psh["iface"].get(self._prod_mr(psh, str(u["release"]))))
        # A producer jar whose sha256 is on the consumer closure has that jar's table.
        by_sha = {j["sha"]: it for j, it in zip(order, cons_its) if it is not None}
        prod_its = [it if it is not None else by_sha.get(self.sha_of.get(c))
                    for c, it in zip(var["classpath"], prod_its)]
        c_unknown = any(it is None for it in cons_its)
        p_unknown = any(it is None for it in prod_its)
        cons = classes(it for it in cons_its if it is not None)
        prod = classes(it for it in prod_its if it is not None)
        mine = set(own["classes"])
        cache = {}

        def same(t):
            if t in mine or t.startswith("java."):
                return True
            if t not in cache:
                ic, ip = t in cons, t in prod
                # Not found beside a jar with no table: undetermined.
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
                if c in mine:
                    sup, ifs = own["classes"][c]
                    stack.extend(x for x in [sup, *ifs] if x)
                    if "$" in c:
                        stack.append(c.rsplit("$", 1)[0])
            return True

        # Javadoc's join of a member with its doc comment depends on the member's
        # overloads too: one unresolvable overload leaves its siblings undocumented.
        siblings = {}
        for k, vals in sh["declarations"].items():
            path = k.rpartition("|")[0]
            if "#" in path:
                siblings.setdefault(path.split("(", 1)[0], []).append((k, vals[0][0]))
        one_cache = {}

        def check(key, value):
            path = key.rpartition("|")[0]
            for k, v in siblings.get(path.split("(", 1)[0], [(key, value)]):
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
            # Every class the signature names (return, throws, generic bounds).
            sig = json.dumps((json.loads(value) or {}).get("signature"))
            types += [m.replace("/", ".") for m in DESC_CLASS.findall(sig)]
            if all(supers_ok(t) if t == cls else same(t) for t in types):
                return None
            return "a type of the declaration resolves differently on the consumer classpath"
        return check

    def bind_refs(self, u, sh, res):
        n = str(u["release"])
        var = sh["variants"].get(n)
        out = {"bound": {}, "unbound": {}, "complete": False}
        if var is None or not var["refs"]:
            for site in sh["references"]:
                out["unbound"][site] = "no producer references at this --release"
            return out
        # Class-to-jar table in classpath order: own jar, then the closure.
        order = [u] + [self.by_key[k] for k in u["closure_keys"] if k in self.by_key]
        table, unknown = {}, []
        for jar in order:
            it = self.iface(jar)
            if it is None:
                unknown.append(jar["name"])
                continue
            for cls in it["classes"]:
                table.setdefault(cls, jar)
            for name, ms in it["members"].items():
                for cls, _, _ in ms:
                    table.setdefault(cls, jar)
        parents = {}
        for jar in order:
            it = self.iface(jar)
            for cls, (sup, ifs) in (it or {}).get("classes", {}).items():
                parents.setdefault(cls, [x for x in [sup, *ifs] if x])
        children = {}
        for cls, ps in parents.items():
            for x in ps:
                children.setdefault(x, []).append(cls)
        related_cache = {}
        kpkg = jvm_kotlin.package_members(order, self.iface)

        def related(cls):
            """C, its subtypes in the closure, and every supertype of those."""
            if cls not in related_cache:
                subs, stack = {cls}, [cls]
                while stack:
                    for c in children.get(stack.pop(), ()):
                        if c not in subs:
                            subs.add(c)
                            stack.append(c)
                out_, stack = set(subs), list(subs)
                while stack:
                    for x in parents.get(stack.pop(), ()):
                        if x not in out_:
                            out_.add(x)
                            stack.append(x)
                related_cache[cls] = out_
            return related_cache[cls]

        def make_ctx(classpath):
            """Witness context against one producer classpath (the variant's, or a table's)."""
            prod_shas = {self.sha_of.get(c) for c in classpath}
            prod_by_ga = {ga(c): c for c in classpath}
            changed = [j for j in order[1:] if j["sha"] not in prod_shas]
            same = not changed and not unknown and \
                {j["sha"] for j in order[1:]} == prod_shas - {None}
            by_ga = {j["name"]: j for j in order[1:]}
            # A producer jar with no jar of its group:artifact on the consumer
            # closure: the consumer's javac may fail to attribute code the
            # producer's attributed, so no member choice carries over.
            removed = sorted(g for g in prod_by_ga if g not in by_ga and g != u["name"])
            fam_cache = {}

            def family_ok(name, cls):
                """No new or changed member named `name` in the hierarchy around `cls`.

                Javac picks a member by looking up from the receiver's static
                type (some subtype of `cls`) through its supertypes; a candidate
                can only change the choice if it is declared in one of those
                classes. Jars identical to the producer's (sha256) add nothing.
                """
                key = (name, cls)
                if key not in fam_cache:
                    ok, rel, blame = True, None, None
                    for j in changed:
                        it = self.iface(j)
                        if it is None:
                            ok = False
                            break
                        fc = it["members"].get(name) or []
                        if not fc:
                            continue
                        if rel is None:
                            rel = related(cls)
                        fc = sorted(tuple(m) for m in fc if m[0] in rel)
                        if not fc:
                            continue
                        pc = prod_by_ga.get(j["name"])
                        psh = None if pc is None else self._shard_by_coords(pc)
                        pit = None if psh is None else psh["iface"].get(self._prod_mr(psh, n))
                        if pit is None or fc != sorted(tuple(m) for m in
                                                       pit["members"].get(name) or []
                                                       if m[0] in rel):
                            ok, blame = False, j["sha"]
                            break
                    fam_cache[key] = (ok, blame)
                ok, blame = fam_cache[key]
                if not ok:
                    self._blame = blame
                return ok
            return {"changed": changed, "same": same, "removed": removed,
                    "family_ok": family_ok, "by_ga": by_ga,
                    **jvm_kotlin.ctx_extras(self, kpkg, changed, prod_by_ga, n)}

        base = make_ctx(var["classpath"])
        res["extra"]["classpath_changed"] = [f"{j['name']}@{j['version']}"
                                             for j in base["changed"]]
        res["extra"]["unknown_jars"] = unknown
        res["extra"]["same_classpath"] = base["same"]

        def bind_site(targets, ctx):
            got, cause, blames = Counter(), None, set()
            for t in targets:
                self._blame = None
                v, c = self.bind_target(t, u, table, unknown, ctx)
                if v is None:
                    cause = c
                    blames.add(self._blame)
                else:
                    got[v] += 1
            return got, cause, blames

        removed_files = set()
        if base["removed"]:
            # A file whose code reaches a removed jar (a target in it, or a class
            # whose supertypes leave the consumer closure) may not attribute on
            # the consumer: none of its sites bind.
            gone = set(base["removed"])
            gone_classes, gone_unknown = set(), False
            for c in var["classpath"]:
                if ga(c) in gone:
                    psh = self._shard_by_coords(c)
                    it = None if psh is None else psh["iface"].get(self._prod_mr(psh, n))
                    if it is None:
                        gone_unknown = True
                    else:
                        gone_classes.update(it["classes"])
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
                        if c in gone_classes:
                            hier_cache[cls] = True
                            break
                        if c not in table and c not in parents:
                            if gone_unknown and not c.startswith(JDK_PREFIXES):
                                hier_cache[cls] = True
                                break
                            continue
                        stack.extend(parents.get(c, ()))
                return hier_cache[cls]
            for site, vals in sh["references"].items():
                stored = next((x for x, ns in vals if n in ns), None)
                f = file_of(site)
                if stored is None or f in removed_files:
                    continue
                for t in stored:
                    owner, _, rest = t.partition("|")
                    if owner == "x":
                        coords, _, symkind = rest.partition("|")
                        sym = symkind.rpartition("|")[0]
                    elif owner in ("self", "toolchain"):
                        coords, sym = None, rest.rpartition("|")[0]
                    else:
                        removed_files.add(f)
                        break
                    if coords and ga(coords) in gone:
                        removed_files.add(f)
                        break
                    if not sym.startswith("src:") and leaves(sym.split("#", 1)[0]):
                        removed_files.add(f)
                        break
        complete = True
        blamed = {}
        stored_at = {}
        for site, vals in sh["references"].items():
            stored = next((x for x, ns in vals if n in ns), None)
            if stored is None:
                continue
            stored_at[site] = stored
            if file_of(site) in removed_files:
                out["unbound"][site] = "producer classpath jar absent from the consumer closure"
                complete = False
                continue
            got, cause, blames = bind_site(stored, jvm_kotlin.site_ctx(site, base))
            if cause:
                out["unbound"][site] = cause
                complete = False
                if len(blames) == 1 and None not in blames:
                    blamed.setdefault(next(iter(blames)), []).append(site)
            if got:
                out["bound"][site] = got
        # Pairwise binding tables: R's references recomputed by the registry with
        # one dependency replaced by the consumer's jar (keyed by its sha256).
        blame_count = Counter()
        for d_sha, sites in sorted(blamed.items()):
            key = (u["sha"], int(n), d_sha)
            self.demand[key] += len(sites)
            blame_count[d_sha] += len(sites)
            path = PAIRWISE / f"{pairwise_key(*key)}.json.zst"
            if not self.use_tables or not path.is_file():
                continue
            tab = common.zload(path)
            ctx = make_ctx(tab["classpath"])
            removed = set(tab["removed"])
            for site in sites:
                if site in removed:
                    continue
                targets = tab["delta"].get(site, stored_at[site])
                got, cause, _ = bind_site(targets, jvm_kotlin.site_ctx(site, ctx))
                if cause is None and got:
                    out["bound"][site] = got
                    del out["unbound"][site]
                    self.tables_used[pairwise_key(*key)] += 1
                    res["extra"]["pairwise_sites_bound"] = \
                        res["extra"].get("pairwise_sites_bound", 0) + 1
        res["extra"]["pairwise_blame"] = {self.jars.get(k, k): v for k, v in blame_count.items()}
        # A local-variable target (self|src:) holds only if javac attributed the enclosing
        # code as the producer's did. On another classpath, a file with any unbound site may
        # not attribute (a lambda parameter typed by an absent class is unresolved), so its
        # local targets are not bound.
        if not base["same"]:
            tainted = {file_of(s) for s in out["unbound"]}
            res["extra"]["tainted_files"] = sorted(tainted)
            for site in [s for s in out["bound"] if file_of(s) in tainted]:
                if any(t.startswith("self|src:") for t in stored_at[site]):
                    del out["bound"][site]
                    out["unbound"][site] = "local target in a file with an unbound site"
        out["complete"] = complete and not out["unbound"]
        return out

    def _shard_by_coords(self, coords):
        sha = self.sha_of.get(coords)
        return self.shard(sha) if sha else None

    @staticmethod
    def _prod_mr(psh, n):
        v = psh["variants"].get(n) or next(iter(psh["variants"].values()), None)
        return None if v is None else v["mr"]

    def bind_target(self, t, u, table, unknown, ctx):
        family_ok = ctx["family_ok"]
        owner, _, rest = t.partition("|")
        sym_kind = rest.split("|")
        if ctx.get("kotlin") and owner in ("x", "self", "toolchain") and len(sym_kind) >= 2 \
                and not sym_kind[-2].startswith("src:"):
            ok, blame = ctx["kotlin_ok"](jvm_kotlin.simple_name(sym_kind[-2]))
            if not ok:
                self._blame = blame
                return None, "Kotlin name changed in a jar the producer did not have"
        if ctx.get("removed") and owner == "unresolved":
            return None, "producer classpath jar absent from the consumer closure"
        if owner == "unresolved":
            if ctx["same"]:
                return t, None  # javac sees byte-identical inputs
            return None, "unresolved on the producer's classpath, classpath differs"
        if owner == "toolchain":
            sym = rest.rpartition("|")[0]
            name = member_name(sym)
            if name is not None and not family_ok(name, sym.split("#", 1)[0]):
                return None, "member family changed in a jar the producer did not have"
            return t, None
        if owner == "self":
            sym, _, kind = rest.rpartition("|")
            name = member_name(sym)
            if name is not None and not sym.startswith("src:") \
                    and not family_ok(name, sym.split("#", 1)[0]):
                return None, "member family changed in a jar the producer did not have"
            return f"{u['key']}|{rest}", None
        if owner == "x":
            _, _, symkind = rest.partition("|")
            sym, _, kind = symkind.rpartition("|")
            if sym.startswith("src:"):
                return None, "local target in another jar"
            cls = sym.split("#", 1)[0]
            jar = ctx.get("kpkg", {}).get(f"{sym}|{kind}") or table.get(cls)
            if jar is None:
                j = ctx["by_ga"].get(ga(rest.partition("|")[0]))
                self._blame = j["sha"] if j else None
                return None, "class absent from the consumer classpath" if not unknown else \
                    "class not found (closure jar without interface table)"
            name = member_name(sym)
            if name == "class" and kind == "field":
                name = None  # a class literal binds with its class
            if name is not None:
                it = self.iface(jar)
                if not any(k == f"{sym}|{kind}" for _, k, _ in it["members"].get(name, ())):
                    self._blame = jar["sha"]
                    return None, "member not declared by the bound class"
                if not family_ok(name, cls):
                    return None, "member family changed in a jar the producer did not have"
            return f"{jar['key']}|{symkind}", None
        return None, "unknown target form"


# ------------------------------------------------------------------ local facts

def local_facts(client_id):
    project, config = client_id.split("/")
    d = json.loads((ROOT / "facts" / project / config / "units.json").read_text())
    return {r["key"]: ROOT / "facts" / project / config / r["facts"] for r in d["units"]
            if r.get("facts") and (r.get("package") or {}).get("kind") == "registry"}


def compare_unit(bound, facts_path):
    facts = common.zload(facts_path)
    parts = bound["parts"]
    absent = "not in the producer facts of this condition" if parts else \
        (bound.get("unit_cause") or "unbound")
    if not parts:
        parts = {p: {"bound": {}, "unbound": {}, "complete": False} for p in common.PARTS}
    out = {}
    for p in ("declarations", "exports"):
        local = {k: common.canonical(v) for k, v in (facts.get(p) or {}).items()}
        out[p] = common.compare_keyed(parts[p]["bound"], parts[p]["unbound"], local,
                                      parts[p]["complete"], absent)
    local = Counter(common.canonical(x) for x in facts.get("unresolved_exports") or ())
    p = parts["unresolved_exports"]
    out["unresolved_exports"] = common.compare_multiset(
        {k: v for k, v in p["bound"].items() if v}, p["unbound"],
        {"*": local} if local else {}, p["complete"], absent)
    if facts.get("references") is not None:
        p = parts["references"]
        out["references"] = common.compare_multiset(p["bound"], p["unbound"],
                                                    common.ref_groups(facts["references"]),
                                                    p["complete"], absent)
    return out


def extra_metrics(rows):
    """The plan's JVM check: 00's 28 classpath-mismatched pairs, 21 of them differing.

    A pair here is a Java-sourced consumer unit whose producer variant at the
    same --release had another classpath (by sha256): exactly where 00's exact
    key differed and its references were rejected.
    """
    pairs = differing = 0
    refs_local = refs_equal = 0
    causes = Counter()
    for r in rows:
        for u in r["units"]:
            ch = (u.get("extra") or {}).get("classpath_changed")
            refs = u["parts"].get("references")
            if not ch or refs is None:
                continue
            pairs += 1
            differing += refs["different"] > 0
            refs_local += refs["local"]
            refs_equal += refs["equal"]
            causes.update(refs["unbound"])
    demand, used, sites = Counter(), Counter(), 0
    for r in rows:
        demand.update((r.get("binder_stats") or {}).get("pairwise_demand") or {})
        used.update((r.get("binder_stats") or {}).get("pairwise_tables_used") or {})
        for u in r["units"]:
            sites += (u.get("extra") or {}).get("pairwise_sites_bound", 0)
    return {"pairwise_tables_demanded": len(demand),
            "pairwise_reference_sites_demanded": sum(demand.values()),
            "pairwise_tables_consulted": len(used),
            "pairwise_reference_sites_bound": sites,"classpath_mismatched_pairs": pairs,
            "classpath_mismatched_pairs_differing": differing,
            "references_in_those_pairs": refs_local,
            "bound_equal_in_those_pairs": refs_equal,
            "unbound_in_those_pairs": dict(causes.most_common()),
            "by_language": jvm_kotlin.by_language(rows, ROOT / "facts")}


# ------------------------------------------------------------------ pairwise binding tables

PAIRWISE = OUT / "pairwise"
JAVA_PIN = "corretto-25.0.4.8.1"  # experiments/00-useful-coverage/jvm/mise.toml
JVM_FLAGS = ["-XX:+UseSerialGC", "-XX:TieredStopAtLevel=1"]  # 00's evaluation baseline
ENV_ALLOW = {"PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG"}


def tool_env(java_home):
    """Allowlisted environment, as 00's toolenv: no JAVA_TOOL_OPTIONS, CLASSPATH, tokens."""
    env = {k: v for k, v in os.environ.items() if k in ENV_ALLOW or k.startswith("LC_")}
    home = OUT / "home"
    home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home)
    env["JAVA_HOME"] = java_home
    env["PATH"] = os.pathsep.join([os.path.join(java_home, "bin"), env.get("PATH", "")])
    return env


PAIRWISE_WORKERS = 6
ELIDE_PIN = "github:elide-dev/elide@1.6.3+20261111"  # the repository's and 00/jvm's pin


@functools.lru_cache(maxsize=None)
def _elide_javac():
    return tuple(_elide_javac_cmd())


def elide_javac():
    return list(_elide_javac())


def _elide_javac_cmd():
    """`elide javac --` under sandbox-exec with the account's ~/.m2 and ~/.elide unreadable
    (Elide reads them whatever HOME says; see 00/jvm's toolenv.elide_cmd)."""
    import pwd
    import subprocess
    home = subprocess.run(["mise", "where", ELIDE_PIN], capture_output=True, text=True,
                          check=True).stdout.strip()
    acct = pwd.getpwuid(os.getuid()).pw_dir
    rules = "(version 1)(allow default)" + "".join(
        f'(deny file-read* (subpath "{os.path.realpath(os.path.join(acct, d))}"))'
        f'(deny file-write* (subpath "{os.path.realpath(os.path.join(acct, d))}"))' for d in (".m2", ".elide"))
    return ["/usr/bin/sandbox-exec", "-p", rules, os.path.join(home, "bin", "elide"), "javac", "--"]


def java_home():
    """The pinned JDK (same release as 00's JVM harness), located through mise."""
    import subprocess
    try:
        home = subprocess.run(["mise", "where", f"java@{JAVA_PIN}"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit(f"jvm pairwise tables need java {JAVA_PIN}: run `mise install` in "
                         "experiments/00-useful-coverage/jvm")
    out = subprocess.run([os.path.join(home, "bin", "javac"), "-version"], capture_output=True,
                         text=True)
    if out.returncode or not (out.stdout + out.stderr).strip().startswith("javac 25.0.4"):
        raise SystemExit(f"unexpected javac at {common.rel(home)}: {out.stdout}{out.stderr}")
    return home


def jar_files():
    """sha256 -> jar path, over 00's Maven and Elide repositories (read-only)."""
    import hashlib
    rec = ROOT / "corpus-revision"
    rev = rec.read_text().strip() if rec.is_file() else "v3"
    cache = OUT / "tables" / f"jar-files-{rev}.json"   # per 00 corpus revision (its caches differ)
    if cache.is_file():
        return json.loads(cache.read_text())
    out = {}
    for base in (ROOT / "m2", ROOT / "elide-m2"):
        for p in sorted(base.rglob("*.jar")):
            if p.name.endswith("-sources.jar"):
                continue
            out.setdefault(hashlib.sha256(p.read_bytes()).hexdigest(), str(p))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out, sort_keys=True))
    return out


def _jar_of(uri):
    if not uri.startswith("jar:file:"):
        return None
    path = uri[len("jar:file:"):].split("!/", 1)[0]
    while path.startswith("//"):
        path = path[1:]
    return path


def _target_of(occ, origins, self_key, jar_keys):
    """00's rotejvm.facts.target_of, verbatim in behaviour (kept local: 00 is read-only)."""
    file, line, col, length, symbol, kind, origin_idx = occ
    origin = origins[origin_idx]
    if origin == "unresolved":
        return f"unresolved|{symbol[len('unresolved:'):]}"
    if symbol.startswith(("local:", "local-type:")):
        return f"{self_key}|src:{symbol.split(':', 1)[1]}"
    if origin == "self-source":
        return f"{self_key}|{symbol}|{kind}"
    if origin == "builtin":
        return f"toolchain|builtin:{symbol}|{kind}"
    jar = _jar_of(origin)
    if jar is not None and "/lib/ct.sym" in jar:
        return f"toolchain|{symbol}|{kind}"
    if jar is not None:
        key = jar_keys.get(os.path.realpath(jar))
        return f"{key}|{symbol}|{kind}" if key else \
            f"unproduced:{jar.rsplit('/', 1)[-1]}|{symbol}|{kind}"
    if origin.startswith("jrt:"):
        return f"toolchain|{symbol}|{kind}"
    return f"other|{origin}|{symbol}"


def _run_wait4(cmd, env, cwd):
    """(exit, stdout+stderr, CPU of the process and its waited children): exact per process
    even when several tables are built at once."""
    import subprocess
    import tempfile
    with tempfile.TemporaryFile() as fo:
        proc = subprocess.Popen(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=fo,
                                stderr=subprocess.STDOUT)
        _, status, ru = os.wait4(proc.pid, 0)
        fo.seek(0)
        text = fo.read().decode("utf-8", "replace")
    return os.waitstatus_to_exitcode(status), text, ru.ru_utime + ru.ru_stime


def pairwise_key(r_sha, n, d_sha):
    return f"{r_sha}-r{n}-{d_sha}"


def build_pairwise_table(r_sha, n, d_sha, home, files_by_sha, by_sha):
    """R's references under --release n with D's jar replaced by `d_sha` (registry side)."""
    import shutil
    import subprocess
    import time
    sh = common.zload(SHARDS / f"{r_sha}.json.zst")
    var = sh["variants"][str(n)]
    d_coords = by_sha[d_sha]
    jar_sha = r_sha
    cp_coords = [c for c in var["classpath"] if ga(c) != ga(d_coords)] + [d_coords]
    cp_coords.sort()
    sha_of = {}
    for s, c in sorted(by_sha.items()):
        sha_of.setdefault(c, s)
    cp = []
    for c in cp_coords:
        f = files_by_sha.get(sha_of.get(c))
        if f is None:
            return {"status": f"jar file not on disk: {c}"}
        cp.append(f)
    r_jar = files_by_sha.get(jar_sha)
    src = ROOT / "sources" / (sh["sources"] or "-")
    if r_jar is None or not (src / ".complete").is_file():
        return {"status": "release jar or unpacked sources not on disk"}
    jfiles = []
    for dirpath, dirnames, filenames in os.walk(src):
        if os.path.relpath(dirpath, src).split(os.sep)[0] == "META-INF":
            dirnames[:] = []
            continue
        dirnames.sort()
        jfiles += [os.path.join(dirpath, f) for f in sorted(filenames)
                   if f.endswith(".java") and f != "module-info.java"]
    out = PAIRWISE / "work" / pairwise_key(r_sha, n, d_sha)
    shutil.rmtree(out, ignore_errors=True)
    (out / "classes").mkdir(parents=True)
    (out / "files.txt").write_text("\n".join(sorted(jfiles)) + "\n")
    env = tool_env(home)
    tools_dir = ROOT / "tools" / "classes"

    def cmd(enc):
        # 00's producer indexes with `elide javac` (in-process: no -J flags); so do the tables.
        return [*elide_javac(), f"-Xplugin:RoteIndex out={out / 'index.json'} root={src}",
                "-processorpath", str(tools_dir), "-proc:none", "-implicit:none",
                "--release", str(n), "-encoding", enc, "-nowarn", "-Xmaxerrs", "100000",
                "-XDshould-stop.ifError=FLOW", "-XDshould-stop.ifNoError=FLOW",
                "-cp", ":".join([r_jar, *cp]), "-d", str(out / "classes"), f"@{out / 'files.txt'}"]
    t0 = time.time()
    indexes, cpu, code = [], 0.0, None
    if jfiles:
        code, text, cpu = _run_wait4(cmd("UTF-8"), env, out)
        if "unmappable character" in text:
            code, text, cpu2 = _run_wait4(cmd("ISO-8859-1"), env, out)
            cpu += cpu2
        index_path = out / "index.json"
        if not index_path.is_file():
            return {"status": f"javac produced no index (exit {code})", "cpu_s": cpu}
        indexes.append(json.loads(index_path.read_text()))
    # Kotlin sources: kotlinc + 00's RoteKotlinIndex on the same classpath.
    kidx, kcpu, kexit = jvm_kotlin.pairwise_kotlin(ROOT.parent, home, env, src, [r_jar, *cp], n, jfiles, out)
    cpu += kcpu
    if kidx is not None:
        indexes.append(kidx)
    elif kexit is not None:
        return {"status": f"kotlinc produced no index (exit {kexit})", "cpu_s": cpu}
    if not indexes:
        return {"status": "no sources to index", "cpu_s": cpu}
    jar_keys = {os.path.realpath(f): f"rel:{s}" for s, f in files_by_sha.items()}
    rec = {"jar_sha256": jar_sha}
    sites = {}
    for index in indexes:
        for o in index["occurrences"]:
            t = _target_of(o, index["origins"], f"rel:{jar_sha}", jar_keys)
            sites.setdefault(f"{o[0]}:{o[1]}:{o[2]}:{o[3]}", []).append(symbolic(t, rec, by_sha))
    base = {}
    for site, vals in sh["references"].items():
        v = next((x for x, ns in vals if str(n) in ns), None)
        if v is not None:
            base[site] = v
    delta = {s: sorted(v) for s, v in sites.items() if sorted(v) != base.get(s)}
    removed = sorted(s for s in base if s not in sites)
    shutil.rmtree(out, ignore_errors=True)
    table = {"release": sh["release"], "n": n, "dependency": d_coords, "classpath": cp_coords,
             "delta": delta, "removed": removed, "javac_exit": code,
             "kotlinc_exit": kexit, "cpu_s": cpu,
             "wall_s": time.time() - t0}
    size = common.zsave(PAIRWISE / f"{pairwise_key(r_sha, n, d_sha)}.json.zst", table, level=19)
    return {"status": "built", "cpu_s": cpu, "wall_s": table["wall_s"], "bytes": size,
            "delta_sites": len(delta), "removed_sites": len(removed)}


def pairwise_demand():
    """(R sha, --release, D sha) the corpus' bindings blame, from a binder pass without tables."""
    demand = Counter()
    for f in client_files():
        b = Binder(common.zload(f), use_tables=False)
        b.bind_all()
        demand.update(b.demand)
    return demand


def pairwise_enumeration(prod, by_sha):
    """Consumer-independent table count: every (R, --release, D, other inventory version of D)."""
    inv_by_ga = {}
    for rec in prod["releases"]:
        if rec.get("status") == "ok":
            inv_by_ga.setdefault(ga(rec["release"]), set()).add(rec["release"])
    n = 0
    for rec in prod["releases"]:
        for v in rec.get("variants") or ():
            if not v.get("refs"):
                continue
            for c in v.get("classpath") or ():
                n += len(inv_by_ga.get(ga(c), set()) - {c})
    return n


def build_pairwise(log=print):
    prod = json.loads((ROOT / "producer" / "facts" / "producer.json").read_text())
    by_sha = sha_table(prod)
    demand = pairwise_demand()
    # A blamed jar outside the producer inventory (a consumer's own component reached
    # through linkage, e.g. ktor-client-okhttp-jvm) has no published facts: no table.
    skipped = [k for k in demand if k[0] not in by_sha or k[2] not in by_sha]
    for k in skipped:
        del demand[k]
    if skipped:
        log(f"jvm pairwise: {len(skipped)} demanded tables name a jar outside the producer inventory; skipped")
    home = java_home()
    files = jar_files()
    stats = []
    import concurrent.futures as cf

    def one(item):
        (r_sha, n, d_sha), edges = item
        st = build_pairwise_table(r_sha, n, d_sha, home, files, by_sha)
        st.update({"release": by_sha.get(r_sha), "n": n, "dependency": by_sha.get(d_sha),
                   "edges_waiting": edges})
        return st
    # Independent javac runs (one work directory each); CPU is per process (wait4).
    with cf.ThreadPoolExecutor(max_workers=PAIRWISE_WORKERS) as pool:
        for i, st in enumerate(pool.map(one, sorted(demand.items())), 1):
            stats.append(st)
            log(f"jvm pairwise {i}/{len(demand)}: {st['release']} r{st['n']} with {st['dependency']}: "
                f"{st['status']} {st.get('cpu_s', 0):.1f} CPU-s")
    built = [s for s in stats if s["status"] == "built"]
    enum = pairwise_enumeration(prod, by_sha)
    mean_cpu = sum(s.get("cpu_s", 0) for s in built) / len(built) if built else None
    return {"pairwise_demand": len(demand), "pairwise_built": len(built),
            # Building every consumer-independent table at the mean measured cost per table.
            "pairwise_enumeration_cpu_s_estimate": enum * mean_cpu if mean_cpu is not None else None,
            "pairwise_cpu_s": sum(s.get("cpu_s", 0) for s in stats),
            "pairwise_bytes": sum(s.get("bytes", 0) for s in built),
            "pairwise_enumeration_consumer_independent": enum,
            "pairwise_tables": stats}
