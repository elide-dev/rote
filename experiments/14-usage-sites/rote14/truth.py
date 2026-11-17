"""Ground truth and workload (never read by the client).

**Ground truth** is experiment 00's own references answer, recomputed from
each consumer configuration's *local* facts (the consumer's own extraction of
every dependency): for a target `t` whose defining unit is `D`, the scope is
00's `dependents_scope(D)` (every dependency unit whose closure contains `D`,
and `D` itself) and the answer is every occurrence `(unit, file, line, col,
len)` in those units whose target is `t`. A scope unit without references
facts makes the answer refused, as in 00. The scope rules are 00's, restated:

* Rust: rustdoc dependency units whose rustc extern closure contains `D`,
  or whose `self_key` is `D` (00 `v2.Closures`);
* JVM: indexed dependency units with `D` in `closure_keys` or `self_key == D`,
  where indexed counts Kotlin-only units too (00's rule counts javac's index only);
* TypeScript: dependency doc units with facts whose tsc closure, plus the
  ambient environment's closure, contains `D` (00 `rotets.analyze.RunGraph`).

**Workload.**

* `sampled`: 00's sampled references queries (seed 20261113) exactly as 12
  captured them (12 drops a query whose scope has a unit without producer
  facts, and counts it).
* `popular-url` (Rust): per popular release with an `html_root_url`, the
  documentation-link targets `url|<root><page>` into it (rustdoc's form for
  most cross-crate references), ranked and drawn as `popular`.
* `own-popular` (JVM, where 11/interface kept the consumer's own index): per
  popular release, the `popular_top` targets the consumer's own code uses most.
* `popular`: per configuration, the releases with the most dependent units
  (top `popular_auto` by scope size) plus the configured well-known releases
  present in the closure; per such release `D`, the `popular_top` targets
  into `D` used by the most distinct units, then `popular_random` further
  targets into `D` drawn with the seed.

Targets are rewritten into the binder's identity space (`t`): Rust and
TypeScript release identities (`name@version`, as 11's local comparison and
12's `qi`), TypeScript merged targets in 11's `merge_order`; JVM unit keys
as they are.
"""

import json
import random
import re
import sys
from collections import Counter, defaultdict
from compression import zstd

from . import common, own

HEX = re.compile(r"\b[0-9a-f]{64}\b")
FACTS = {"rust": common.EXP00 / "build" / "facts",
         "jvm": common.EXP00 / "jvm" / "build" / "facts",
         "ts": common.EXP00 / "ts" / "build" / "facts"}
WORKLOAD12 = common.EXP12 / "build" / "workload"


def indexed(u):
    """A JVM unit 00 indexed for references: Java (javac) or Kotlin (kotlinc) files."""
    c = u.get("counts") or {}
    return c.get("classes_indexed", 0) > 0 or c.get("kotlin_files_indexed", 0) > 0


def _zjson(path):
    return json.loads(zstd.decompress(path.read_bytes()))


class Graph:
    """00's unit graph of one configuration and its references scope rule."""

    def __init__(self, eco, run):
        self.eco = eco
        self.run = run
        self.dir = FACTS[eco] / run
        self.summary = json.loads((self.dir / "units.json").read_text())
        self.units = self.summary["units"]
        self.by_key = {}
        for u in self.units:
            if eco == "ts" and not (u["tool"] == "tsdoc" and u["key"] is not None):
                continue
            self.by_key.setdefault(u["key"], u)
        if eco == "rust":
            self.rustc = {u["key"]: u for u in self.units if u["tool"] == "rustc"}
            self.deps = [u for u in self.units if u["tool"] == "rustdoc"
                         and u["package"].get("kind") in ("registry", "refused")]
        elif eco == "jvm":
            # 00's "indexed" units, with Kotlin counted: 00's `dependents_scope` tests
            # `classes_indexed` (javac's Java index) only, which predates 00's Kotlin index and
            # drops pure-Kotlin libraries (okio-jvm, ktor-*, kotlinx-*) whose local facts carry
            # Kotlin references to `D`. A unit indexed by either tool is in scope.
            self.deps = [u for u in self.units if u["package"]["kind"] in ("registry", "refused")
                         and u.get("facts") and indexed(u)]
        else:
            self.tsc = {u["key"]: u for u in self.units if u["tool"] == "tsc"}
            self.deps = [u for u in self.units if u["tool"] == "tsdoc"
                         and u["package"].get("kind") in ("registry", "refused") and u.get("facts")]
            self.env = frozenset(self._close([u["key"] for u in self.units
                                              if u["tool"] == "tsc" and u.get("ambient")]))
        self.memo = {}

    def _close(self, start):
        seen, stack = set(), list(start)
        while stack:
            k = stack.pop()
            if k in seen or k not in self.tsc:
                continue
            seen.add(k)
            stack.extend(self.tsc[k]["externs"])
        return seen

    def closure(self, u):
        k = u["key"]
        if k not in self.memo:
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
                self.memo[k] = frozenset(self._close([k])) | self.env if k else frozenset()
        return self.memo[k]

    def scope(self, d):
        if self.eco == "ts":
            return [u for u in self.deps if u["key"] == d or d in self.closure(u)]
        return [u for u in self.deps if u.get("self_key") == d or d in self.closure(u)]

    def facts(self, u):
        return _zjson(self.dir / u["facts"]) if u.get("facts") else None

    def identity(self):
        """unit key -> release identity (`name@version`) for registry units."""
        out = {}
        for u in self.units:
            p = u.get("package") or {}
            if u.get("key") and p.get("kind") == "registry":
                out.setdefault(u["key"], f"{p['name']}@{p['version']}")
        return out


def answer(graph, scope, target, cache):
    """00's references answer as a multiset of [unit key, file, line, col, len], or refused."""
    hits, refused = [], []
    for u in scope:
        if u["key"] not in cache:
            f = graph.facts(u)
            idx = defaultdict(list)
            for o in (f or {}).get("references") or ():
                idx[o["target"]].append([u["key"], o["file"], o["line"], o["col"], o["len"]])
            cache[u["key"]] = None if f is None or f.get("references") is None else idx
        idx = cache[u["key"]]
        if idx is None:
            refused.append(u["key"])
            continue
        hits.extend(idx.get(target, ()))
    return sorted(hits), refused


def client_target(eco, q, ident, merge_order):
    if eco == "jvm":
        return q
    t = HEX.sub(lambda m: ident.get(m.group(0), m.group(0)), q)
    return merge_order(t) if eco == "ts" else t


def sampled(eco):
    wl = _zjson(WORKLOAD12 / f"{eco}.json.zst")
    return [q for q in wl["queries"] if q["op"] == "references"], wl["excluded"]


def build(eco, cfg, mods, log=print):
    """Write build/truth/<eco>.json.zst: queries with truth, per run."""
    wcfg = cfg["workload"]
    merge_order = mods["ts"].merge_order
    qs, excluded12 = sampled(eco)
    by_run = defaultdict(list)
    for q in qs:
        by_run[q["run"]].append(q)
    runs = sorted(p.parent.relative_to(FACTS[eco]).as_posix()
                  for p in FACTS[eco].glob("*/*/units.json"))
    clients = {f.name[:-len(".json.zst")].replace("__", "/") for f in
               (common.L11_BUILD / eco / "clients").glob("*.json.zst")}
    runs = [r for r in runs if r in clients]
    own_runs = set(own.jvm_runs()) if eco == "jvm" else set()
    roots = common.zload(mods["rust"].TABLES / "releases.json.zst") if eco == "rust" else {}
    out = {"ecosystem": eco, "runs": {}, "excluded12": excluded12}
    for run in runs:
        g = Graph(eco, run)
        ident = g.identity()
        cache = {}
        rows = []
        seen = set()

        def add(kind, q, d):
            if q in seen:
                return
            seen.add(q)
            scope = g.scope(d)
            hits, refused = answer(g, scope, q, cache)
            rows.append({"kind": kind, "q": q, "t": client_target(eco, q, ident, merge_order),
                         "d": d, "release": ident.get(d), "d_unit": (g.by_key.get(d) or {}).get("unit"),
                         "scope": sorted(u["key"] for u in scope),
                         "truth": hits, "refused": refused})

        for q in by_run.get(run, ()):
            add("sampled", q["q"], q["q"].split("|", 1)[0])
        # Popular releases: most dependents, plus the configured well-known ones.
        defining = {}
        for u in g.units:
            p = u.get("package") or {}
            if p.get("kind") != "registry":
                continue
            if eco == "rust" and u["tool"] != "rustc":
                continue
            if eco == "ts" and u["tool"] != "tsdoc":
                continue
            if eco == "jvm" and u not in g.deps:
                continue
            defining[u["key"]] = p["name"]
        size = {d: len(g.scope(d)) for d in defining}
        auto = sorted(size, key=lambda d: (-size[d], ident.get(d, d)))[:wcfg["popular_auto"]]
        named = [d for d in sorted(defining, key=lambda d: ident.get(d, d))
                 if defining[d] in set(wcfg["popular_named"][eco])]
        rng = random.Random(f"{wcfg['seed']}:{eco}:{run}")
        for d in list(dict.fromkeys(auto + named)):
            users = defaultdict(set)
            for u in g.scope(d):
                if u["key"] not in cache:
                    answer(g, [u], "", cache)
                idx = cache[u["key"]] or {}
                for t in idx:
                    if t.split("|", 1)[0] == d:
                        users[t].add(u["key"])
            ranked = sorted(users, key=lambda t: (-len(users[t]), t))
            top = ranked[:wcfg["popular_top"]]
            rest = ranked[wcfg["popular_top"]:]
            pick = top + (rng.sample(rest, min(wcfg["popular_random"], len(rest))) if rest else [])
            for t in pick:
                add("popular", t, d)
        # Popular-url (Rust): rustdoc renders references to a dependency item whose
        # crate declares html_root_url as a link to that URL, not as the item; those
        # are most of Rust's cross-crate references. Targets `url|<D's root><page>`.
        if eco == "rust":
            for d in list(dict.fromkeys(auto + named)):
                root = (roots.get(ident.get(d)) or {}).get("html_root")
                if not root:
                    continue
                users = defaultdict(set)
                for u in g.scope(d):
                    if u["key"] not in cache:
                        answer(g, [u], "", cache)
                    for t in cache[u["key"]] or {}:
                        if t.startswith("url|" + root):
                            users[t].add(u["key"])
                ranked = sorted(users, key=lambda t: (-len(users[t]), t))
                top, rest = ranked[:wcfg["popular_top"]], ranked[wcfg["popular_top"]:]
                for t in top + (rng.sample(rest, min(wcfg["popular_random"], len(rest)))
                                if rest else []):
                    add("popular-url", t, d)
        # Own-popular (JVM, where 11/interface kept the consumer's own index): the
        # targets in each popular release used most by the consumer's own code.
        if eco == "jvm" and run in own_runs:
            idx = own.jvm_own(run)
            key_of_unit = {u.get("unit"): u["key"] for u in g.units if u.get("unit")}
            for d in list(dict.fromkeys(auto + named)):
                rel_ = (g.by_key.get(d) or {}).get("unit")
                cand = sorted(((sum(tc.values()), f"{d}|{sym}|{kind}")
                               for (r, sym, kind), (tc, _) in idx.items()
                               if r == rel_ and key_of_unit.get(r) == d and sum(tc.values())),
                              key=lambda x: (-x[0], x[1]))
                for _, t in cand[:wcfg["popular_top"]]:
                    add("own-popular", t, d)
        out["runs"][run] = {"queries": rows, "ident": {k: v for k, v in ident.items()},
                            "popular_releases": [ident.get(d, d) for d in dict.fromkeys(auto + named)]}
        log(f"  truth {eco} {run}: {len(rows)} queries")
    common.zsave(common.TRUTH / f"{eco}.json.zst", out, level=9)
    return out
