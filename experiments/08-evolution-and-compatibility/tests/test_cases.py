"""Fixture-only compatibility cases, each with hand-computed outcomes.

EVOLVE-7: unknown optional annotation (old reader), unknown required extension,
compatible predecessor beside an unsupported successor, lossy conversion, and a
graph with independently tagged old and new references. Also: new type forms
(EXTEND-4), key-scheme isolation, malformed vs unsupported (MODEL-27), the
support policy (FRESH-2), and the nearby-toolchain control.
"""

import copy
import dataclasses
import tomllib
import unittest
from compression import zstd

from rote08 import fixtures as fx, model, paths
from rote08.client import Client, Evaluator, Query
from rote08.deploy import Discovery, Inventory, Transition
from rote08.oracle import Oracle, verdict
from rote08.producer import Producer
from rote08.sources import SCHEME
from rote08.support import Policy

KA, KB = fx.KA, fx.KB
C2_SPECS = ["rust.decl@1", "rust.decl@2", "rust.deprecation@1", "rust.exports@1",
            "rust.refs@1", "rust.bindings@2"]


def policy(**changes):
    with open(paths.CONFIG / "support-v1.toml", "rb") as h:
        data = tomllib.load(h)
    for key, value in changes.items():
        if isinstance(value, dict):
            data[key] = {**data[key], **value}
        else:
            data[key] = value
    return Policy(data)


def client(name="C", specs=("rust.decl@1", "rust.exports@1", "rust.refs@1"), algs=("sha256",),
           ops=("declaration", "prefix", "references", "refs-to-decl"), **kw):
    return Client(name, frozenset(specs), frozenset(algs), frozenset(ops),
                  kw.pop("scheme", SCHEME), kw.pop("toolchain", fx.TC), **kw)


class Env:
    def __init__(self, pol=None, units=None):
        self.units = units or fx.units()
        self.prod = Producer(fx.by_self(self.units))
        self.inv = Inventory(pol or policy())
        self.disc = Discovery(self.inv)
        self.ev = Evaluator()
        self.n = 0

    def apply(self, *ops):
        self.n += 1
        delta = self.inv.apply(Transition(f"x{self.n}", list(ops)))
        self.disc.update(delta)
        assert self.disc.compare() == 0
        return delta

    def ask(self, c, op, labels, *args):
        scope = tuple((lab, self.units[lab].contexts) for lab in labels)
        return self.ev.evaluate(c, Query(op, scope, args), self.disc)


def outcome(a):
    return a.status, a.reasons


class Extensions(unittest.TestCase):
    def test_unknown_required_extension_blocks_only_its_operation(self):
        e = Env()
        v, objs = e.prod.v1(e.units[KA])
        v = dataclasses.replace(v, extensions=(("ext.cfg-gated-exports@1", ("prefix",)),))
        e.apply(("publish", v, objs))
        old = client()
        self.assertEqual(outcome(e.ask(old, "prefix", [KA], "g")),
                         ("refused", {KA: ("extension",)}))
        self.assertEqual(e.ask(old, "declaration", [KA], "alpha::g|function").status, "complete")
        new = client(extensions=frozenset({"ext.cfg-gated-exports@1"}))
        self.assertEqual(e.ask(new, "prefix", [KA], "g").value, [(KA, "alpha::g|function")])

    def test_old_reader_ignores_unknown_optional_annotation(self):
        e = Env()
        v, objs = e.prod.v1(e.units[KA])
        _, annot, _ = model.decl_v1_to_v2({"records": fx.FACTS[KA]["declarations"]})
        aoid, adata = model.encode("rust.deprecation@1",
                                   {"subject": v.facet("declarations"), "records": annot})
        v = dataclasses.replace(v, annotations=(("rust.deprecation@1", aoid),))
        e.apply(("release", 1), ("publish", v, {**objs, aoid: adata}))
        a = e.ask(client(), "declaration", [KA], "alpha::f|function")
        self.assertEqual(a.status, "complete")
        self.assertEqual(a.value["deprecation"], fx.DEP_F)


class Descriptors(unittest.TestCase):
    def test_policy_refuses_unknown_descriptor(self):
        e = Env()
        v, objs = e.prod.v1(e.units[KA])
        d = e.apply(("publish", dataclasses.replace(v, descriptor=model.DESCRIPTOR_NEXT), objs))
        self.assertEqual(d.refused, [("publish", KA, "unsupported-descriptor")])

    def test_compatible_predecessor_beside_unsupported_successor(self):
        e = Env(policy(descriptors=[model.DESCRIPTOR, model.DESCRIPTOR_NEXT]))
        va, oa = e.prod.v1(e.units[KA])
        vb, ob = e.prod.v1(e.units[KB])
        e.apply(("publish", va, oa),
                ("publish", dataclasses.replace(va, descriptor=model.DESCRIPTOR_NEXT, release=1), {}),
                ("publish", dataclasses.replace(vb, descriptor=model.DESCRIPTOR_NEXT), ob))
        c = client()
        self.assertEqual(e.ask(c, "declaration", [KA], "alpha::g|function").status, "complete")
        self.assertEqual(outcome(e.ask(c, "declaration", [KB], "beta::Thing|struct")),
                         ("refused", {KB: ("descriptor",)}))
        # A scope operation keeps the supported part and names the refused unit.
        a = e.ask(c, "prefix", [KA, KB], "g")
        self.assertEqual((a.status, a.value, a.reasons),
                         ("incomplete", [(KA, "alpha::g|function")], {KB: ("descriptor",)}))


class NewTypeForm(unittest.TestCase):
    def setUp(self):
        self.e = e = Env(policy(schemas={"rust.decl@3": {"introduced": 0}}))
        v1, objs = e.prod.v1(e.units[KA])
        body2, annot, _ = model.decl_v1_to_v2({"records": fx.FACTS[KA]["declarations"]})
        eff = dict(body2["records"]["alpha::g|function"], path="alpha::eff", kind=model.NEW_FORM)
        body3 = {"records": {**body2["records"], "alpha::eff|new_form": eff}}
        d3, b3 = model.encode("rust.decl@3", body3)
        a3, ab3 = model.encode("rust.deprecation@1",
                               {"subject": d3, "records": {**annot, "alpha::eff|new_form": None}})
        down, report = model.decl_v3_to_v2(body3)
        self.report = report
        d2, b2 = model.encode("rust.decl@2", down)
        a2, ab2 = model.encode("rust.deprecation@1", {"subject": d2, "records": annot})
        exports, refs = v1.facet("exports"), v1.facet("references")
        v3 = dataclasses.replace(v1, schemas=(("declarations", "rust.decl@3"),) + v1.schemas[1:],
                                 facets=(("declarations", d3), ("exports", exports),
                                         ("references", refs)),
                                 annotations=(("rust.deprecation@1", a3),), release=1)
        v2 = dataclasses.replace(v1, schemas=(("declarations", "rust.decl@2"),) + v1.schemas[1:],
                                 facets=(("declarations", d2), ("exports", exports),
                                         ("references", refs)),
                                 annotations=(("rust.deprecation@1", a2),),
                                 coverage=(("omitted_kinds", (model.NEW_FORM,)),), release=1)
        e.apply(("release", 1), ("publish", v3, {**objs, d3: b3, a3: ab3}),
                ("publish", v2, {d2: b2, a2: ab2}))
        self.c2 = client(specs=C2_SPECS, prefer=("rust.decl@2", "rust.decl@1"),
                         algs=("sha256", "blake2b-256"))
        self.c4 = dataclasses.replace(self.c2, specs=self.c2.specs | {"rust.decl@3"},
                                      prefer=("rust.decl@3", "rust.decl@2"))

    def test_lossy_conversion_is_reported(self):
        self.assertEqual(self.report["dropped"], {"kind new_form": 1})

    def test_unsupported_form_is_incomplete_never_absent(self):
        e = self.e
        self.assertEqual(outcome(e.ask(self.c2, "declaration", [KA], "alpha::eff|new_form")),
                         ("incomplete", {KA: ("omitted-kinds",)}))
        self.assertEqual(outcome(e.ask(self.c2, "declaration", [KA], "alpha::zz|function")),
                         ("incomplete", {KA: ("omitted-kinds",)}))
        a = e.ask(self.c2, "declaration", [KA], "alpha::f|function")
        self.assertEqual((a.status, a.value["deprecation"]), ("complete", fx.DEP_F))

    def test_new_reader_sees_new_form(self):
        a = self.e.ask(self.c4, "declaration", [KA], "alpha::eff|new_form")
        self.assertEqual((a.status, a.value["kind"], a.value["deprecation"]),
                         ("complete", model.NEW_FORM, None))

    def test_default_policy_refuses_decl3(self):
        e = Env()
        v, objs = e.prod.v1(e.units[KA])
        oid, data = model.encode("rust.decl@3", {"records": {}})
        bad = dataclasses.replace(v, schemas=(("declarations", "rust.decl@3"),) + v.schemas[1:],
                                  facets=(("declarations", oid),) + v.facets[1:])
        d = e.apply(("publish", bad, {**objs, oid: data}))
        self.assertEqual(d.refused, [("publish", KA, "unsupported-schema")])


class KeySchemes(unittest.TestCase):
    def test_equal_key_under_another_scheme_never_matches(self):
        units = {k: u.with_contexts([("invocation-closure-v2", fx.TC, k)])
                 for k, u in fx.units().items()}
        e = Env(policy(key_schemes=["invocation-closure-v1", "invocation-closure-v2"]), units)
        v, objs = e.prod.v1(units[KA])
        e.apply(("publish", v, objs))
        lookups = {k: u.with_contexts([(SCHEME, fx.TC, k)]) for k, u in units.items()}
        e.units = lookups
        self.assertEqual(outcome(e.ask(client(), "declaration", [KA], "alpha::g|function")),
                         ("refused", {KA: ("uncovered",)}))
        e.units = units
        v2client = client(scheme="invocation-closure-v2")
        self.assertEqual(e.ask(v2client, "declaration", [KA], "alpha::g|function").status,
                         "complete")

    def test_policy_refuses_unsupported_scheme(self):
        units = {k: u.with_contexts([("invocation-closure-v2", fx.TC, k)])
                 for k, u in fx.units().items()}
        e = Env(units=units)
        v, objs = e.prod.v1(units[KA])
        self.assertEqual(e.apply(("publish", v, objs)).refused,
                         [("publish", KA, "unsupported-key-scheme")])


class Algorithms(unittest.TestCase):
    def test_mixed_algorithm_graph(self):
        e = Env()
        v, objs = e.prod.v1(e.units[KA])
        e.apply(("publish", v, objs), ("release", 2))
        full, objs = e.prod.v2(e.units[KA], 2)
        e.apply(("publish", full, objs), ("release", 5))
        re, objs = e.prod.rehash(full, "blake2b-256", 5, e.inv.store)
        e.apply(("publish", re, objs))
        only_new = client(specs=C2_SPECS, algs=("blake2b-256",), prefer=("rust.decl@2",))
        # The annotation's subject link still names the decl@2 object by sha256.
        self.assertEqual(outcome(e.ask(only_new, "declaration", [KA], "alpha::f|function")),
                         ("refused", {KA: ("algorithm",)}))
        # The v1 variant (sha256, still listed) also lacks the bindings layer.
        self.assertEqual(outcome(e.ask(only_new, "refs-to-decl", [KA], fx.SA, "alpha::f|function")),
                         ("refused", {KA: ("algorithm", "capability")}))
        self.assertEqual(e.ask(only_new, "prefix", [KA], "g").status, "complete")
        both = dataclasses.replace(only_new, algs=frozenset({"sha256", "blake2b-256"}))
        a = e.ask(both, "declaration", [KA], "alpha::f|function")
        self.assertEqual((a.status, a.value["deprecation"]), ("complete", fx.DEP_F))


class Malformed(unittest.TestCase):
    def test_corrupt_served_object_is_malformed_not_unsupported(self):
        e = Env()
        v, objs = e.prod.v1(e.units[KA])
        e.apply(("publish", v, objs))
        oid = v.facet("declarations")
        e.inv.store.blobs[oid] = zstd.compress(objs[oid].replace(b"Old entry", b"Odd entry"))
        self.assertEqual(outcome(e.ask(client(), "declaration", [KA], "alpha::f|function")),
                         ("refused", {KA: ("malformed",)}))
        self.assertEqual(e.ask(client(), "prefix", [KA], "f").status, "complete")

    def test_annotation_linked_to_another_subject_is_malformed(self):
        e = Env()
        e.apply(("release", 2))
        va, oa = e.prod.v2(e.units[KA], 2)
        vb, ob = e.prod.v2(e.units[KB], 2)
        wrong = dataclasses.replace(va, annotations=(("rust.bindings@2", va.annotation("rust.bindings@2")),
                                                     ("rust.deprecation@1",
                                                      vb.annotation("rust.deprecation@1"))))
        e.apply(("publish", wrong, {**oa, **ob}))
        c = client(specs=C2_SPECS, prefer=("rust.decl@2",))
        self.assertEqual(outcome(e.ask(c, "declaration", [KA], "alpha::f|function")),
                         ("refused", {KA: ("malformed",)}))


class SupportPolicy(unittest.TestCase):
    def test_policy_refusals(self):
        e = Env()
        v, objs = e.prod.v1(e.units[KA])
        e.apply(("publish", v, objs))
        self.assertEqual(e.apply(("retire", "spec:rust.decl@1")).refused,
                         [("retire", "spec:rust.decl@1", "support-window")])
        self.assertEqual(e.apply(("retire", "spec:rust.exports@1")).refused,
                         [("retire", "spec:rust.exports@1", "support-window")])
        v2, objs2 = e.prod.v2(e.units[KB], 0, annotation=False, bindings=False)
        self.assertEqual(e.apply(("publish", v2, objs2)).refused,
                         [("publish", KB, "unsupported-schema")])
        vb, ob = Producer(fx.by_self(e.units)).v1(e.units[KB])   # fresh: all objects
        early = dataclasses.replace(vb, facets=tuple((f, model.retag(o, ob[o], "blake2b-256"))
                                                     for f, o in vb.facets))
        objs3 = {model.retag(o, d, "blake2b-256"): d for o, d in ob.items()}
        self.assertEqual(e.apply(("publish", early, objs3)).refused,
                         [("publish", KB, "unsupported-algorithm")])
        e.apply(("withdraw-package", "alpha@1.0.0", "hazardous-data"))
        again = dataclasses.replace(v, release=3)
        self.assertEqual(e.apply(("publish", again, {})).refused,
                         [("publish", KA, "withdrawn")])
        self.assertEqual(e.inv.apply(Transition("x1", [])).status, "duplicate")
        e.apply(("release", 4))
        self.assertEqual(e.apply(("retire", "spec:rust.decl@1")).refused, [])
        self.assertEqual(e.inv.state[v.vid], "withdrawn:hazardous-data")   # withdrawal persists

    def test_missing_object_refused(self):
        e = Env()
        v, objs = e.prod.v1(e.units[KA])
        first = next(iter(objs))
        objs.pop(first)
        self.assertEqual(e.apply(("publish", v, objs)).refused,
                         [("publish", KA, "missing-object")])


class NearbyToolchain(unittest.TestCase):
    def test_substituting_another_toolchain_is_caught(self):
        prev_facts = copy.deepcopy(fx.FACTS)
        prev_facts[KA]["declarations"]["alpha::g|function"]["docs"] = "New entry point (old rustc)."
        base = fx.units()
        prev = fx.units(fx.TC_PREV, prev_facts)
        kp = fx.key("unit-alpha-prev")
        both = (( SCHEME, fx.TC, KA), (SCHEME, fx.TC_PREV, kp))
        e = Env(units={KA: base[KA].with_contexts(both)})
        v, objs = e.prod.v1(base[KA])
        e.apply(("publish", v, objs))
        honest = client(toolchain=fx.TC_PREV)
        nearby = dataclasses.replace(honest, nearby_toolchain=True)
        self.assertEqual(outcome(e.ask(honest, "declaration", [KA], "alpha::g|function")),
                         ("refused", {KA: ("uncovered",)}))
        got = e.ask(nearby, "declaration", [KA], "alpha::g|function")
        oracle = Oracle({KA: prev[KA]}, {})
        q = Query("declaration", ((KA, both),), ("alpha::g|function",))
        full = oracle.full(q)
        self.assertEqual(got.status, "complete")
        self.assertEqual(verdict(got, full, full), "wrong-answer")
        self.assertEqual(got.value["docs"], "New entry point.")


if __name__ == "__main__":
    unittest.main()
