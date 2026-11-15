"""Independent reference answers, computed by brute force from raw unit facts.

Shares no code with the trees, the selection, the normalizer or the views: it
reads 00-shaped fact dictionaries for the *admitted* layers of each instance
and scans them. Its coverage and conflict rules are restated here from the
written rules (union-max-v0, explicit-v0, resolve-v0), not imported.
"""

import json


def _cj(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _resolve(value, table):
    if isinstance(value, dict):
        if list(value) == ["$local"]:
            return {"$ref": table[value["$local"]]}
        return {k: _resolve(v, table) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, table) for v in value]
    return value


def _facet_cov(facts, facet):
    if facet in ("decl",):
        return "complete"
    if facet in ("export", "name"):
        return "partial" if facts.get("unresolved_exports") else "complete"
    if facts.get("references") is None:
        return "not-analyzed"
    return "partial" if facts.get("references_partial") else "complete"


class Oracle:
    """`admitted`: instance -> list of fact dicts (one per admitted layer)."""

    def __init__(self, closure, admitted):
        self.closure = sorted(set(closure))
        self.admitted = {i: list(fs) for i, fs in admitted.items() if fs}

    def cov(self, inst, facet):
        facts = self.admitted.get(inst)
        if not facts:
            return "missing"
        cs = {_facet_cov(f, facet) for f in facts}
        return "complete" if "complete" in cs else "partial" if "partial" in cs else "not-analyzed"

    def scope_cov(self, facet):
        cs = [self.cov(i, facet) for i in self.closure]
        if cs and all(c == "complete" for c in cs):
            return "complete"
        if not cs or all(c == "missing" for c in cs):
            return "missing"
        if all(c in ("not-analyzed", "missing") for c in cs):
            return "not-analyzed"
        return "partial"

    @staticmethod
    def _answer(op, args, rows, cov, conflict=False):
        return {"op": op, "args": list(args), "rows": rows, "conflict": conflict,
                "presence": "present" if rows else "absent",
                "complete": cov == "complete",
                "proven_empty": cov == "complete" and not rows,
                "interpretable": cov != "missing", "coverage": cov, "authorized": True}

    def decl(self, inst, key):
        values = {}
        for facts in self.admitted.get(inst, ()):
            if key in facts["declarations"]:
                v = _resolve(facts["declarations"][key], facts.get("locals") or [])
                values[_cj(v)] = v
        rows = [values[k] for k in sorted(values)]
        return self._answer("decl", (inst, key), rows, self.cov(inst, "decl"), len(rows) > 1)

    def prefix(self, p):
        out = set()
        for inst in self.closure:
            for facts in self.admitted.get(inst, ()):
                for e in facts["exports"]:
                    if e.split("|", 1)[0].rsplit("::", 1)[-1].startswith(p):
                        out.add((inst, e))
        return self._answer("prefix", (p,), [list(r) for r in sorted(out)],
                            self.scope_cov("name"))

    def refs(self, target):
        out = set()
        for inst in self.closure:
            for facts in self.admitted.get(inst, ()):
                for r in facts.get("references") or ():
                    if r["target"] == target:
                        out.add((inst, r["file"], r["line"], r["col"], r["len"]))
        return self._answer("refs", (target,), [list(r) for r in sorted(out)],
                            self.scope_cov("ref"))

    def run(self, op, args):
        return getattr(self, op)(*args)
