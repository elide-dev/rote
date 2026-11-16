"""TypeScript round 3: shadowed imports, peer slots, declaration index, augmentation
placement, link order, pairwise trees. Hand-computed, no 00 inputs."""

import json
import unittest
from collections import Counter

from rote11 import ts, ts_produce

PID = "ts5.9-bundler"


def binder(**attrs):
    """A Binder with hand-set tables (no merge table or shard on disk)."""
    b = object.__new__(ts.Binder)
    base = {"merge": {}, "decls": {}, "decl_files": {}, "shards": {}, "results": {},
            "decl_prefixes": {}, "spans": {}, "stats": Counter(), "keys_of": {},
            "ts": "5.9", "family": "bundler", "env": {}, "names": set(), "aug_pkg": {},
            "aug_mod": {}, "aug_index": {}, "pkg_aug_index": {}, "entries": {}, "by_key": {}}
    base.update(attrs)
    for k, v in base.items():
        setattr(b, k, v)
    return b


def ctx(**kw):
    out = {"versions": {}, "slot_cause": {}, "changed": set(), "aug_pkg": set(),
           "aug_mod": set(), "self": "r", "prod_augmenters": set(), "pid": PID, "refs": True}
    out.update(kw)
    return out


class Producer(unittest.TestCase):
    def test_ambient_exact(self):
        m = {"ambient_sites": {"module:buffer": ["@types/node@25.3.0:buffer.d.ts:buffer"],
                               "module:node:fs": ["@types/node@25.3.0:fs.d.ts:node:fs"],
                               "module:foo": ["x@1.0.0:a.d.ts:foo*"],
                               "module:bar": []}}
        # Only exact (non-pattern) ambient declarations shadow a file resolution.
        self.assertEqual(ts.ambient_exact(m), ["module:buffer", "module:node:fs"])

    def test_iface_class(self):
        a = {"entries": [{"subpath": ".", "mode": "import", "file": "i.d.ts", "extension": ".d.ts"}],
             "part_digests": {"declarations": "d1", "exports": "e1", "references": "r1"}}
        b = json.loads(json.dumps(a))
        b["part_digests"]["references"] = "r2"  # references do not define the interface
        self.assertEqual(ts.iface_class(a), ts.iface_class(b))
        b["part_digests"]["exports"] = "e2"
        self.assertNotEqual(ts.iface_class(a), ts.iface_class(b))

    def test_ambient_declarers(self):
        ts._MANIFESTS["other@1.0.0"] = {PID: {"globals": {
            "ambient_modules": [["http", "x.d.ts"]], "augmentations": [["events", "y.d.ts"]]}}}
        m = {"env": ["r@1.0.0", "other@1.0.0"],
             "globals": {"ambient_modules": [["http", "http.d.ts"], ["events", "events.d.ts"]]}}
        self.assertEqual(ts.ambient_declarers("r@1.0.0", PID, m), {
            "events": ['other@1.0.0|y.d.ts::"events"', 'r@1.0.0|events.d.ts::"events"'],
            "http": ['other@1.0.0|x.d.ts::"http"', 'r@1.0.0|http.d.ts::"http"']})
        # An environment release without a published manifest: nothing is published.
        m["env"].append("gone@1.0.0")
        ts._MANIFESTS["gone@1.0.0"] = {}
        self.assertEqual(ts.ambient_declarers("r@1.0.0", PID, m), {})

    def test_merged_plan(self):
        def pkg(n, v):
            return {"name": n, "version": v, "integrity": f"sha512-{n}{v}"}
        plan = {"releases": {
            "r@1.0.0": {"packages": {"node_modules/r": pkg("r", "1.0.0"),
                                     "node_modules/d": pkg("d", "1.0.0"),
                                     "node_modules/d/node_modules/e": pkg("e", "1.0.0"),
                                     "node_modules/x": pkg("x", "1.0.0"),
                                     "node_modules/@types/node": pkg("@types/node", "20.0.0")}},
            "d@2.0.0": {"packages": {"node_modules/d": pkg("d", "2.0.0"),
                                     "node_modules/x": pkg("x", "2.0.0"),
                                     "node_modules/y": pkg("y", "1.0.0"),
                                     "node_modules/@types/node": pkg("@types/node", "22.0.0")}}}}
        swap, _ = ts_produce.merged_plan(plan, "r@1.0.0", {"d": "d@2.0.0"}, nest=True)
        self.assertEqual({s: p["version"] for s, p in swap["packages"].items()}, {
            "node_modules/r": "1.0.0", "node_modules/d": "2.0.0",
            "node_modules/x": "1.0.0", "node_modules/d/node_modules/x": "2.0.0",
            "node_modules/y": "1.0.0", "node_modules/@types/node": "20.0.0"})
        peer, notes = ts_produce.merged_plan(plan, "r@1.0.0", {"d": "d@2.0.0"})
        self.assertEqual(peer["packages"]["node_modules/x"]["version"], "1.0.0")
        self.assertNotIn("node_modules/d/node_modules/x", peer["packages"])
        self.assertIn("node_modules/d/node_modules/e", peer["packages"])
        self.assertTrue(any("kept node_modules/x" in n for n in notes))

    def test_variant_name(self):
        self.assertEqual(ts_produce.variant_name("peer", {"@o/t": "@o/t@1.0.0"}),
                         "peer-@o%2ft@1.0.0")


class ConditionClass(unittest.TestCase):
    def test_shadowed_import(self):
        b = binder(merge={'"buffer"': ["@types/node@25.3.0|buffer.d.ts::\"buffer\"", "module"]})
        prof = {"ambient_exact": ["module:buffer", "module:zlib"]}
        self.assertTrue(b.shadowed("module:buffer", prof))
        # The consumer's program has no exact ambient module "zlib": not shadowed.
        self.assertFalse(b.shadowed("module:zlib", prof))
        self.assertFalse(b.shadowed("module:events", prof))

    def test_peer_slot(self):
        u = {"key": "k", "name": "r", "version": "1.0.0", "entries": [],
             "extern_names": ["module:p"], "externs": ["kp"]}
        p18 = {"key": "kp", "name": "p", "version": "18.0.0", "extern_names": [], "externs": []}
        base = {"entries": [], "unresolved_specs": ["module:p"], "ambient_exact": [],
                "bindings": {}}
        variant = {"entries": [], "unresolved_specs": [], "ambient_exact": [],
                   "bindings": {"p@17.0.0": ["module:p"]},
                   "peer": {"p": {"release": "p@17.0.0", "class": "C17"}}}
        sh = {"profiles": {PID: base, PID + "+peer-p@17.0.0": variant}}
        b = binder(by_key={"k": u, "kp": p18},
                   shards={"p@18.0.0": {"profiles": {PID: {"iface_class": "C18"}}}})
        pid, prof, cause = b.select_profile(u, sh, PID)
        self.assertIsNone(pid)
        self.assertIn("peer interface class", cause)
        # Equal interface class: the variant binds.
        b.shards["p@18.0.0"]["profiles"][PID]["iface_class"] = "C17"
        self.assertEqual(b.select_profile(u, sh, PID)[0], PID + "+peer-p@17.0.0")


class DeclarationIndex(unittest.TestCase):
    def test_render_global(self):
        b = binder(env={"e": {"name": "e", "version": "2.0.0"}},
                   merge={"Array": ["toolchain|lib.es5.d.ts::Array", "interface"]},
                   decl_files={"e@2.0.0": {"index.d.ts", "m.d.ts"}},
                   decls={"e@2.0.0|m.d.ts::X": ["e@2.0.0|m.d.ts::X & e@2.0.0|n.d.ts::X", "interface"],
                          "e@2.0.0|m.d.ts::Amb": None})
        c = ctx()
        # 1. A lib declaration proves the global: the consumer's merge, whatever the
        #    producer's environment added.
        self.assertEqual(b.render_global(
            "@global:Array|e@*|index.d.ts::Array & toolchain|lib.es5.d.ts::Array", c),
            ("toolchain|lib.es5.d.ts::Array", None, "interface"))
        # 2. Global only by the file-level test, absent from the merge: the index.
        self.assertEqual(b.render_global("@global:Color|e@*|index.d.ts::Color", c),
                         ("e@2.0.0|index.d.ts::Color", None, None))
        self.assertEqual(b.render_global("@global:X|e@*|m.d.ts::X", c),
                         ("e@2.0.0|m.d.ts::X & e@2.0.0|n.d.ts::X", None, "interface"))
        self.assertIsNone(b.render_global("@global:Amb|e@*|m.d.ts::Amb", c)[0])
        # A file outside the index's program cannot be answered.
        self.assertIsNone(b.render_global("@global:Y|e@*|other.d.ts::Y", c)[0])
        # 3. Not an environment release here: rendered as an ordinary slot.
        self.assertEqual(b.render_global("@global:Z|q@*|z.d.ts::Z", c)[0], "fallthrough")


class Augmentation(unittest.TestCase):
    def test_indexed_merge_same_module_only(self):
        full = '@types/node@24.0.0|http.d.ts::"node:http".IncomingMessage'
        b = binder(env={"@types/node": {"name": "@types/node", "version": "24.0.0"}},
                   decl_files={"@types/node@24.0.0": {"http.d.ts"}},
                   aug_mod={"http": {"a@1.0.0"}, "node:http": {"b@1.0.0"}},
                   decls={full: [full + ' & a@1.0.0|i.d.ts::"http".IncomingMessage', "interface"]})
        c = ctx(aug_mod={"http"})
        # Placed through a re-export ("http" re-exports "node:http"): refused.
        self.assertEqual(b._indexed_merge("@types/node", full, c),
                         "augmentation through a re-export")
        b.decls[full] = [full + ' & b@1.0.0|i.d.ts::"node:http".IncomingMessage', "interface"]
        self.assertEqual(b._indexed_merge("@types/node", full, c),
                         {full, 'b@1.0.0|i.d.ts::"node:http".IncomingMessage'})
        # Two augmenting releases: order-dependent, refused.
        b.decls[full] = [full + ' & a@1.0.0|i.d.ts::"node:http".IncomingMessage'
                         ' & b@1.0.0|i.d.ts::"node:http".IncomingMessage', "interface"]
        self.assertEqual(b._indexed_merge("@types/node", full, c),
                         "several augmentations of one declaration")

    def test_source_range(self):
        decl = json.dumps({"path": "a.d.ts::Auth", "span": {"file": "a.d.ts", "begin": [10, 0],
                                                            "end": [20, 1]}})
        inner = json.dumps({"path": "a.d.ts::Auth.f", "span": {"file": "a.d.ts",
                                                               "begin": [12, 2], "end": [13, 3]}})
        b = binder(entries={"p": [[".", "import", "index.d.ts", ".d.ts"]]},
                   shards={"p@1.0.0": {"declarations": {
                       "a.d.ts::Auth|interface": [[decl, [PID]]],
                       "a.d.ts::Auth.f|method": [[inner, [PID]]]}}},
                   pkg_aug_index={("p", "Other"): {"x"}})
        c = ctx(aug_pkg={"p"})
        self.assertEqual(b._enclosing_chain("p@1.0.0", "a.d.ts", 12, 12), "Auth.f")
        full = "p@1.0.0|src:a.d.ts#12-12"
        self.assertEqual(b._indexed_merge("p", full, c), {full})
        # The enclosing declaration's chain is augmented: its type parameters merge.
        b.pkg_aug_index[("p", "Auth")] = {"x"}
        self.assertIsNone(b._indexed_merge("p", full, c))
        # A range in an entry file (the augmented module's own symbol): not placeable.
        self.assertIsNone(b._indexed_merge("p", "p@1.0.0|src:index.d.ts#1-9", c))


class LinkOrder(unittest.TestCase):
    def test_links_sorted_by_consumer_keys(self):
        # 00 sorts links after substituting unit keys: "aa…" (h2) before "ff…" (@types).
        b = binder(keys_of={"@types/node@24.0.0": {"ff"}, "h2@1.0.0": {"aa"}})
        stored = json.dumps({"links": [["Agent", "@types/node@24.0.0|http.d.ts::Agent"],
                                       ["Agent", "h2@1.0.0|index.d.ts::Agent"],
                                       ["X", "h2@1.0.0|index.d.ts::X"]]})
        v, _ = b.render_decl(stored, ctx(refs=False))
        self.assertEqual([t for _, t in json.loads(v)["links"]],
                         ["h2@1.0.0|index.d.ts::Agent", "@types/node@24.0.0|http.d.ts::Agent",
                          "h2@1.0.0|index.d.ts::X"])
        # A duplicated install under a shared name: the order is unknown.
        b.keys_of["h2@1.0.0"] = {"aa", "bb"}
        self.assertEqual(b.render_decl(stored, ctx(refs=False)),
                         (None, "link order depends on a duplicated install"))


if __name__ == "__main__":
    unittest.main()
