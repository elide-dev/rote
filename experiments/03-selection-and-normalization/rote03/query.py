"""Query execution on a lazy selected view and on a normalized index.

Operations (projection `closure-v1`; scope = the selection's closure):
  decl(instance, key)  the declaration of one dependency instance (hover).
  prefix(p)            every exported (instance, path|kind) in the closure whose
                       final path segment starts with p (completion).
  refs(target)         every occurrence (instance, file, line, col, len) in the
                       closure whose resolved target is `target`.

Every answer reports SEL-11's dimensions separately: presence, completeness,
proven emptiness (empty *and* complete), interpretability and authorization.
A lazy answer is bound to the SelectionRoot and makes no normalized-root claim
(SEL-8, MERKLE-12); a normalized answer names its NormalizedIndexRoot.
"""

from .ext import canonical_json
from .model import (COMPLETE, CONFLICT, FACETS, MISSING, SEP, merge_cov, merge_singleton,
                    resolve_locals)
from .normalize import facet_cov
from .select import instance_inputs
from .tree import succ

OPS = ("decl", "prefix", "refs")
FACET_OF = {"decl": "decl", "prefix": "name", "refs": "ref"}


def answer(op, args, rows, cov, conflict=False):
    complete = cov == COMPLETE
    return {"op": op, "args": list(args), "rows": rows, "conflict": conflict,
            "presence": "present" if rows else "absent", "complete": complete,
            "proven_empty": complete and not rows,
            "interpretable": cov != MISSING, "coverage": cov, "authorized": True}


def comparable(a):
    """The parts of an answer every engine and the oracle must agree on."""
    return canonical_json({k: v for k, v in a.items() if k != "view"})


def split_pos(p):
    line, col, length = p.split(":")
    return int(line), int(col), int(length)


class LazyView:
    """Queries run against the selected source layers; nothing is merged ahead of time."""

    kind = "lazy"

    def __init__(self, selection):
        self.selection = selection
        self.inputs = instance_inputs(selection)
        self.closure = selection.closure

    def _layers(self, reader, inst):
        return [reader.body(r) for r in self.inputs.get(inst, ())]

    def _cov(self, reader, inst, facet):
        layers = self._layers(reader, inst)
        return merge_cov(lr["facets"][facet]["cov"] for lr in layers) if layers else MISSING

    def _scope_cov(self, reader, facet):
        cov = {i: {facet: self._cov(reader, i, facet)} for i in self.closure}
        return facet_cov({i: c for i, c in cov.items() if c[facet] != MISSING}, self.closure,
                         facet)

    def decl(self, reader, inst, key):
        values = []
        for lr in self._layers(reader, inst):
            table = lr.get("locals") or []
            for k, v in reader.range(lr["facets"]["decl"]["id"], key, key + "\0"):
                if k == key:
                    values.append(resolve_locals(v, table) if table else v)
        if not values:
            rows, conflict = [], False
        else:
            v, conflict = merge_singleton(values)
            rows = v[CONFLICT] if conflict else [v]
        a = answer("decl", (inst, key), rows, self._cov(reader, inst, "decl"), conflict)
        a["view"] = self.selection.root
        return a

    def prefix(self, reader, p):
        out = set()
        for inst in self.closure:
            for lr in self._layers(reader, inst):
                for k, _ in reader.range(lr["facets"]["name"]["id"], p, succ(p)):
                    out.add((inst, k.split(SEP, 1)[1]))
        a = answer("prefix", (p,), [list(r) for r in sorted(out)], self._scope_cov(reader, "name"))
        a["view"] = self.selection.root
        return a

    def refs(self, reader, target):
        out = set()
        lo = target + SEP
        for inst in self.closure:
            for lr in self._layers(reader, inst):
                for k, _ in reader.range(lr["facets"]["ref"]["id"], lo, succ(lo)):
                    _, file, p = k.split(SEP)
                    out.add((inst, file) + split_pos(p))
        a = answer("refs", (target,), [list(r) for r in sorted(out)],
                   self._scope_cov(reader, "ref"))
        a["view"] = self.selection.root
        return a


class NormalizedView:
    kind = "normalized"

    def __init__(self, normalized):
        self.n = normalized

    def _root(self, reader):
        return reader.body(self.n.root)

    def _coverage(self, reader):
        root = self._root(reader)
        return dict((i, c) for i, c in reader.body(root["coverage"]["id"])["coverage"])

    def decl(self, reader, inst, key):
        root = self._root(reader)
        cov = self._coverage(reader).get(inst, {f: MISSING for f in FACETS})["decl"]
        region = reader.region(root["facets"]["decl"]["id"], inst)
        rows, conflict = [], False
        if region is not None:
            for k, v in reader.range(region["id"], key, key + "\0"):
                if k == key:
                    conflict = isinstance(v, dict) and set(v) == {CONFLICT}
                    rows = v[CONFLICT] if conflict else [v]
        a = answer("decl", (inst, key), rows, cov, conflict)
        a["view"] = self.n.root
        return a

    def prefix(self, reader, p):
        root = self._root(reader)
        out = []
        for k, _ in reader.range(root["facets"]["name"]["id"], p, succ(p)):
            _, inst, path = k.split(SEP, 2)
            out.append([inst, path])
        out.sort()
        a = answer("prefix", (p,), out, root["facets"]["name"]["cov"])
        a["view"] = self.n.root
        return a

    def refs(self, reader, target):
        root = self._root(reader)
        lo = target + SEP
        out = []
        for k, _ in reader.range(root["facets"]["ref"]["id"], lo, succ(lo)):
            _, inst, file, p = k.split(SEP)
            out.append([inst, file, *split_pos(p)])
        out.sort()
        a = answer("refs", (target,), out, root["facets"]["ref"]["cov"])
        a["view"] = self.n.root
        return a


def run(view, reader, op, args):
    return getattr(view, op)(reader, *args)
