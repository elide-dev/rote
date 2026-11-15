"""Producers: v1 publication, v2 conversion with linked layers, and rehashing.

Every stage is timed in process CPU seconds so the cost model can compare
migration work with the extraction work it avoids. Objects are content
addressed, so exports and references objects are shared between v1 and v2
variants: dual publication only adds the replaced facet and the new layers.
"""

import time
from collections import defaultdict

from .deploy import Variant
from .model import decl_v1_to_v2, encode, retag
from .oracle import resolve

V1_SCHEMAS = (("declarations", "rust.decl@1"), ("exports", "rust.exports@1"),
              ("references", "rust.refs@1"))
V2_SCHEMAS = (("declarations", "rust.decl@2"), ("exports", "rust.exports@1"),
              ("references", "rust.refs@1"))


class Producer:
    def __init__(self, by_self):
        self.by_self = by_self
        self.cpu = defaultdict(float)
        self.counts = defaultdict(int)
        self.reports = defaultdict(int)
        self.oids = {}               # (label, spec, alg) -> oid already handed to a store

    def _enc(self, stage, label, name, body, alg, objects):
        t0 = time.process_time()
        oid, data = encode(name, body, alg)
        self.cpu[stage] += time.process_time() - t0
        self.counts[stage] += 1
        objects[oid] = data
        self.oids[(label, name, alg)] = oid
        return oid

    def _shared(self, stage, label, name, make_body, alg, objects):
        oid = self.oids.get((label, name, alg))
        if oid is not None:
            return oid      # already published under this identity; bytes are in the store
        return self._enc(stage, label, name, make_body(), alg, objects)

    def v1(self, u, release=0, producer="producer-1", alg="sha256"):
        f = u.facts()
        objects = {}
        decl = self._shared("v1-encode", u.label, "rust.decl@1",
                            lambda: {"records": f["declarations"]}, alg, objects)
        exports = self._shared("v1-encode", u.label, "rust.exports@1",
                               lambda: {"records": f["exports"], "unresolved": f["unresolved"]},
                               alg, objects)
        refs = self._shared("v1-encode", u.label, "rust.refs@1",
                            lambda: {"records": f["references"]}, alg, objects)
        v = Variant(u.pkg, u.label, u.contexts, V1_SCHEMAS,
                    (("declarations", decl), ("exports", exports), ("references", refs)),
                    producer=producer, release=release)
        return v, objects

    def v2(self, u, release, annotation=True, bindings=True, producer="producer-2",
           alg="sha256"):
        f = u.facts()
        objects = {}
        conv = {}

        def converted():
            if not conv:    # convert at most once per publication, only when needed
                t0 = time.process_time()
                body2, annot, report = decl_v1_to_v2({"records": f["declarations"]})
                self.cpu["v2-convert"] += time.process_time() - t0
                self.reports["converted_records"] += report["records"]
                conv.update(body=body2, annot=annot)
            return conv
        decl = self._shared("v2-encode", u.label, "rust.decl@2", lambda: converted()["body"],
                            alg, objects)
        exports = self._shared("v1-encode", u.label, "rust.exports@1",
                               lambda: {"records": f["exports"], "unresolved": f["unresolved"]},
                               alg, objects)
        refs = self._shared("v1-encode", u.label, "rust.refs@1",
                            lambda: {"records": f["references"]}, alg, objects)
        layers = []
        if annotation:
            layers.append(("rust.deprecation@1",
                           self._shared("annotation-encode", u.label, "rust.deprecation@1",
                                        lambda: {"subject": decl, "records": converted()["annot"]}, alg,
                                        objects)))
        if bindings:
            def make():
                t1 = time.process_time()
                targets = sorted({r["target"] for r in f["references"]})
                recs = {t: resolve(t, self.by_self) for t in targets}
                self.cpu["bindings-resolve"] += time.process_time() - t1
                self.reports["bound_targets"] += sum(1 for v in recs.values() if v)
                self.reports["targets"] += len(recs)
                return {"subject": refs, "records": recs}
            layers.append(("rust.bindings@2",
                           self._shared("bindings-encode", u.label, "rust.bindings@2", make,
                                        alg, objects)))
        v = Variant(u.pkg, u.label, u.contexts, V2_SCHEMAS,
                    (("declarations", decl), ("exports", exports), ("references", refs)),
                    tuple(sorted(layers)), producer=producer, release=release)
        return v, objects

    def rehash(self, v, alg, release, store, producer="producer-3"):
        """Name the same canonical bytes under `alg` (EVOLVE-6). Links inside are unchanged."""
        objects = {}
        t0 = time.process_time()

        def re(oid):
            data = store.get(oid)
            new = retag(oid, data, alg)
            objects[new] = data
            return new
        facets = tuple((f, re(o)) for f, o in v.facets)
        layers = tuple((s, re(o)) for s, o in v.annotations)
        self.cpu["rehash"] += time.process_time() - t0
        self.counts["rehash"] += len(facets) + len(layers)
        self.reports["old_algorithm_links"] += len(layers)
        return Variant(v.package, v.unit, v.context, v.schemas, facets, layers, v.extensions,
                       v.coverage, producer, release, v.descriptor), objects
