"""The toolchain axis of the matrix on the real extracted subset.

The toolchain is part of the exact context (00's `invocation-closure-v1`), so a
client on another compiler computes other keys. Two deployments:
  PT1  the producer publishes only baseline-toolchain variants
  PT2  the producer publishes both toolchains' variants
A client on each toolchain asks its own queries (sampled from its own units);
answers are compared with that toolchain's own facts. The `nearby` control
substitutes the baseline variant of the same unit identity when its exact
context is missing; on PT1 it must be caught wherever compilers disagree.
"""

import time
from collections import Counter, defaultdict

from . import extract, queries
from .client import Evaluator, Decoder
from .deploy import Discovery, Inventory, Transition
from .matrix import clients_from, _brief
from .oracle import FAILURES, SILENT_WRONG, Expectations, Oracle, expected, verdict
from .producer import Producer
from .sources import SCHEME, load_facts_dir


def load(base, prev, configs):
    """Both toolchains' units, each listing its own and its paired context."""
    sides = {}
    for tc in (base, prev):
        units, views, inputs, _ = load_facts_dir(extract.tree(tc) / "facts", tc, configs)
        sides[tc] = (units, views, inputs)
    by_ident = defaultdict(dict)
    for tc, (units, _, _) in sides.items():
        for u in units.values():
            by_ident[u.ident].setdefault(tc, []).append(u)
    merged = {}
    for tc, (units, _, _) in sides.items():
        for lab, u in units.items():
            ctxs = [(SCHEME, tc, lab)]
            for other, us in by_ident[u.ident].items():
                if other != tc and len(us) == 1 and len(by_ident[u.ident][tc]) == 1:
                    ctxs.append((SCHEME, other, us[0].label))
            merged[lab] = u.with_contexts(ctxs)
    return merged, {tc: sides[tc][1] for tc in sides}, {tc: sides[tc][2] for tc in sides}


def run(matrix, policy, base, prev, configs, qcfg, seed):
    units, views, inputs = load(base, prev, configs)
    tm = matrix["toolchain"]
    expect = Expectations({"expect": tm["expect"]})
    clients, controls = clients_from({"clients": tm["clients"], "controls": tm["controls"]},
                                     SCHEME, base)
    by_tc = {tc: {lab: u for lab, u in units.items() if u.toolchain == tc} for tc in (base, prev)}
    qs = {}
    for tc in (base, prev):
        qs[tc], _ = queries.make(by_tc[tc], views[tc], qcfg, seed, {})
    oracle = Oracle(units, {})
    inv = Inventory(policy)
    disc = Discovery(inv)
    prod = Producer({})
    ev = Evaluator(Decoder(512))
    out = {"deployments": {}, "inputs": inputs, "units": {tc: len(by_tc[tc]) for tc in by_tc},
           "paired_units": sum(1 for u in by_tc[prev].values() if len(u.contexts) > 1)}
    steps = [("PT1", by_tc[base]), ("PT2", by_tc[prev])]
    for i, (name, publish) in enumerate(steps):
        t0 = time.process_time()
        # A variant is published under its own exact context only; the paired
        # context in a unit reference is what a client on the other toolchain computes.
        own = [u.with_contexts([(SCHEME, u.toolchain, u.label)]) for u in publish.values()]
        delta = inv.apply(Transition(f"tc{i}", [("publish", *prod.v1(u)) for u in own],
                                     f"publish {name}"))
        disc.update(delta)
        dep = {"publish_cpu_s": time.process_time() - t0, "refused": delta.refused,
               "index_mismatches": disc.compare(), "clients": {}, "controls": {}}
        for cname, c in {**clients, **controls}.items():
            is_control = cname in controls
            counts, examples, silent = defaultdict(Counter), [], Counter()
            for q in qs[c.toolchain]:
                actual = ev.evaluate(c, q, disc)
                if is_control:
                    want = expected(q, lambda lab: "answer", oracle)
                else:
                    ops = tm["clients"][cname]["operations"]
                    want = expected(q, lambda lab, op=q.op: ["operation"] if op not in ops
                                    else expect.outcome(cname, name, "normal", op), oracle)
                v = verdict(actual, want, oracle.full(q))
                counts[q.op][v] += 1
                if v in SILENT_WRONG:
                    silent[q.op] += 1
                if v in FAILURES and len(examples) < 5:
                    examples.append({"op": q.op, "args": list(q.args), "verdict": v,
                                     "actual": _brief(actual), "expected": _brief(want)})
            res = {"toolchain": c.toolchain,
                   "verdicts": {op: dict(cn) for op, cn in counts.items()},
                   "silent_wrong": dict(silent), "examples": examples}
            if is_control:
                res["caught"] = sum(silent.values())
                res["queries"] = len(qs[c.toolchain])
                dep["controls"][cname] = res
            else:
                res["failures"] = sum(n for cn in counts.values() for v, n in cn.items()
                                      if v in FAILURES)
                dep["clients"][cname] = res
        out["deployments"][name] = dep
    return out
