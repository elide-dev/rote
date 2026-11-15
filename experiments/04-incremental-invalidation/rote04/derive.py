"""Derived state, the clean-rebuild oracle, and incremental maintenance strategies.

Layers compared against the clean oracle after every transition:

  facts       served unit key -> (facts digest, produced facets)
  bindings    unit -> {reference target: binding}. A binding is
              ("bound", target unit, "decl:<path|kind>" | "url:<url>"),
              ("unresolved", target self key) or ("external", class).
  refs_to     target unit -> {source unit: ((sub, count, coords digest), ...)}
              (the "who references X" postings)
  unresolved  wanted-but-absent target self key -> {source units}
  names       exported final segment -> {(unit, export key)} (prefix postings)
  views       view -> (selection, missing, units without references,
              references recipe, resolver)
  answers     query id -> (result, complete, reasons)

Strategies:

  clean       rebuild every layer from the inventory (the reference).
  unit        conservative: whole-unit/whole-view invalidation. A unit whose
              references *name* a target whose presence changed is fully
              re-resolved. This includes names that are unresolved today, so a
              newly appearing target is found without an old edge. Every answer
              of a view that contains an affected unit is recomputed.
  selective   re-resolves only the reference groups whose target presence
              changed, writes only postings whose value changed, and recomputes
              only answers whose recorded inputs changed. When only coverage
              changed, it re-checks the answer envelope.
  old-edges   a known-unsound CONTROL, not a candidate. It is selective, except
              that it finds dependents only by traversing existing resolved
              edges, so it cannot see a previously unresolved reference that now
              resolves. `check` requires the oracle comparison to catch it.
"""

import bisect
from collections import defaultdict
from dataclasses import dataclass

from .model import REFS, RESOLVER_DECL, digest, segment

POLICIES = ("clean", "unit", "selective", "old-edges")
CANDIDATES = ("unit", "selective")
LAYERS = ("facts", "bindings", "refs_to", "unresolved", "names", "views", "answers")
WORK = ("units_touched", "groups_resolved", "groups_reresolved", "occurrences_resolved",
        "postings_written",
        "views_recomputed", "answers_recomputed", "answers_rechecked", "reconciled")
ALL = None   # partial re-resolution marker: every keyed group of the unit


@dataclass(frozen=True)
class Query:
    qid: str
    view: str
    kind: str      # decl (crate, dkey) | prefix (p,) | refs-unit (D,) | refs-decl (D, dkey)
    args: tuple


def work():
    return dict.fromkeys(WORK, 0)


def resolve(group, by_self, resolver):
    target, head, rest = group
    if head is None:
        return ("external", rest)
    d = by_self.get(head)
    if d is None:
        return ("unresolved", head)
    if resolver == RESOLVER_DECL:
        dk = d.url_index.get(rest.split("#", 1)[0])
        if dk is not None:
            return ("bound", d.key, "decl:" + dk)
    return ("bound", d.key, "url:" + rest)


def contributions(u, bindings):
    refs = defaultdict(list)
    unres = set()
    for target, _, _ in u.groups:
        b = bindings[target]
        if b[0] == "bound":
            count, coords = u.refs[target]
            refs[b[1]].append((b[2], count, coords))
        elif b[0] == "unresolved":
            unres.add(b[1])
    return {D: tuple(sorted(v)) for D, v in refs.items()}, frozenset(unres)


class Derived:
    def __init__(self):
        self.revision = 0
        self.caps = {}
        self.units = {}       # served key -> Unit
        self.members = {}     # served key -> (facts digest, facets)
        self.bindings = {}
        self.contrib = {}     # source -> {D: entries}
        self.unres_of = {}    # source -> frozenset of unresolved self keys
        self.refs_to = {}
        self.unresolved = {}
        self.names = {}
        self.name_keys = []   # sorted segments, for prefix scans
        self.wanted = {}      # dependency inventory: named self key -> {sources} (CHANGE-1)
        self.requested = {}   # view -> requested keys
        self.view_of = defaultdict(set)   # key -> views requesting it
        self.views = {}
        self.view_sets = {}
        self.answers = {}

    # ------------------------------------------------------------ units, names
    def add_unit(self, u, facets, w):
        self.units[u.key] = u
        self.members[u.key] = (u.facts_digest, frozenset(facets))
        for ek in u.exports:
            seg = segment(ek)
            s = self.names.get(seg)
            if s is None:
                s = self.names[seg] = set()
                bisect.insort(self.name_keys, seg)
            s.add((u.key, ek))
            w["postings_written"] += 1

    def remove_unit(self, k, w, refs_delta):
        u = self.units.pop(k)
        del self.members[k]
        for ek in u.exports:
            seg = segment(ek)
            s = self.names[seg]
            s.discard((k, ek))
            w["postings_written"] += 1
            if not s:
                del self.names[seg]
                del self.name_keys[bisect.bisect_left(self.name_keys, seg)]
        self.drop_bindings(k, w, refs_delta)

    # ---------------------------------------------------------------- bindings
    def set_bindings(self, u, new, w, refs_delta, rewrite_all):
        k = u.key
        first = k not in self.bindings
        old_c = self.contrib.get(k, {})
        old_u = self.unres_of.get(k, frozenset())
        new_c, new_u = contributions(u, new)
        for D in old_c.keys() | new_c.keys():
            o, n = old_c.get(D), new_c.get(D)
            if o == n:
                if rewrite_all:
                    w["postings_written"] += 1
                continue
            refs_delta[D].add(k)
            w["postings_written"] += 1
            if n is None:
                m = self.refs_to[D]
                del m[k]
                if not m:
                    del self.refs_to[D]
            else:
                self.refs_to.setdefault(D, {})[k] = n
        for T in old_u - new_u:
            s = self.unresolved[T]
            s.discard(k)
            if not s:
                del self.unresolved[T]
            w["postings_written"] += 1
        for T in new_u - old_u:
            self.unresolved.setdefault(T, set()).add(k)
            w["postings_written"] += 1
        if rewrite_all:
            w["postings_written"] += len(old_u & new_u)
        self.bindings[k] = new
        self.contrib[k] = new_c
        self.unres_of[k] = new_u
        if first:
            for T in u.wanted:
                self.wanted.setdefault(T, set()).add(k)

    def drop_bindings(self, k, w, refs_delta):
        if k not in self.bindings:
            return
        for D in self.contrib.pop(k):
            m = self.refs_to[D]
            del m[k]
            if not m:
                del self.refs_to[D]
            refs_delta[D].add(k)
            w["postings_written"] += 1
        for T in self.unres_of.pop(k):
            s = self.unresolved[T]
            s.discard(k)
            if not s:
                del self.unresolved[T]
            w["postings_written"] += 1
        del self.bindings[k]

    def unwant(self, u):
        for T in u.wanted:
            s = self.wanted.get(T)
            if s is not None:
                s.discard(u.key)
                if not s:
                    del self.wanted[T]

    # -------------------------------------------------------------------- views
    def set_requested(self, views):
        for v in set(self.requested) | set(views):
            old, new = self.requested.get(v), views.get(v)
            if old == new:
                continue
            for k in old or ():
                self.view_of[k].discard(v)
            for k in new or ():
                self.view_of[k].add(v)
            if new is None:
                del self.requested[v]
            else:
                self.requested[v] = new

    def view_record(self, v):
        req = self.requested[v]
        sel = tuple(k for k in req if k in self.units)
        missing = tuple(k for k in req if k not in self.units)
        no_refs = tuple(k for k in sel if REFS not in self.members[k][1])
        return (sel, missing, no_refs, self.caps["references"], self.caps["resolver"])

    def view_identity(self, v):
        return digest([v, self.views[v]])

    # ------------------------------------------------------------------ answers
    def envelope(self, q, rec):
        sel, missing, no_refs, refs_recipe, resolver = rec
        reasons = []
        if missing:
            reasons.append(f"missing-units:{len(missing)}")
        if q.kind in ("refs-unit", "refs-decl"):
            if refs_recipe is None:
                reasons.append("references-capability-absent")
            elif no_refs:
                reasons.append(f"references-not-produced:{len(no_refs)}")
            if q.args[0] not in self.units:
                reasons.append("target-not-served")
            if q.kind == "refs-decl" and resolver != RESOLVER_DECL:
                reasons.append("unsupported:" + resolver)
        return (not reasons, tuple(reasons))

    def result(self, q, rec):
        sel = rec[0]
        if q.kind == "decl":
            crate, dk = q.args
            return tuple(sorted((k, self.units[k].decls[dk][0]) for k in sel
                                if self.units[k].crate == crate and dk in self.units[k].decls))
        selset = self.view_sets[q.view]
        if q.kind == "prefix":
            p = q.args[0]
            out = []
            i = bisect.bisect_left(self.name_keys, p)
            while i < len(self.name_keys) and self.name_keys[i].startswith(p):
                out.extend(x for x in self.names[self.name_keys[i]] if x[0] in selset)
                i += 1
            return tuple(sorted(out))
        D = q.args[0]
        m = self.refs_to.get(D, {})
        if q.kind == "refs-unit":
            return tuple(sorted((k,) + e for k, es in m.items() if k in selset for e in es))
        if rec[4] != RESOLVER_DECL:
            return ()
        sub = "decl:" + q.args[1]
        return tuple(sorted((k,) + e for k, es in m.items() if k in selset for e in es if e[0] == sub))

    def answer(self, q):
        rec = self.views[q.view]
        return (self.result(q, rec),) + self.envelope(q, rec)

    def layers(self):
        return {"facts": self.members, "bindings": self.bindings, "refs_to": self.refs_to,
                "unresolved": self.unresolved, "names": self.names, "views": self.views,
                "answers": self.answers}


class StaleCursor(Exception):
    """A page was requested under a view state that no longer holds (SEARCH-27)."""


def page(d, q, cursor, size):
    """One page of an answer. A cursor binds the view identity it was issued under."""
    ident = d.view_identity(q.view)
    if cursor is not None and cursor[0] != ident:
        raise StaleCursor(q.qid)
    start = 0 if cursor is None else cursor[1]
    result, complete, reasons = d.answers[q.qid]
    rows = result[start:start + size]
    nxt = (ident, start + size) if start + size < len(result) else None
    return rows, complete, reasons, nxt


def has_refs(inv, k):
    return inv.caps["references"] is not None and REFS in inv.facets[k]


def full_bindings(u, by_self, resolver, w):
    w["groups_resolved"] += len(u.groups)
    w["occurrences_resolved"] += u.occurrences
    return {g[0]: resolve(g, by_self, resolver) for g in u.groups}


def build_clean(inv, queries):
    """The reference: every layer from the authoritative inventory alone (CHANGE-8)."""
    d = Derived()
    w = work()
    served = inv.served()
    by_self = inv.by_self(served)
    d.caps = dict(inv.caps)
    refs_delta = defaultdict(set)
    for k in sorted(served):
        d.add_unit(served[k], inv.facets[k], w)
    for k in sorted(served):
        if has_refs(inv, k):
            d.set_bindings(served[k], full_bindings(served[k], by_self, inv.caps["resolver"], w),
                           w, refs_delta, rewrite_all=True)
    w["units_touched"] = len(served)
    d.set_requested(inv.views)
    for v in inv.views:
        d.views[v] = d.view_record(v)
        d.view_sets[v] = frozenset(d.views[v][0])
        w["views_recomputed"] += 1
    for q in queries:
        if q.view in d.views:
            d.answers[q.qid] = d.answer(q)
            w["answers_recomputed"] += 1
    d.revision = inv.revision
    return d, w


class Strategy:
    def __init__(self, policy, queries):
        if policy not in POLICIES:
            raise ValueError(policy)
        self.policy = policy
        self.queries = list(queries)
        self.by_view = defaultdict(list)
        self.by_target = defaultdict(list)
        for q in self.queries:
            self.by_view[q.view].append(q)
            if q.kind.startswith("refs"):
                self.by_target[q.args[0]].append(q)
        self.d = Derived()

    def reset(self, inv):
        self.d, w = build_clean(inv, self.queries)
        return w

    def apply(self, inv, delta):
        if delta.status != "applied":
            return work()
        if self.policy == "clean":
            return self.reset(inv)
        if self.d.revision != delta.predecessor:
            # CHANGE-3: a missing predecessor is detected and reconciled from
            # the authoritative inventory, never patched over.
            w = self.reset(inv)
            w["reconciled"] = 1
            return w
        return self._incremental(inv, delta)

    def _incremental(self, inv, delta):
        d, policy, w = self.d, self.policy, work()
        served = inv.served()
        by_self = inv.by_self(served)
        resolver = inv.caps["resolver"]
        refs_delta = defaultdict(set)

        old_edge_sources = {}
        if policy == "old-edges":
            for k in delta.left:
                old_edge_sources[delta.left[k].self_key] = set(d.refs_to.get(k, {})) - {k}

        for k in delta.left:
            u = d.units[k]
            d.remove_unit(k, w, refs_delta)
            d.unwant(u)
        for k, u in delta.entered.items():
            d.add_unit(u, inv.facets[k], w)
        for k in delta.facet_added:
            d.members[k] = (d.units[k].facts_digest, inv.facets[k])
        d.caps = dict(inv.caps)

        full = {k for k in set(delta.entered) | delta.facet_added if has_refs(inv, k)}
        partial = {}

        def mark(k, head):
            if k in full:
                return
            if policy == "unit":
                full.add(k)
            elif head is ALL:
                partial[k] = ALL
            elif partial.get(k, set()) is not ALL:
                partial.setdefault(k, set()).add(head)

        if delta.resolver_changed:
            for k in list(d.bindings):
                mark(k, ALL)
        if policy == "old-edges":
            for T, sources in old_edge_sources.items():
                for k in sources:
                    if k in d.bindings:
                        mark(k, T)
        else:
            for T in delta.presence:
                for k in d.wanted.get(T, ()):
                    mark(k, T)

        for k in sorted(full):
            u = d.units[k]
            d.set_bindings(u, full_bindings(u, by_self, resolver, w), w, refs_delta,
                           rewrite_all=(policy == "unit"))
        for k in sorted(partial):
            u, heads = d.units[k], partial[k]
            new = dict(d.bindings[k])
            for g in u.groups:
                if g[1] is not None and (heads is ALL or g[1] in heads):
                    new[g[0]] = resolve(g, by_self, resolver)
                    w["groups_resolved"] += 1
                    w["groups_reresolved"] += 1
                    w["occurrences_resolved"] += u.refs[g[0]][0]
            d.set_bindings(u, new, w, refs_delta, rewrite_all=False)

        changed_units = set(delta.entered) | set(delta.left) | delta.facet_added
        rebound = full | set(partial)
        w["units_touched"] = len(changed_units | rebound)

        # ---- views
        old_requested = dict(d.requested)
        d.set_requested(inv.views)
        affected = set(delta.views_changed)
        for k in changed_units:
            affected |= d.view_of.get(k, set())
        if delta.resolver_changed or delta.refs_cap_changed:
            affected = set(inv.views) | set(delta.views_changed)
        old_recs = {}
        for v in affected:
            old_recs[v] = d.views.get(v)
            if v in inv.views:
                d.views[v] = d.view_record(v)
                d.view_sets[v] = frozenset(d.views[v][0])
                w["views_recomputed"] += 1
            else:
                d.views.pop(v, None)
                d.view_sets.pop(v, None)

        # ---- answers
        def unit_of(k):
            return d.units.get(k) or delta.left.get(k)

        if policy == "unit":
            hit_views = set(affected)
            for k in rebound | changed_units:
                hit_views |= d.view_of.get(k, set())
            for v in hit_views:
                for q in self.by_view.get(v, ()):
                    if v in d.views:
                        d.answers[q.qid] = d.answer(q)
                        w["answers_recomputed"] += 1
                    else:
                        d.answers.pop(q.qid, None)
            # A query can name a subject outside its view's requested units; its
            # answer still depends on that subject being served. View membership
            # alone does not find it (found by the random fixture sequences).
            for D in changed_units:
                for q in self.by_target.get(D, ()):
                    if q.view not in hit_views and q.view in d.views:
                        d.answers[q.qid] = d.answer(q)
                        w["answers_recomputed"] += 1
            d.revision = delta.revision
            return w

        done = set()
        for v in affected:
            old, new = old_recs[v], d.views.get(v)
            if new is None:
                for q in self.by_view.get(v, ()):
                    d.answers.pop(q.qid, None)
                continue
            if old is None:
                for q in self.by_view.get(v, ()):
                    d.answers[q.qid] = d.answer(q)
                    w["answers_recomputed"] += 1
                    done.add(q.qid)
                continue
            if old == new:
                continue
            old_sel, new_sel = set(old[0]), set(new[0])
            sel_delta = old_sel ^ new_sel
            # Bounded dependency analysis: when most of the view changed, testing
            # each answer's inputs costs more than recomputing it (first run).
            bulk = len(sel_delta) * 2 >= max(len(new_sel), 1)
            for q in self.by_view.get(v, ()):
                hit = bulk
                if hit:
                    pass
                elif q.kind == "decl":
                    hit = any(unit_of(k) is not None and unit_of(k).crate == q.args[0] for k in sel_delta)
                elif q.kind == "prefix":
                    p = q.args[0]
                    hit = any(s.startswith(p) for k in sel_delta if unit_of(k) is not None
                              for s in unit_of(k).segments)
                else:
                    D = q.args[0]
                    rd = refs_delta.get(D, set())
                    hit = (D in changed_units or bool(rd & (old_sel | new_sel))
                           or bool(sel_delta & set(d.refs_to.get(D, {})))
                           or (q.kind == "refs-decl" and old[4] != new[4]))
                if hit:
                    d.answers[q.qid] = d.answer(q)
                    w["answers_recomputed"] += 1
                else:
                    d.answers[q.qid] = (d.answers[q.qid][0],) + d.envelope(q, new)
                    w["answers_rechecked"] += 1
                done.add(q.qid)
        for D in changed_units:     # subject outside the view (see the unit policy)
            for q in self.by_target.get(D, ()):
                if q.qid not in done and q.view in d.views:
                    d.answers[q.qid] = d.answer(q)
                    w["answers_recomputed"] += 1
                    done.add(q.qid)
        for D, sources in refs_delta.items():
            for q in self.by_target.get(D, ()):
                if q.qid in done or q.view not in d.views:
                    continue
                if sources & d.view_sets[q.view]:
                    d.answers[q.qid] = d.answer(q)
                    w["answers_recomputed"] += 1
                    done.add(q.qid)
        d.revision = delta.revision
        return w


def compare(a, b):
    """Per-layer count of differing entries between two Derived states."""
    out = {}
    la, lb = a.layers(), b.layers()
    for name in LAYERS:
        x, y = la[name], lb[name]
        if x == y:
            out[name] = 0
            continue
        out[name] = len(x.keys() ^ y.keys()) + sum(1 for k in x.keys() & y.keys() if x[k] != y[k])
    return out


def audit(d, inv, queries):
    """Oracle-independent invariants: no stale content, no false completeness."""
    served = inv.served()
    stale = sum(1 for k in d.members if k not in served)
    for D, m in d.refs_to.items():
        stale += (D not in served) + sum(1 for k in m if k not in served)
    for s in d.names.values():
        stale += sum(1 for k, _ in s if k not in served)
    false_complete = 0
    for q in queries:
        ans = d.answers.get(q.qid)
        if ans is None:
            continue
        stale += sum(1 for row in ans[0] if row[0] not in served)
        if not ans[1]:
            continue
        req = inv.views[q.view]
        ok = all(k in served for k in req)
        if q.kind.startswith("refs"):
            ok = ok and inv.caps["references"] is not None and q.args[0] in served \
                and all(REFS in inv.facets[k] for k in req)
            if q.kind == "refs-decl":
                ok = ok and inv.caps["resolver"] == RESOLVER_DECL
        false_complete += not ok
    return {"stale": stale, "false_complete": false_complete}
