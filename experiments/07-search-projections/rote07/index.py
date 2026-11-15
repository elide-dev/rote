"""The `lex-v1` search index over projections, maintained incrementally.

State (all derived from the admitted projections alone, SEARCH-18):

  units     key -> rustc key, package, entry ids, reference targets. This is
            the reverse derivation map from a contributing unit to everything
            derived from it (SEARCH-12).
  entries   entry id (`<unit key>|<path>|<kind>`) -> exact binding.
  members   payload digest -> live entry ids. A payload is indexed while at
            least one admitted entry names it; equal content never merges
            entries (SEARCH-4).
  postings  field -> term -> {payload: term frequency}; field length sums.
  ident     original (case-preserved) name -> payloads, for exact access.
  refs      canonical target -> {referencing unit: occurrences}. Bindings to
            declarations are made at query time from the live entries, so a
            target admitted after its referrers binds without re-indexing them
            (late targets), and a withdrawn target stops binding at once.

Ranking is per-field BM25 over payloads (weights, k1, b from the evaluation
config), plus a constant boost for an exact case-sensitive name match. Hits are
collapsed for display to groups (package@version, path, kind); each hit
carries the exact entries behind it. Ties break by group key.
"""

import math

from . import textnorm
from .corpus import canonical

FIELDS = ("name", "path", "docs", "sig")


class RestartRequired(Exception):
    """A cursor's revision is no longer current (SEARCH-14)."""


class Refused(Exception):
    pass


def group_key(package, path, kind):
    return f"{package['name']}@{package['version']}|{path}|{kind}"


class Index:
    def __init__(self):
        self.revision = 0
        self.units = {}
        self.entries = {}
        self.members = {}
        self.payloads = {}
        self.postings = {f: {} for f in FIELDS}
        self.ident = {}
        self.len_sum = dict.fromkeys(FIELDS, 0)
        self.refs = {}

    # ------------------------------------------------------------ maintenance

    def apply(self, admit=(), withdraw=()):
        """One change set: withdrawals then admissions, one new revision."""
        work = {"entries_added": 0, "entries_removed": 0, "payloads_added": 0,
                "payloads_removed": 0, "postings_written": 0, "postings_removed": 0,
                "occurrences_added": 0, "occurrences_removed": 0}
        for key in withdraw:
            self._withdraw(key, work)
        for proj in admit:
            self._admit(proj, work)
        self.revision += 1
        return work

    def _admit(self, proj, work):
        key = proj["key"]
        if key in self.units:
            raise Refused(f"unit {key} is already admitted")
        eids = []
        for e in proj["entries"]:
            eid = f"{key}|{e['subject']}"
            pid = e["payload"]
            if pid not in self.payloads:
                p = proj["payloads"][pid]
                self.payloads[pid] = p
                self.members[pid] = set()
                for f in FIELDS:
                    plist = self.postings[f]
                    for t, tf in p["fields"][f].items():
                        d = plist.get(t)
                        if d is None:
                            plist[t] = d = {}
                        d[pid] = tf
                    work["postings_written"] += len(p["fields"][f])
                    self.len_sum[f] += p["len"][f]
                self.ident.setdefault(p["name"], set()).add(pid)
                work["payloads_added"] += 1
            self.members[pid].add(eid)
            self.entries[eid] = (key, e["path"], e["kind"], e["span"], e["decl_digest"], pid)
            eids.append(eid)
            work["entries_added"] += 1
        targets = []
        for t, occ in (proj["refs"] or {}).items():
            self.refs.setdefault(t, {})[key] = tuple(tuple(o) for o in occ)
            targets.append(t)
            work["occurrences_added"] += len(occ)
        self.units[key] = {"self_key": proj["self_key"], "package": proj["package"],
                           "entries": eids, "targets": targets,
                           "refs_produced": proj["refs"] is not None}

    def _withdraw(self, key, work):
        u = self.units.pop(key, None)
        if u is None:
            raise Refused(f"unit {key} is not admitted")
        for eid in u["entries"]:
            pid = self.entries.pop(eid)[5]
            m = self.members[pid]
            m.discard(eid)
            work["entries_removed"] += 1
            if m:
                continue
            del self.members[pid]
            p = self.payloads.pop(pid)
            for f in FIELDS:
                plist = self.postings[f]
                for t in p["fields"][f]:
                    d = plist[t]
                    del d[pid]
                    if not d:
                        del plist[t]
                work["postings_removed"] += len(p["fields"][f])
                self.len_sum[f] -= p["len"][f]
            s = self.ident[p["name"]]
            s.discard(pid)
            if not s:
                del self.ident[p["name"]]
            work["payloads_removed"] += 1
        for t in u["targets"]:
            d = self.refs[t]
            work["occurrences_removed"] += len(d.pop(key))
            if not d:
                del self.refs[t]

    # ------------------------------------------------------------ queries

    def group_of(self, eid):
        unit, path, kind = self.entries[eid][:3]
        return group_key(self.units[unit]["package"], path, kind)

    def binding(self, eid):
        """The exact binding a hit reports for one entry (SEARCH-2, SEARCH-15)."""
        unit, path, kind, span, decl_digest, pid = self.entries[eid]
        u = self.units[unit]
        return {"unit": unit, "rustc_key": u["self_key"], "package": u["package"],
                "path": path, "kind": kind, "span": span, "decl_digest": decl_digest,
                "payload": pid}

    def search(self, query, conf, top_k):
        """Ranked groups for a lexical query under one weighting configuration."""
        weights, k1, b = conf["weights"], conf["k1"], conf["b"]
        terms = list(dict.fromkeys(textnorm.query_terms(query)))
        n = len(self.payloads)
        scores = {}
        lists = postings_read = 0
        if n:
            for f in FIELDS:
                w = weights.get(f, 0.0)
                if not w or not self.len_sum[f]:
                    continue
                avg = self.len_sum[f] / n
                plist = self.postings[f]
                for t in terms:
                    d = plist.get(t)
                    if not d:
                        continue
                    lists += 1
                    postings_read += len(d)
                    idf = math.log(1.0 + (n - len(d) + 0.5) / (len(d) + 0.5))
                    for pid, tf in d.items():
                        dl = self.payloads[pid]["len"][f]
                        s = w * idf * tf * (k1 + 1.0) / (tf + k1 * (1.0 - b + b * dl / avg))
                        scores[pid] = scores.get(pid, 0.0) + s
        boost = weights.get("ident", 0.0)
        last = query.strip().split("::")[-1].strip()
        if boost and last and not any(c.isspace() for c in last):
            pids = self.ident.get(last, ())
            if pids:
                lists += 1
                postings_read += len(pids)
            for pid in pids:
                scores[pid] = scores.get(pid, 0.0) + boost
        candidates = len(scores)
        groups = {}
        kth = None
        for pid, s in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0])):
            if kth is not None and s < kth:
                break
            for eid in sorted(self.members[pid]):
                g = self.group_of(eid)
                cur = groups.get(g)
                if cur is None:
                    groups[g] = [s, [eid]]
                elif cur[0] == s:
                    cur[1].append(eid)
            if kth is None and len(groups) >= top_k:
                kth = s
        ranked = sorted(groups.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top_k]
        return {"hits": [(g, s, sorted(eids)) for g, (s, eids) in ranked],
                "terms": len(terms), "lists": lists, "postings_read": postings_read,
                "candidates": candidates,
                "truncated": candidates > conf.get("max_candidates", float("inf"))}

    def exact_name(self, name):
        """Every live entry whose declared name is exactly `name` (case-sensitive)."""
        return sorted(e for pid in self.ident.get(name, ()) for e in self.members[pid])

    def decl_target(self, eid):
        unit, path, kind = self.entries[eid][:3]
        return f"{self.units[unit]['self_key']}|{path}|{kind}"

    def refs_to(self, eid):
        """Every indexed occurrence whose resolved target is this declaration."""
        d = self.refs.get(self.decl_target(eid), {})
        return sorted((u,) + occ for u, occs in d.items() for occ in occs)

    def open_cursor(self, query, conf_id, size):
        return {"revision": self.revision, "query": query, "conf": conf_id, "offset": 0,
                "size": size}

    def page(self, cursor, conf):
        """One page of a ranked query, bound to the cursor's revision."""
        if cursor["revision"] != self.revision:
            raise RestartRequired(f"cursor revision {cursor['revision']} != {self.revision}")
        end = cursor["offset"] + cursor["size"]
        hits = self.search(cursor["query"], conf, end)["hits"][cursor["offset"]:end]
        return hits, dict(cursor, offset=end)

    # ------------------------------------------------------------ comparison

    def components(self):
        """Logical state, order-independent, for convergence with a clean rebuild."""
        return {
            "units": {k: (u["self_key"], tuple(sorted(u["entries"])), tuple(sorted(u["targets"])))
                      for k, u in self.units.items()},
            "entries": self.entries,
            "members": {p: frozenset(m) for p, m in self.members.items()},
            "payloads": frozenset(self.payloads),
            "postings": self.postings,
            "ident": {n: frozenset(s) for n, s in self.ident.items()},
            "len_sum": self.len_sum,
            "refs": self.refs,
        }

    def serialize(self):
        """Canonical bytes per component. Payloads are numbered in digest order,
        as a packed index would; the digest-to-ordinal table is its own component."""
        order = {p: i for i, p in enumerate(sorted(self.payloads))}
        unit_ord = {k: i for i, k in enumerate(sorted(self.units))}
        out = {
            "units": canonical({k: [u["self_key"], u["package"], u["refs_produced"]]
                                for k, u in self.units.items()}),
            "entries": canonical(sorted([unit_ord[v[0]], v[1], v[2], v[3], v[4], order[v[5]]]
                                        for v in self.entries.values())),
            "payload_table": canonical(sorted(self.payloads)),
            "payload_meta": canonical([[p["kind"], p["path"], p["len"]]
                                       for _, p in sorted(self.payloads.items())]),
            "ident": canonical({n: sorted(order[p] for p in s) for n, s in self.ident.items()}),
        }
        for f in FIELDS:
            out[f"postings.{f}"] = canonical(
                {t: sorted([order[p], tf] for p, tf in d.items()) for t, d in self.postings[f].items()})
        out["refs"] = canonical({t: sorted([unit_ord[u], list(map(list, occ))] for u, occ in d.items())
                                 for t, d in self.refs.items()})
        return out


def diff_count(a, b):
    """Number of keys whose values differ between two component dicts."""
    if isinstance(a, dict) and isinstance(b, dict):
        return sum(1 for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    return 0 if a == b else 1


def compare(incremental, clean):
    a, b = incremental.components(), clean.components()
    out = {}
    for name in a:
        if name == "postings":
            out[name] = sum(diff_count(a[name][f], b[name][f]) for f in FIELDS)
        else:
            out[name] = 0 if a[name] == b[name] else diff_count(a[name], b[name])
    return out


def build(projections, order=None):
    idx = Index()
    keys = order if order is not None else sorted(projections)
    idx.apply(admit=[projections[k] for k in keys])
    return idx
