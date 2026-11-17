"""Experiment 11 at a pinned commit: snapshot, producer build, and a split binder.

11's binder binds a whole configuration at once. A closure-wide references
query needs the same decisions per edge, after fetching only the pages that
hold the queried target. This module splits 11's binder, unchanged in its
rules, into

* **link state** per (configuration, unit), computed once per closure from
  the client inputs and the published interface data: Rust condition class,
  chosen profile(s), sandwich mode and the witness context; JVM class-to-jar
  table, name-family witness context and pairwise-table access; TypeScript
  profile, slot versions, augmentation sets and the global merge table;
* **per-edge binding**: 11's own `_bind_ref` (Rust), `bind_target` (JVM) and
  `render_target` (TypeScript) applied to one stored edge.

Rust and TypeScript reuse 11's classes as they are: shards are loaded with
their references replaced by one probe edge, and the probe captures the
binder's per-unit context at the point 11 would bind references. The JVM
binder builds its context inside `bind_refs`; that function is reproduced
below line for line (split into state and per-site parts). `make check`
proves the split is exact: every reference site of every configuration binds
to the same values (and the same unbound sites) as 11's own `bind_all`.

11 is being extended by another worker, so its working tree and `build/` are
not stable inputs. `snapshot()` extracts 11's committed code at `PIN` into
`build/l11/` (one path constant patched so its inputs resolve to the real
experiment 00), and `build()` re-runs 11's producer side there.
"""

import functools
import importlib
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

from . import common

PIN = "9dd1884f53b95178a72b4437fa96676043d5e8c0"  # JVM: classpath soundness fix (f06551e) + producer classpath tables (13e5cab); was c6b646b; pairwise skip; Maven/Elide corpus v3, linkage, elide javac, Kotlin binder; was e066240 / 554491c / 7be9959
PIN_PATHS = ("experiments/11-link-binding/rote11", "experiments/11-link-binding/config",
             "experiments/11-link-binding/pyproject.toml")
PATCH = ("EXPERIMENTS = HERE.parent\n",
         "EXPERIMENTS = HERE.parents[2]  # rote14 snapshot: build/l11 -> experiments\n")
ENV_ALLOW = {"PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG"}
PROBE = "\x00rote14-probe"


def _git(*args):
    return subprocess.run(["git", *args], cwd=common.REPO, capture_output=True, check=True,
                          env={"PATH": os.environ.get("PATH", "")})


def snapshot():
    """Extract 11's code at PIN into build/l11 (idempotent). Returns the stamp."""
    tree = _git("rev-parse", f"{PIN}:experiments/11-link-binding/rote11").stdout.decode().strip()
    stamp_path = common.L11 / "stamp.json"
    stamp = {"pin": PIN, "rote11_tree": tree, "patch": PATCH[1].strip()}
    if stamp_path.is_file() and json.loads(stamp_path.read_text()) == stamp:
        return stamp
    import io
    import tarfile
    data = _git("archive", "--format=tar", PIN, *PIN_PATHS).stdout
    common.L11.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for m in tar.getmembers():
            parts = Path(m.name).parts
            if len(parts) < 3 or not (m.isfile() or m.isdir()):
                continue
            dest = common.L11.joinpath(*parts[2:])
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.extractfile(m).read())
    cpath = common.L11 / "rote11" / "common.py"
    text = cpath.read_text()
    if text.count(PATCH[0]) != 1:
        raise SystemExit("11 snapshot: path constant to patch not found exactly once")
    cpath.write_text(text.replace(PATCH[0], PATCH[1]))
    common.save_json(stamp_path, stamp)
    return stamp


def build(ecos, log=print):
    """Run 11's producer side (`python -m rote11 build`) in the snapshot, unless done."""
    stamp = snapshot()
    summ = common.L11_BUILD / "build-summary.json"
    done = json.loads(summ.read_text()) if summ.is_file() else {}
    todo = [e for e in ecos if e not in done or done[e].get("_rote14_pin") != PIN]
    if not todo:
        log(f"l11: reusing 11's producer outputs at {PIN[:12]} ({', '.join(ecos)})")
        return stamp
    env = {k: v for k, v in os.environ.items() if k in ENV_ALLOW or k.startswith("LC_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    log(f"l11: running 11's producer build at {PIN[:12]} for {', '.join(todo)} (niced)")
    subprocess.run([sys.executable, "-m", "rote11", "build", "--only", ",".join(todo)],
                   cwd=common.L11, env=env, check=True)
    done = json.loads(summ.read_text())
    for e in todo:
        done[e]["_rote14_pin"] = PIN
    summ.write_text(json.dumps(done, indent=1, sort_keys=True))
    return stamp


def modules():
    """11's modules from the snapshot (bytecode writing disabled)."""
    sys.dont_write_bytecode = True
    if str(common.L11) not in sys.path:
        sys.path.insert(0, str(common.L11))
    return {e: importlib.import_module(f"rote11.{e}") for e in common.ECOSYSTEMS} | \
        {"common": importlib.import_module("rote11.common")}


def clients(eco):
    return sorted((common.L11_BUILD / eco / "clients").glob("*.json.zst"))


# ------------------------------------------------------------------ symbolic keys

def key_of(eco, stored):
    """(slot, normalized symbolic target) under which a stored edge is published.

    Rust: the stored target without its witness character; the slot is its
    first `|` field (`serde@~1`, `toolchain`, `url`), except a documentation
    link `url|@root:serde@~1|<page>`, whose slot is the release it renders to
    (`serde@~1`). JVM: references bind by
    class name through the consumer's class-to-jar table, so the producer's
    defining coordinates are witness data, not part of the key: `x|sym|kind`
    for another jar, `self|sym|kind` for the release's own. TypeScript: the
    components of a merged target sorted; slot = the first non-toolchain
    component's import slot (`name@*`); globals by merge chain (`@global`).
    """
    if eco == "rust":
        t = stored[1:]
        if t.startswith("url|@root:"):
            # A link to a dependency's documentation under its html_root_url: it
            # renders as the bound release's URL, so it belongs to that slot.
            return t[len("url|@root:"):].partition("|")[0], t
        return t.partition("|")[0], t
    if eco == "jvm":
        owner, _, rest = stored.partition("|")
        if owner == "x":
            return "x", "x|" + rest.partition("|")[2]
        return owner, stored
    if stored.startswith("@global:"):
        q = stored[len("@global:"):].partition("|")[0]
        return "@global", "@global:" + q
    if stored.startswith("@mixed:"):
        return "@mixed", stored
    comps = sorted(stored.split(" & "))
    slot = next((c.partition("|")[0] for c in comps if not c.startswith("toolchain|")),
                "toolchain")
    return slot, " & ".join(comps)


def keys_of(eco, stored):
    """Every (slot, key) a stored edge is published under.

    A TypeScript global edge `@global:<chain>|<producer target>` renders to
    whatever the consumer's merge table holds for the chain, and that value
    contains the producer target's declarations. It is published under its
    chain (found through the consumer's inverse merge table) and also under
    its producer target (found by slotting the queried target), so that an
    edge whose chain the consumer's table lacks is still seen, and reported
    unbound, rather than missed."""
    out = [key_of(eco, stored)]
    if eco == "ts" and stored.startswith("@global:"):
        prod = stored[len("@global:"):].partition("|")[2]
        if prod:
            out.append(key_of(eco, prod))
    return out


def external(eco, slot, own):
    """Whether a slot names another release (the keys a usage-site filter needs).

    `own` is the release's own slot (Rust `name@~compat`, TS `name@*`)."""
    if eco == "rust":
        return "@~" in slot and slot != own
    if eco == "jvm":
        return slot == "x"
    return slot == "@global" or (slot.endswith("@*") and slot != own)


# ------------------------------------------------------------------ split binders

def _probe_shard(sh, conds):
    sh = dict(sh)
    sh["references"] = {"probe.rs:0:0:0" if conds else "probe": [[[PROBE], conds]]}
    return sh


class RustLink:
    """11's Rust binder, split. Link state: (cause) or (pids, sandwich, ctx)."""

    eco = "rust"

    def __init__(self, client, mods):
        self.m = mods["rust"]
        outer = self

        class Probe(self.m.Binder):
            def shard(self, rid):
                if rid not in self.shards:
                    p = self.m_shards / f"{rid}.json.zst"
                    sh = mods["common"].zload(p) if p.is_file() else None
                    self.shards[rid] = None if sh is None else \
                        _probe_shard(sh, sorted(sh["profiles"]))
                return self.shards[rid]

            def _bind_unit(self, row):
                outer._stack.append(row["key"])
                try:
                    return super()._bind_unit(row)
                finally:
                    outer._stack.pop()

            def _bind_ref(self, target, ec, file, ctx):
                if target == PROBE[1:] and ec == PROBE[0]:
                    outer.ctx[outer._stack[-1]] = ctx
                    # 11's route witness reads the dependency statuses known at the
                    # moment this unit's references are bound (binding order matters
                    # when a release has several units); keep that moment's view.
                    outer.status_at[outer._stack[-1]] = dict(self.status)
                    return None, "probe"
                return super()._bind_ref(target, ec, file, ctx)

        Probe.m_shards = self.m.SHARDS
        self._stack, self.ctx, self.status_at = [], {}, {}
        self.b = Probe(client)
        self.b.bind_all()
        self.state = {}
        for r in self.b.units():
            res = self.b.results[r["key"]]
            if res.get("unit_cause") or r["key"] not in self.ctx:
                self.state[r["key"]] = {"cause": res.get("unit_cause") or "unbound"}
                continue
            self.state[r["key"]] = {"pids": frozenset(res["profile"].split("+")),
                                    "sandwich": res["extra"].get("mode") == "sandwich",
                                    "ctx": self.ctx[r["key"]],
                                    "status": self.status_at[r["key"]]}
        self.witness_lookups = 0
        self._witness = self.b._route_witness

        def counted(*a):
            self.witness_lookups += 1
            return self._witness(*a)
        self.b._route_witness = counted

    def units(self):
        return {r["key"]: r["release_identity"] for r in self.b.units()}

    def pick(self, st, variants):
        """11's `pick` for one site: (variant payload, cause) or (None, None)."""
        pids = st["pids"]
        hit = [v for v in variants if pids & set(v[0])]
        if not hit:
            return None, None
        if st["sandwich"]:
            both = [v for v in variants if pids <= set(v[0])]
            if len(both) != 1:
                return None, "condition-dependent fact (consumer features between profiles)"
            return both[0], None
        return hit[0], None

    def bind_site(self, ukey, site, stored, variants):
        """[(value or None, cause, count)] for one stored edge at one site in unit `ukey`."""
        st = self.state[ukey]
        if "cause" in st:
            return [(None, st["cause"], None)]
        v, cause = self.pick(st, variants)
        if cause:
            return [(None, cause, None)]
        if v is None or not v[1]:
            return []
        self.b.status = st["status"]
        val, cause = self.b._bind_ref(stored[1:], stored[0], site.split(":", 1)[0], st["ctx"])
        return [(val, cause, v[1])]


class TsLink:
    """11's TypeScript binder, split. Link state: (cause) or (pid, ctx)."""

    eco = "ts"

    def __init__(self, client, mods):
        self.m = mods["ts"]
        outer = self

        class Probe(self.m.Binder):
            def shard(self, rid):
                if rid not in self.shards:
                    p = self.m_shards / f"{outer.m.safe(rid)}.json.zst"
                    sh = mods["common"].zload(p) if p.is_file() else None
                    self.shards[rid] = None if sh is None else \
                        _probe_shard(sh, sorted(sh["profiles"]))
                return self.shards[rid]

            def bind_unit(self, u):
                outer._cur = u["key"]
                return super().bind_unit(u)

            def render_target(self, t, ctx):
                if t == PROBE:
                    outer.ctx[outer._cur] = ctx
                    return None, "probe"
                return super().render_target(t, ctx)

        Probe.m_shards = self.m.SHARDS
        self._cur, self.ctx = None, {}
        self.b = Probe(client)
        self.b.bind_all()
        self.state = {}
        for u in self.b.units():
            res = self.b.results[u["key"]]
            if res.get("unit_cause") or u["key"] not in self.ctx:
                self.state[u["key"]] = {"cause": res.get("unit_cause") or "unbound"}
                continue
            self.state[u["key"]] = {"pid": res["profile"], "ctx": self.ctx[u["key"]]}
        # Inverse of the consumer's global merge table: merged value -> chains.
        self.inverse = {}
        for q, v in self.b.merge.items():
            if v is not None:
                self.inverse.setdefault(v[0], []).append(q)
        self.witness_lookups = 0
        self._witness = self.b.witness

        def counted(*a):
            self.witness_lookups += 1
            return self._witness(*a)
        self.b.witness = counted

    def units(self):
        return {u["key"]: f"{u['name']}@{u['version']}" for u in self.b.units()}

    def bind_site(self, ukey, site, stored, variants):
        st = self.state[ukey]
        if "cause" in st:
            return [(None, st["cause"], None)]
        v = next((x for x in variants if st["pid"] in x[0]), None)
        if v is None or not v[1]:
            return []
        val, cause = self.b.render_target(stored, st["ctx"])
        return [(val, cause, v[1])]


class JvmLink:
    """11's JVM binder, split: `bind_refs` reproduced as per-unit state + per-site binding."""

    eco = "jvm"

    def __init__(self, client, mods, use_tables=True):
        self.m = mods["jvm"]
        self.b = self.m.Binder(client, use_tables=use_tables)
        self.state = {}
        self.table_fetches = Counter()
        self.table_bytes = 0
        self._tables = {}
        for u in self.b.units():
            self.state[u["key"]] = self._link(u)

    def units(self):
        return {u["key"]: u["sha"] for u in self.b.units()}

    # -- 11 `Binder.bind_unit` (unit-level causes) and `bind_refs` (context), verbatim rules
    def _link(self, u):
        b, m = self.b, self.m
        sh = b.shard(u["sha"])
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
        order = [u] + [b.by_key[k] for k in u["closure_keys"] if k in b.by_key]
        table, unknown = {}, []
        for jar in order:
            it = b.iface(jar)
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
            it = b.iface(jar)
            for cls, (sup, ifs) in (it or {}).get("classes", {}).items():
                parents.setdefault(cls, [x for x in [sup, *ifs] if x])
        children = {}
        for cls, ps in parents.items():
            for x in ps:
                children.setdefault(x, []).append(cls)
        related_cache = {}
        kpkg = m.jvm_kotlin.package_members(order, b.iface)

        def related(cls):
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
            prod_shas = {b.sha_of.get(c) for c in classpath}
            prod_by_ga = {m.ga(c): c for c in classpath}
            changed = [j for j in order[1:] if j["sha"] not in prod_shas]
            same = not changed and not unknown and \
                {j["sha"] for j in order[1:]} == prod_shas - {None}
            by_ga = {j["name"]: j for j in order[1:]}
            removed = sorted(g for g in prod_by_ga if g not in by_ga and g != u["name"])
            fam_cache = {}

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
                        pc = prod_by_ga.get(j["name"])
                        psh = None if pc is None else b._shard_by_coords(pc)
                        pit = None if psh is None else psh["iface"].get(b._prod_mr(psh, n))
                        if pit is None or fc != sorted(tuple(x) for x in
                                                       pit["members"].get(name) or []
                                                       if x[0] in rel):
                            ok, blame = False, j["sha"]
                            break
                    fam_cache[key] = (ok, blame)
                ok, blame = fam_cache[key]
                if not ok:
                    b._blame = blame
                return ok
            return {"changed": changed, "same": same, "removed": removed,
                    "family_ok": family_ok, "by_ga": by_ga,
                    **m.jvm_kotlin.ctx_extras(b, kpkg, changed, prod_by_ga, n)}

        base = make_ctx(var["classpath"])
        # 11 (f06551e), verbatim: files whose code reaches a producer jar absent from the
        # consumer closure bind none of their sites.
        removed_files = set()
        if base["removed"]:
            gone = set(base["removed"])
            gone_classes, gone_unknown = set(), False
            for c in var["classpath"]:
                if m.ga(c) in gone:
                    psh = b._shard_by_coords(c)
                    it = None if psh is None else psh["iface"].get(b._prod_mr(psh, n))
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
                            if gone_unknown and not c.startswith(m.JDK_PREFIXES):
                                hier_cache[cls] = True
                                break
                            continue
                        stack.extend(parents.get(c, ()))
                return hier_cache[cls]
            for site, vals in sh["references"].items():
                stored = next((x for x, ns in vals if n in ns), None)
                f = m.file_of(site)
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
                    if coords and m.ga(coords) in gone:
                        removed_files.add(f)
                        break
                    if not sym.startswith("src:") and leaves(sym.split("#", 1)[0]):
                        removed_files.add(f)
                        break
        # 11: on another classpath, local targets in a file with an unbound site are unbound.
        # Which files those are needs the unit's final binding (11's bind_unit, tables included).
        tainted = set()
        if not base["same"] and hasattr(m, "file_of"):
            tainted = set(b.bind_unit(u)["extra"].get("tainted_files") or ())
        return {"u": u, "n": n, "table": table, "unknown": unknown, "tainted": tainted,
                "removed_files": removed_files,
                "base": base, "make_ctx": make_ctx, "ctx_cache": {}}

    def _bind_targets(self, st, targets, ctx):
        got, cause, blames = Counter(), None, set()
        for t in targets:
            self.b._blame = None
            v, c = self.b.bind_target(t, st["u"], st["table"], st["unknown"], ctx)
            if v is None:
                cause = c
                blames.add(self.b._blame)
            else:
                got[v] += 1
        return got, cause, blames

    def _table(self, key):
        if key not in self._tables:
            path = self.m.PAIRWISE / f"{self.m.pairwise_key(*key)}.json.zst"
            if not self.b.use_tables or not path.is_file():
                self._tables[key] = None
            else:
                self._tables[key] = self.m.common.zload(path)
                self.table_fetches[self.m.pairwise_key(*key)] += 1
                self.table_bytes += path.stat().st_size
        return self._tables[key]

    def bind_full_site(self, ukey, site, targets):
        """(Counter of bound values, cause or None) for a site's whole stored list."""
        st = self.state[ukey]
        if self.m.file_of(site) in st["removed_files"]:
            return Counter(), "producer classpath jar absent from the consumer closure"
        kt = self.m.jvm_kotlin.site_ctx
        got, cause, blames = self._bind_targets(st, targets, kt(site, st["base"]))
        if cause and len(blames) == 1 and None not in blames:
            d_sha = next(iter(blames))
            tab = self._table((st["u"]["sha"], int(st["n"]), d_sha))
            if tab is not None and site not in set(tab["removed"]):
                ck = (st["u"]["sha"], int(st["n"]), d_sha)
                if ck not in st["ctx_cache"]:
                    st["ctx_cache"][ck] = st["make_ctx"](tab["classpath"])
                got2, cause2, _ = self._bind_targets(st, tab["delta"].get(site, targets),
                                                     kt(site, st["ctx_cache"][ck]))
                if cause2 is None and got2:
                    return got2, None
        return got, cause

    def bind_site(self, ukey, site, stored, variants):
        st = self.state[ukey]
        if "cause" in st:
            return [(None, st["cause"], None)]
        v = next((x for x in variants if st["n"] in x[0]), None)
        if v is None or not v[1]:
            return []
        targets = [stored] * v[1] + list(v[2] if len(v) > 2 else ())
        got, cause = self.bind_full_site(ukey, site, targets)
        if got and st["tainted"] and self.m.file_of(site) in st["tainted"] and \
                any(t.startswith("self|src:") for t in targets):
            return [(None, "local target in a file with an unbound site", None)]
        out = []
        bound_here = 0
        for val, k in got.items():
            # Values bound from this stored edge: under the base context a target binds
            # to one value; a pairwise delta may rewrite the site, so report all values
            # and let the caller match the queried target.
            out.append((val, None, k))
            bound_here += k
        if cause:
            out.append((None, cause, None))
        return out


class DemandJvmLink:
    """16's demand binder as the JVM link step: 11's `bind_target` unchanged, over verified
    pages of 16's demand store fetched only when a site, class or name is looked up.

    No whole shard is loaded and no per-unit table is built over the closure. Per-file
    rules of 11's `bind_refs` (removed files, tainted files) are decided from that file's
    sites only (one `r` range). 16's `make check` and 14's `check` (with ROTE_JVM_LINK=demand)
    compare it with 11's whole-shard binder."""

    eco = "jvm"

    def __init__(self, client, mods, use_tables=True):
        exp16 = str(common.EXPERIMENTS / "16-demand-scaling")
        if exp16 not in sys.path:
            sys.path.insert(0, exp16)
        from rote16 import client as c16, store as s16
        self.m = mods["jvm"]
        self.session = c16.Session(s16.Server(), {})
        self.b = c16.demand_binder_class(mods["jvm"], mods["jvm"].jvm_kotlin)(client, self.session)
        self.b.use_tables = use_tables
        self.table_fetches = Counter()
        self._units = {u["key"]: u for u in self.b.units()}

    @property
    def table_bytes(self):
        return self.session.stats["bytes"]

    def units(self):
        return {k: u["sha"] for k, u in self._units.items()}

    def bind_site(self, ukey, site, stored, variants):
        u = self._units[ukey]
        st = self.b.link(u)
        if "cause" in st:
            return [(None, st["cause"], None)]
        v = next((x for x in variants if st["n"] in x[0]), None)
        if v is None or not v[1]:
            return []
        targets = [stored] * v[1] + list(v[2] if len(v) > 2 else ())
        p0 = self.session.stats["pairwise_tables"]
        got, cause = self.b.bind_site(u, site, targets)
        self.table_fetches["pairwise"] += self.session.stats["pairwise_tables"] - p0
        out = [(val, None, k) for val, k in got.items()]
        if cause:
            out.append((None, cause, None))
        return out


LINKS = {"rust": RustLink, "jvm": JvmLink, "ts": TsLink}


@functools.cache
def jvm_link_mode():
    """`whole` (11's whole shards) or `demand` (16's pages): ROTE_JVM_LINK, else the config."""
    mode = os.environ.get("ROTE_JVM_LINK")
    if not mode:
        import tomllib
        mode = tomllib.loads(common.CONFIG.read_text()).get("client", {}).get("jvm_link", "whole")
    if mode not in ("whole", "demand"):
        raise SystemExit(f"jvm_link must be whole or demand, not {mode!r}")
    return mode


def link(eco, client, mods):
    if eco == "jvm" and jvm_link_mode() == "demand":
        return DemandJvmLink(client, mods)
    return LINKS[eco](client, mods)
