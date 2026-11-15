"""Reference answers and expected outcomes, independent of publication and clients.

*Values* come straight from the producer's source facts (experiment 00's
canonical v1 facts, or a fixture's), never from published objects, converters
or variant selection. *Outcomes* (answer, or refusal with a reason set) come
from the hand-written expectation table in config/matrix-v1.toml, keyed by
client, snapshot, unit category and operation. The table is the compatibility
matrix this experiment publishes; the code under test never reads it.

The reference resolver for `refs-to-decl` maps a reference's documentation URL
to a declaration of its target unit with experiment 04's URL spellings
(`rote04.model.decl_urls`, read-only), the declared `resolve-decl-v2` mapping.
"""

import sys
import tomllib

from . import paths
from .client import Answer, combine, segment

sys.path.insert(0, str(paths.EXP04))
from rote04.model import decl_urls  # noqa: E402  (read-only import of experiment 04)

MATRIX = paths.CONFIG / "matrix-v1.toml"
KEY_LEN = 64


def load_matrix(path=MATRIX):
    with open(path, "rb") as handle:
        return tomllib.load(handle)


def url_index(decls):
    """Documentation URL -> declaration key for one unit's declarations."""
    out = {}
    for dk in sorted(decls):
        rec = decls[dk]
        for url in decl_urls(rec["path"], rec["kind"]):
            out.setdefault(url, dk)
    return out


def resolve(target, units_by_self):
    """resolve-decl-v2 binding of one reference target string, or None."""
    head, _, url = target.partition("|")
    if len(head) != KEY_LEN or not url:
        return None
    unit = units_by_self.get(head)
    if unit is None:
        return None
    dk = unit.urls().get(url)
    return None if dk is None else f"{head}|{dk}"


class Oracle:
    """Per-unit reference values over source facts. `units` maps label -> SourceUnit."""

    def __init__(self, units, units_by_self):
        self.units = units
        self.by_self = units_by_self

    def unit(self, q, label):
        facts = self.units[label].facts()
        op, args = q.op, q.args
        if op == "declaration":
            rec = facts["declarations"].get(args[0])
            return (None if rec is None else dict(rec)), set()
        if op == "prefix":
            value = [(label, k) for k in facts["exports"] if segment(k).startswith(args[0])]
            return value, ({"unresolved-exports"} if facts["unresolved"] else set())
        if op == "references":
            want = args[0] + "|"
            return [(label, r["file"], r["line"], r["col"], r["len"])
                    for r in facts["references"] if r["target"].startswith(want)], set()
        want = f"{args[0]}|{args[1]}"
        return [(label, r["file"], r["line"], r["col"], r["len"])
                for r in facts["references"] if resolve(r["target"], self.by_self) == want], set()

    def full(self, q):
        """Reference answer over the whole scope, ignoring lifecycle and support."""
        return combine(q.op, [(label, "ok", *self.unit(q, label)) for label, _ in q.scope])


class Expectations:
    """Hand-written outcome table: expect[client][snapshot][category][op]."""

    def __init__(self, matrix):
        self.table = matrix["expect"]

    def outcome(self, client, snapshot, category, op):
        row = self.table[client][snapshot]
        cell = row.get(category, row.get("*"))
        if cell is None:
            raise KeyError(f"no expectation for {client}/{snapshot}/{category}")
        return cell.get(op, cell.get("*"))

    def cells(self):
        for client, snaps in self.table.items():
            for snap, cats in snaps.items():
                for cat, ops in cats.items():
                    yield client, snap, cat, ops


def expected(q, outcome_of, oracle, cache=None):
    """Expected Answer: refused units per the table, answered units from the oracle."""
    per_unit = [(label, outcome_of(label)) for label, _ in q.scope]
    if per_unit and all(o == ["operation"] for _, o in per_unit):
        return Answer("refused", None, {"*": ("operation",)})
    results = []
    for label, outcome in per_unit:
        if outcome == "answer":
            key = (q, label)
            if cache is not None and key in cache:
                value, notes = cache[key]
            else:
                value, notes = oracle.unit(q, label)
                if cache is not None:
                    cache[key] = (value, notes)
            results.append((label, "ok", value, notes))
        else:
            results.append((label, "refused", None, set(outcome)))
    return combine(q.op, results)


def _contained(value, full):
    """Every element of a partial scope answer appears in the full reference answer."""
    remaining = {}
    for x in full or ():
        remaining[x] = remaining.get(x, 0) + 1
    for x in value:
        if not remaining.get(x):
            return False
        remaining[x] -= 1
    return True


def verdict(actual, want, full):
    """Classify an actual answer against the expected one and the full reference.

    wrong-answer        content not in the reference, or a complete answer that differs
    false-complete      claims completeness where the expected answer is not complete
    unexpected-refusal  refuses a unit the support table says must be answered
    wrong-reason        refuses correctly but with another reason set
    """
    if actual.status == want.status and actual.value == want.value \
            and actual.reasons == want.reasons:
        return "correct" if want.status != "refused" else "clean-refusal"
    if actual.value is not None:
        if isinstance(actual.value, list):
            if not _contained(actual.value, full.value):
                return "wrong-answer"
        elif actual.value != full.value:
            return "wrong-answer"
    if actual.status == "complete":
        if actual.value is None and full.value is not None:
            return "wrong-answer"   # "not found" where the reference has a declaration
        if want.status == "complete":
            return "wrong-answer"
        return "false-complete"
    if set(actual.reasons) - set(want.reasons) or \
            (want.status != "refused" and actual.status == "refused"):
        return "unexpected-refusal"
    return "wrong-reason"


FAILURES = ("wrong-answer", "false-complete", "unexpected-refusal", "wrong-reason")
SILENT_WRONG = ("wrong-answer", "false-complete")
