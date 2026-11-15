"""Drive one transition sequence through every strategy and compare with the oracle.

After each transition, every strategy that claims to be current (its derived
revision equals the inventory's) is compared layer by layer with the clean
rebuild and audited for stale content and false completeness. A strategy that
was interrupted (it did not receive a delta) is reported as not current; it is
not compared until it reconciles.
"""

import gc
import time

from .derive import POLICIES, Strategy, audit, compare
from .model import REFS, Inventory


def drive(transitions, queries, policies=POLICIES, interrupt=(), inv=None, on_step=None):
    inv = inv or Inventory()
    strategies = {p: Strategy(p, queries) for p in policies}
    for s in strategies.values():
        s.reset(inv)
    records = []
    for cs in transitions:
        delta = inv.apply(cs)
        rec = {"id": cs.id, "label": cs.label, "status": delta.status,
               "revision": inv.revision, "refused": [list(r) for r in delta.refused],
               "entered": len(delta.entered), "left": len(delta.left),
               "facet_added": len(delta.facet_added), "presence": len(delta.presence),
               "work": {}, "cpu_s": {}, "current": {}, "mismatch": {}, "audit": {},
               "producer_cpu_s": producer_cost(inv, delta),
               "clean_production_cpu_s": clean_production_cost(inv)}
        for p, s in strategies.items():
            if p != "clean" and cs.id in interrupt:
                continue   # the consumer crashed before applying this delta
            gc.disable()   # keep collector pauses over the shared heap out of the timing
            t0 = time.process_time()
            rec["work"][p] = s.apply(inv, delta)
            rec["cpu_s"][p] = time.process_time() - t0
            gc.enable()
        oracle = strategies["clean"].d
        for p, s in strategies.items():
            current = s.d.revision == inv.revision
            rec["current"][p] = current
            if current:
                rec["mismatch"][p] = compare(s.d, oracle)
                rec["audit"][p] = audit(s.d, inv, queries)
        records.append(rec)
        if on_step:
            on_step(rec, inv, strategies)
    return inv, strategies, records


def producer_cost(inv, delta):
    """Extraction CPU (00's measured rusage) for facets this transition produced."""
    total = 0.0
    for k, u in delta.entered.items():
        total += u.cpu.get("declarations", 0.0)
        if REFS in inv.facets[k]:
            total += u.cpu.get("references", 0.0)
    for k in delta.facet_added:
        total += inv.units[k].cpu.get("references", 0.0)
    return total


def clean_production_cost(inv):
    """Extraction CPU to re-produce every served facet from scratch."""
    return sum(u.cpu.get("declarations", 0.0) + (u.cpu.get("references", 0.0) if REFS in inv.facets[k] else 0.0)
               for k, u in inv.served().items())


def seq(*ops_lists, start=0, prefix="t"):
    """Change sets with consecutive predecessors."""
    from .model import ChangeSet
    return [ChangeSet(f"{prefix}{start + i}", start + i, list(ops), label=f"{prefix}{start + i}")
            for i, ops in enumerate(ops_lists)]
