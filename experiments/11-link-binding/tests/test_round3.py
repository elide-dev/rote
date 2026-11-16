"""Round 3, Rust: interface graphs, slices, reached-item witnesses, macro provenance,
pairwise table ids. Hand-computed from a synthetic rustdoc JSON; no 00 inputs."""

import copy
import hashlib
import unittest

from rote11 import rust, rust_graph, rust_pairwise


def fn(i, name, inputs=(), out=None):
    return {"id": i, "crate_id": 0, "name": name, "visibility": "public", "attrs": [],
            "deprecation": None, "span": None, "docs": None, "links": {},
            "inner": {"function": {"sig": {"inputs": list(inputs), "output": out}}}}


def doc_dep(go_output=None, extra_root=()):
    """crate `dep`: pub struct Foo (impl Tr for Foo { fn go }), pub trait Tr,
    a private module `inner` glob re-exported at the root (fn helper), a macro m."""
    idx = {
        "0": {"id": 0, "crate_id": 0, "name": "dep", "visibility": "public", "attrs": [],
              "deprecation": None, "inner": {"module": {"is_crate": True,
                                                        "items": [1, 2, 3, 4, *extra_root]}}},
        "1": {"id": 1, "crate_id": 0, "name": "Foo", "visibility": "public", "attrs": [],
              "deprecation": None, "inner": {"struct": {"kind": "unit", "generics": {},
                                                        "impls": [20]}}},
        "2": {"id": 2, "crate_id": 0, "name": "Tr", "visibility": "public", "attrs": [],
              "deprecation": None, "inner": {"trait": {"items": [], "implementations": [20]}}},
        "3": {"id": 3, "crate_id": 0, "name": None, "visibility": "public", "attrs": [],
              "deprecation": None, "inner": {"use": {"source": "inner", "name": "inner",
                                                     "id": 10, "is_glob": True}}},
        "4": {"id": 4, "crate_id": 0, "name": "m", "visibility": "public", "attrs": [],
              "deprecation": None, "span": {"filename": "lib.rs", "begin": [1, 1],
                                            "end": [3, 1]},
              "inner": {"macro": "macro_rules! m { () => { ... }; }"}},
        "10": {"id": 10, "crate_id": 0, "name": "inner", "visibility": "default", "attrs": [],
               "deprecation": None, "inner": {"module": {"is_crate": False, "items": [11]}}},
        "11": fn(11, "helper"),
        "20": {"id": 20, "crate_id": 0, "name": None, "visibility": "default", "attrs": [],
               "deprecation": None, "inner": {"impl": {
                   "trait": {"path": "Tr", "id": 2, "args": None},
                   "for": {"resolved_path": {"path": "Foo", "id": 1, "args": None}},
                   "items": [21]}}},
        "21": fn(21, "go", out=go_output),
    }
    paths = {"0": {"crate_id": 0, "path": ["dep"], "kind": "module"},
             "1": {"crate_id": 0, "path": ["dep", "Foo"], "kind": "struct"},
             "2": {"crate_id": 0, "path": ["dep", "Tr"], "kind": "trait"},
             "4": {"crate_id": 0, "path": ["dep", "m"], "kind": "macro"},
             "11": {"crate_id": 0, "path": ["dep", "inner", "helper"], "kind": "function"}}
    return {"root": 0, "index": idx, "paths": paths, "external_crates": {}}


MACRO_OK = "macro_rules! m { () => { $crate::helper() }; }"
MACRO_HIDDEN = "macro_rules! m { () => { $crate::__private::x() }; }"


def graph(doc, macro=MACRO_OK):
    return rust_graph.Graph(doc, lambda f, b, e: macro)


class InterfaceGraph(unittest.TestCase):
    def test_nodes_and_edges(self):
        g = graph(doc_dep())
        self.assertEqual(sorted(g.nodes), ["dep::Foo|struct", "dep::Tr|trait",
                                           "dep::inner::helper|function", "dep::m|macro",
                                           "dep|module"])
        # A type's node reaches the traits its impls implement; a module reaches its
        # traits (glob imports bring them into scope), not its other items.
        self.assertIn("dep\tdep::Tr", g.nodes["dep::Foo|struct"][1])
        self.assertEqual(g.nodes["dep|module"][1], ["dep\tdep::Tr"])
        # A macro reaches what its `$crate::` paths name.
        self.assertEqual(g.nodes["dep::m|macro"][1], ["dep\tdep::inner::helper"])
        self.assertEqual(g.opaque, set())

    def test_impl_member_change_moves_type_and_trait_digests_only(self):
        a, b = graph(doc_dep()), graph(doc_dep(go_output={"primitive": "u8"}))
        changed = sorted(k for k in a.nodes if a.nodes[k][0] != b.nodes[k][0])
        self.assertEqual(changed, ["dep::Foo|struct", "dep::Tr|trait"])

    def test_new_root_name_changes_module_digest(self):
        d = doc_dep(extra_root=[30])
        d["index"]["30"] = fn(30, "fresh")
        d["paths"]["30"] = {"crate_id": 0, "path": ["dep", "fresh"], "kind": "function"}
        a, b = graph(doc_dep()), graph(d)
        self.assertNotEqual(a.nodes["dep|module"][0], b.nodes["dep|module"][0])
        self.assertEqual(a.nodes["dep::Foo|struct"][0], b.nodes["dep::Foo|struct"][0])

    def test_hidden_macro_path_is_opaque(self):
        self.assertEqual(graph(doc_dep(), MACRO_HIDDEN).opaque, {"dep::m|macro"})

    def test_resolve_through_private_glob(self):
        gs = {"dep": rust_graph.Loaded(graph(doc_dep()).to_json())}
        self.assertEqual(rust_graph.resolve(gs, "dep", ["helper"]), {"dep\tdep::inner::helper"})
        self.assertEqual(rust_graph.resolve(gs, "dep", ["Foo"]), {"dep\tdep::Foo"})
        self.assertIsNone(rust_graph.resolve(gs, "dep", ["missing"]))
        # A path continuing below a type names a member: the type.
        self.assertEqual(rust_graph.resolve(gs, "dep", ["Foo", "new"]), {"dep\tdep::Foo"})


class Slices(unittest.TestCase):
    def setUp(self):
        self.gs = {"dep": rust_graph.Loaded(graph(doc_dep()).to_json())}

    def test_closure(self):
        reached, unw, _ = rust_graph.slice_of({("dep", "dep::Foo")}, self.gs)
        self.assertEqual(reached, {"dep": ["dep::Foo|struct", "dep::Tr|trait"]})
        self.assertEqual(unw, set())
        # Another crate's view of a re-exported path resolves through the modules.
        reached, unw, _ = rust_graph.slice_of({("dep", "dep::helper")}, self.gs)
        self.assertEqual(reached, {"dep": ["dep::inner::helper|function"]})
        # An undocumented item and a crate without a graph make the crate unwitnessed.
        _, unw, _ = rust_graph.slice_of({("dep", "dep::__private")}, self.gs)
        self.assertEqual(unw, {"dep"})
        _, unw, _ = rust_graph.slice_of({("other", "other::X")}, self.gs)
        self.assertEqual(unw, {"other"})
        _, unw, _ = rust_graph.slice_of({("pm", "pm::Derive")}, self.gs, unavailable_ok={"pm"})
        self.assertEqual(unw, set())

    def test_digest(self):
        keys = ["dep::Foo|struct", "dep::Tr|trait"]
        nodes = {"dep::Foo|struct": "aa", "dep::Tr|trait": "bb"}
        want = hashlib.sha256(b"dep::Foo|struct=aa\ndep::Tr|trait=bb\n").hexdigest()[:16]
        self.assertEqual(rust_graph.slice_digest(keys, nodes.get), want)
        # A key absent in the consumer's graph renders as `None`: never equal.
        self.assertNotEqual(rust_graph.slice_digest(keys, {"dep::Foo|struct": "aa"}.get), want)


class UseScan(unittest.TestCase):
    def test_scan(self):
        src = ('// use fake::Gone;\n'
               'use dep::{Foo, inner::*, Tr as _};\n'
               'pub(crate) use ::other::x as y;\n'
               'fn f() { let s = "use nope::X;"; use dep::helper; }\n'
               '#[macro_use]\nextern crate dep as d;\n')
        uses, aliases, macro_use = rust_graph.scan_uses(src)
        self.assertEqual(uses, [(["dep", "Foo"], False), (["dep", "inner"], True),
                                (["dep", "Tr"], False), (["other", "x"], False),
                                (["dep", "helper"], False)])
        self.assertEqual(aliases, {"d": "dep"})
        self.assertEqual(macro_use, ["dep"])

    def test_dollar_crate_paths(self):
        self.assertEqual(rust_graph.dollar_crate_paths("$crate::a::b!(x); $crate :: c::*"),
                         [(["a", "b"], False), (["c"], True)])


class Witness(unittest.TestCase):
    """Binder._witness with a hand-built slice and consumer graph."""

    R, P, D = "r@1.0.0", "default-aarch64-apple-darwin", "dep@1.2.0"

    def binder(self, slice_rec, consumer_nodes):
        b = rust.Binder.__new__(rust.Binder)
        b.use_slices = True
        b._slices = {self.R: {self.P: slice_rec}}
        b._graphs = {self.D: ({"dp": 0}, {k: [[d, [0]]] for k, d in consumer_nodes.items()})}
        b.status = {(self.D, "c1"): (True, "dp", None), ("far@1.1.0", "f1"): (True, "fp", None)}
        b.by_rid = {}
        b.dep_pids = {}
        b.shards = {self.D: {"profiles": {"dp": {"sysroot": ["core"]}}},
                    "far@1.1.0": {"profiles": {"fp": {"sysroot": ["core"]}}}}
        return b

    def shard(self, proc=False):
        return {"release": self.R, "profiles": {self.P: {"sysroot": ["core"], "closure": {
            "dep@~1": ["dep@1.1.0", "c0", proc, "dep"],
            "far@~1": ["far@1.0.0", "f0", False, "far"]}}}}

    def rec(self, unw=()):
        keys = ["dep::Foo|struct"]
        return {"stats": {"status": "ok"}, "unwitnessed": {u: "x" for u in unw},
                "crates": {"dep": [rust_graph.slice_digest(keys, {keys[0]: "aa"}.get), keys]}}

    def cslots(self, proc=False):
        return {"dep@~1": [self.D, "c1", proc, "dep"], "far@~1": ["far@1.1.0", "f1", False, "far"]}

    def test_equal_slice_and_unreached(self):
        b = self.binder(self.rec(), {"dep::Foo|struct": "aa", "dep::Other|struct": "zz"})
        dropped, sliced, why = b._witness({"dep@~1", "far@~1"}, self.shard(), [self.P],
                                          self.cslots())
        self.assertTrue(sliced)
        self.assertEqual(dropped, {"dep@~1", "far@~1"})
        self.assertEqual(why, {"dep@~1": "witnessed equal", "far@~1": "not reached"})

    def test_differing_slice_kept(self):
        b = self.binder(self.rec(), {"dep::Foo|struct": "ab"})
        dropped, _, why = b._witness({"dep@~1"}, self.shard(), [self.P], self.cslots())
        self.assertEqual((dropped, why["dep@~1"]), (set(), "slice differs"))

    def test_unwitnessed_and_proc_macro_kept(self):
        b = self.binder(self.rec(unw=["far"]), {"dep::Foo|struct": "aa"})
        dropped, _, why = b._witness({"far@~1"}, self.shard(), [self.P], self.cslots())
        self.assertEqual((dropped, why["far@~1"]), (set(), "unwitnessed"))
        b = self.binder(self.rec(), {"dep::Foo|struct": "aa"})
        dropped, _, why = b._witness({"dep@~1"}, self.shard(proc=True), [self.P],
                                     self.cslots(proc=True))
        self.assertEqual((dropped, why["dep@~1"]), (set(), "proc-macro"))

    def test_sysroot_must_match(self):
        # A changed dependency that loads alloc into the graph adds alloc's blanket
        # impls to R's impl lists: no change is dropped.
        b = self.binder(self.rec(), {"dep::Foo|struct": "aa"})
        b.shards[self.D]["profiles"]["dp"]["sysroot"] = ["alloc", "core"]
        dropped, _, why = b._witness({"dep@~1"}, self.shard(), [self.P], self.cslots())
        self.assertEqual(dropped, set())
        self.assertIn("toolchain", why["dep@~1"])
        # ... unless R itself surely loads std (and so alloc): then a subset suffices.
        sh = self.shard()
        sh["profiles"][self.P]["sysroot"] = ["alloc", "core", "std"]
        sh["surely_std"] = True
        dropped, _, _ = b._witness({"dep@~1"}, sh, [self.P], self.cslots())
        self.assertEqual(dropped, {"dep@~1"})

    def test_sysroot_own_loads_from_slice(self):
        # Producer graph {alloc, core}; producer-side dependencies loaded only core,
        # so R itself loads alloc: a consumer whose dependencies load {core} matches.
        b = self.binder(dict(self.rec(), deps_sysroot=["core"]), {"dep::Foo|struct": "aa"})
        sh = self.shard()
        sh["profiles"][self.P]["sysroot"] = ["alloc", "core"]
        self.assertEqual(b._witness({"dep@~1"}, sh, [self.P], self.cslots())[0], {"dep@~1"})
        # Had the producer-side dependencies loaded alloc, R's own loads are unknown.
        b = self.binder(dict(self.rec(), deps_sysroot=["alloc", "core"]),
                        {"dep::Foo|struct": "aa"})
        self.assertEqual(b._witness({"dep@~1"}, sh, [self.P], self.cslots())[0], set())

    def test_no_slice_no_witness(self):
        b = self.binder(None, {})
        b._slices = {self.R: {}}
        self.assertEqual(b._witness({"dep@~1"}, self.shard(), [self.P], self.cslots()),
                         (set(), False, {}))

    def test_macro_provenance(self):
        b = self.binder(self.rec(), {})
        b.client = {"units": []}
        b._proc = {"pm": "d1"}
        shard = {"release": self.R, "macro_prov": {"a.rs": ["pm"], "b.rs": ["dep"],
                                                   "c.rs": ["core"]},
                 "profiles": {self.P: {"closure": {"pm@~1": ["pm@1.0.0", "k", True, "pm"],
                                                   "dep@~1": ["dep@1.1.0", "c0", False, "dep"]},
                                       "proc_closures": {"pm": "d1"}}}}
        cs = {"pm@~1": ["pm@1.0.0", "k", True, "pm"], "dep@~1": [self.D, "c1", False, "dep"]}
        # Same proc-macro release, class and closure; dep witnessed: nothing.
        self.assertEqual(b._macro_bad(shard, [self.P], cs, set()), set())
        # dep still effective: files invoking dep's macros.
        self.assertEqual(b._macro_bad(shard, [self.P], cs, {"dep@~1"}), {"b.rs"})
        # The proc macro's own closure differs (e.g. another syn): its files.
        b._proc = {"pm": "d2"}
        self.assertEqual(b._macro_bad(shard, [self.P], cs, set()), {"a.rs"})


class PairwiseIds(unittest.TestCase):
    def test_tid(self):
        pid = "default+cargo-aarch64-apple-darwin"
        tid = rust_pairwise.tid_of(pid, "memchr", "2.7.4")
        self.assertEqual(tid, "pw~memchr@2.7.4~default+cargo-aarch64-apple-darwin")
        self.assertEqual(rust_pairwise.parse_tid(tid), (pid, "memchr", "2.7.4"))
        self.assertIsNone(rust_pairwise.parse_tid(pid))
        self.assertEqual(rust.parse_pid(tid)[2], "aarch64-apple-darwin")


if __name__ == "__main__":
    unittest.main()
