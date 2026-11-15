"""Drive the evolution sequence and judge every client at every snapshot.

After every transition: the inventory's refusals must be exactly the expected
ones, and the incrementally maintained discovery index must equal a clean
rebuild (04's oracle approach). At every snapshot, each client answers every
query; the answer is compared with the expected answer (table outcome +
oracle values) and classified. Control clients are judged against lifecycle
truth only (withdrawn units must never be answered, everything else must
match the oracle); they must produce at least one silent wrong answer, or the
comparison lacks power.
"""

import time
from collections import Counter, defaultdict

from .client import Client, Evaluator, Decoder
from .deploy import Discovery, Inventory
from .oracle import FAILURES, SILENT_WRONG, Expectations, Oracle, expected, verdict
from .producer import Producer
from .scenario import evolution

EXAMPLES = 5


def clients_from(matrix, scheme, toolchain):
    clients = {n: Client.from_config(n, raw, scheme, toolchain)
               for n, raw in matrix["clients"].items()}
    controls = {n: Client.from_config(n, raw, scheme, toolchain)
                for n, raw in matrix.get("controls", {}).items()}
    return clients, controls


class Run:
    def __init__(self, units, by_self, matrix, policy, queries, scheme, toolchain,
                 decoder_capacity=256):
        self.units = units
        self.matrix = matrix
        self.expect = Expectations(matrix)
        self.policy = policy
        self.queries = queries
        self.oracle = Oracle(units, by_self)
        self.clients, self.controls = clients_from(matrix, scheme, toolchain)
        self.evaluator = Evaluator(Decoder(decoder_capacity))
        self.prod = Producer(by_self)
        self.inv = Inventory(policy)
        self.disc = Discovery(self.inv)
        self.transitions = []
        self.snapshots = {}
        self.integrity = []
        self.oracle_cache = {}
        self.full_cache = {}

    # ---------------------------------------------------------------- driving

    def drive(self, sets, batch=100, on_snapshot=None, mutate_update=None):
        for kind, *rest in evolution(self.units, self.prod, self.inv, sets, batch):
            if kind == "transition":
                self._transition(*rest, mutate_update)
            else:
                name, cats = rest
                t0 = time.perf_counter()
                self.snapshots[name] = self.evaluate(name, cats)
                self.snapshots[name]["eval_wall_s"] = time.perf_counter() - t0
                if on_snapshot:
                    on_snapshot(name, self.snapshots[name])
        return self

    def _transition(self, tr, want, mutate_update):
        t0 = time.process_time()
        delta = self.inv.apply(tr)
        apply_cpu = time.process_time() - t0
        t0 = time.process_time()
        touched = (mutate_update or Discovery.update)(self.disc, delta)
        update_cpu = time.process_time() - t0
        t0 = time.process_time()
        mismatches = self.disc.compare()
        clean_cpu = time.process_time() - t0
        got = Counter((op, reason) for op, _, reason in delta.refused)
        rec = {"id": tr.id, "label": tr.label, "status": delta.status,
               "refused": sorted(f"{op}:{reason}" for op, reason in got.elements()),
               "changed": len(delta.changed), "touched": touched,
               "index_mismatches": mismatches, "apply_cpu_s": apply_cpu,
               "update_cpu_s": update_cpu, "clean_rebuild_cpu_s": clean_cpu,
               "release": self.inv.release}
        if want == "duplicate":
            if delta.status != "duplicate":
                self.integrity.append(f"{tr.id} replay was applied instead of ignored")
        elif delta.status != "applied" or got != Counter(want):
            self.integrity.append(f"{tr.id} {tr.label}: refusals {dict(got)} != expected "
                                  f"{dict(Counter(want))}")
        if mismatches:
            self.integrity.append(f"{tr.id} {tr.label}: incremental index differs from clean "
                                  f"rebuild in {mismatches} entries")
        self.transitions.append(rec)

    # ---------------------------------------------------------------- judging

    def _full(self, q):
        hit = self.full_cache.get(q)
        if hit is None:
            hit = self.full_cache[q] = self.oracle.full(q)
        return hit

    def evaluate(self, snap, cats):
        pkg = {lab: u.pkg for lab, u in self.units.items()}
        withdrawn_cats = set(self.matrix.get("lifecycle_withdrawn", ()))
        out = {"clients": {}, "controls": {}, "categories": Counter(cats[pkg[lab]]
                                                                  for lab in self.units)}
        for name, client in self.clients.items():
            ops = set(self.matrix["clients"][name]["operations"])

            def outcome_of(label, op, name=name, ops=ops):
                if op not in ops:
                    return ["operation"]
                return self.expect.outcome(name, snap, cats[pkg[label]], op)
            out["clients"][name] = self._judge(client, snap, outcome_of, cats, pkg)
        for name, client in self.controls.items():
            def truth(label, op):
                return ["withdrawn"] if cats[pkg[label]] in withdrawn_cats else "answer"
            res = self._judge(client, snap, truth, cats, pkg, control=True)
            res["caught"] = sum(res["silent_wrong"].values())
            out["controls"][name] = res
        out["coverage"] = self.coverage(snap, cats, pkg)
        out["storage"] = self.storage()
        return out

    def _judge(self, client, snap, outcome_of, cats, pkg, control=False):
        counts = defaultdict(Counter)
        examples = []
        silent = Counter()
        cpu = 0.0
        for q in self.queries:
            t0 = time.process_time()
            actual = self.evaluator.evaluate(client, q, self.disc)
            cpu += time.process_time() - t0
            want = expected(q, lambda lab: outcome_of(lab, q.op), self.oracle, self.oracle_cache)
            v = verdict(actual, want, self._full(q))
            counts[q.op][v] += 1
            if v in SILENT_WRONG:
                silent[q.op] += 1
            if v in FAILURES and len(examples) < EXAMPLES:
                examples.append({"op": q.op, "args": list(q.args),
                                 "scope": [lab[:12] for lab, _ in q.scope][:4],
                                 "verdict": v, "actual": _brief(actual), "expected": _brief(want)})
        failures = sum(n for c in counts.values() for v, n in c.items() if v in FAILURES)
        return {"verdicts": {op: dict(c) for op, c in counts.items()},
                "failures": 0 if control else failures, "silent_wrong": dict(silent),
                "examples": examples, "client_cpu_s": cpu}

    def coverage(self, snap, cats, pkg):
        """Share of units each client may answer per operation (from the table)."""
        out = {}
        n = len(self.units)
        for name in self.clients:
            ops = self.matrix["clients"][name]["operations"]
            row = {}
            for op in ("declaration", "prefix", "references", "refs-to-decl"):
                if op not in ops:
                    row[op] = None
                    continue
                ok = sum(1 for lab in self.units
                         if self.expect.outcome(name, snap, cats[pkg[lab]], op) == "answer")
                row[op] = ok / n if n else None
            out[name] = row
        return out

    def storage(self):
        """Listed variants and served object bytes by schema (placeholder bytes)."""
        listed = Counter()
        per_unit = Counter()
        served = set()
        combos = Counter()
        for vid, state in self.inv.state.items():
            if self.inv.listing(vid):
                listed[state.split(":")[0]] += 1
                if state == "active":
                    v = self.inv.variants[vid]
                    per_unit[v.unit] += 1
                    served.update(v.object_ids())
                    algs = sorted({o.partition(":")[0] for o in v.object_ids()})
                    # A supported combination: base schema set x algorithm x key scheme x
                    # toolchain. Layers present or not are coverage states of one combination.
                    combos[" | ".join([v.schema("declarations"), ",".join(algs),
                                       ",".join(f"{c[0]}@{c[1]}" for c in v.context)])] += 1
        by_spec = defaultdict(lambda: [0, 0, 0])
        spec_of = self.spec_of()
        for oid in served:
            entry = by_spec[spec_of.get(oid, "?") + " @" + oid.partition(":")[0]]
            entry[0] += 1
            entry[1] += len(self.inv.store.blobs[oid])
            entry[2] += self.inv.store.raw_bytes[oid]
        all_c, all_r = self.inv.store.stored_bytes(list(self.inv.store.blobs))
        return {"listed_variants": dict(listed), "active_combinations": dict(combos),
                "active_variants_per_unit": dict(Counter(per_unit.values())),
                "served_objects": len(served),
                "served_by_schema": {k: {"objects": v[0], "zst_bytes": v[1], "raw_bytes": v[2]}
                                     for k, v in sorted(by_spec.items())},
                "retained_objects": len(self.inv.store.blobs),
                "retained_zst_bytes": all_c, "retained_raw_bytes": all_r}

    def spec_of(self):
        out = {}
        for v in self.inv.variants.values():
            for facet, oid in v.facets:
                out[oid] = v.schema(facet)
            for spec, oid in v.annotations:
                out[oid] = spec
        return out


def _brief(answer):
    value = answer.value
    if isinstance(value, list):
        value = {"n": len(value), "head": [list(x) for x in value[:3]]}
    elif isinstance(value, dict):
        value = {"deprecation": value.get("deprecation"), "kind": value.get("kind"),
                 "path": value.get("path")}
    return {"status": answer.status, "value": value,
            "reasons": {k[:12]: list(v) for k, v in list(answer.reasons.items())[:4]}}
