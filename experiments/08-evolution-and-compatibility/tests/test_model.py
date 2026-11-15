"""Identities, strict validation, unsupported vs malformed, relay, and converters."""

import copy
import hashlib
import tomllib
import unittest

from rote08 import fixtures as fx, model, paths
from rote08.model import Refusal, encode, open_object, relay_check, retag

ALL = frozenset(model.DEFINITIONS)
SHA = frozenset({"sha256"})


def v1_decl_body():
    return {"records": copy.deepcopy(fx.FACTS[fx.KA]["declarations"])}


class Identities(unittest.TestCase):
    def test_pinned_schema_identities(self):
        with open(paths.CONFIG / "support-v1.toml", "rb") as h:
            pinned = tomllib.load(h)["identities"]
        self.assertEqual(pinned, model.SPECS)

    def test_definition_change_changes_identity(self):
        changed = copy.deepcopy(model.DEFINITIONS["rust.decl@1"])
        changed["fields"]["summary"] = "str?"
        digest = hashlib.sha256(model.canonical(changed)).hexdigest()[:16]
        self.assertNotEqual(f"rust.decl@1#{digest}", model.SPECS["rust.decl@1"])

    def test_rehash_names_same_bytes(self):
        oid, data = encode("rust.decl@1", v1_decl_body())
        other = retag(oid, data, "blake2b-256")
        self.assertTrue(other.startswith("blake2b-256:"))
        self.assertEqual(model.verify_identity(other, data), True)
        with self.assertRaises(ValueError):
            retag(oid, data + b" ", "blake2b-256")


class Opening(unittest.TestCase):
    def test_valid(self):
        oid, data = encode("rust.decl@1", v1_decl_body())
        name, body = open_object(oid, data, SHA, ALL)
        self.assertEqual(name, "rust.decl@1")
        self.assertEqual(body["records"]["alpha::f|function"]["deprecation"], fx.DEP_F)

    def test_unknown_schema_is_unsupported_not_malformed(self):
        oid, data = encode("rust.decl@2", {"records": {}})
        with self.assertRaises(Refusal) as e:
            open_object(oid, data, SHA, frozenset({"rust.decl@1"}))
        self.assertEqual((e.exception.kind, e.exception.reason), ("unsupported", "schema"))

    def test_foreign_spec_id_is_unsupported(self):
        oid, data = encode("rust.decl@1", {"records": {}}, spec="rust.decl@9#0000000000000000")
        with self.assertRaises(Refusal) as e:
            open_object(oid, data, SHA, ALL)
        self.assertEqual(e.exception.kind, "unsupported")

    def test_malformed_outcomes(self):
        oid, data = encode("rust.decl@1", v1_decl_body())
        cases = {
            "identity": (oid, data.replace(b"Old entry", b"Odd entry")),
            "noncanonical": None,
            "schema-violation": None,
        }
        loose = data.replace(b'{"body"', b'{ "body"', 1)
        cases["noncanonical"] = (f"sha256:{hashlib.sha256(loose).hexdigest()}", loose)
        bad = v1_decl_body()
        bad["records"]["alpha::g|function"]["extra"] = 1
        cases["schema-violation"] = encode("rust.decl@1", bad)
        for reason, (o, d) in cases.items():
            with self.assertRaises(Refusal) as e:
                open_object(o, d, SHA, ALL)
            self.assertEqual(e.exception.kind, "malformed", reason)
            self.assertTrue(e.exception.reason.startswith(reason), e.exception.reason)

    def test_unknown_kind_is_malformed_under_exact_schema(self):
        body = v1_decl_body()
        body["records"]["alpha::g|function"]["kind"] = model.NEW_FORM
        oid, data = encode("rust.decl@1", body)
        with self.assertRaises(Refusal) as e:
            open_object(oid, data, SHA, ALL)
        self.assertEqual(e.exception.kind, "malformed")
        v3 = {"records": {k: {f: v for f, v in r.items() if f != "deprecation"} | {"summary": None}
                          for k, r in body["records"].items()}}
        oid3, data3 = encode("rust.decl@3", v3)
        self.assertEqual(open_object(oid3, data3, SHA, ALL)[0], "rust.decl@3")

    def test_unknown_algorithm_and_encoding(self):
        oid, data = encode("rust.decl@1", v1_decl_body(), alg="blake2b-256")
        with self.assertRaises(Refusal) as e:
            open_object(oid, data, SHA, ALL)
        self.assertEqual((e.exception.kind, e.exception.reason), ("unsupported", "algorithm"))
        other = model.canonical({"enc": "capnp-canonical-v0", "spec": model.SPECS["rust.decl@1"],
                                 "body": {}})
        with self.assertRaises(Refusal) as e:
            open_object(f"sha256:{hashlib.sha256(other).hexdigest()}", other, SHA, ALL)
        self.assertEqual((e.exception.kind, e.exception.reason), ("unsupported", "encoding"))


class Relay(unittest.TestCase):
    def test_relays_unknown_schema_bytes_without_semantic_claim(self):
        oid, data = encode("rust.decl@2", {"records": {}})
        claim = relay_check(oid, data, SHA)
        self.assertEqual(claim, {"opaque": True, "verified": "byte-identity",
                                 "semantic_validity": None})
        forwarded = bytes(data)
        self.assertEqual(open_object(oid, forwarded, SHA, ALL)[0], "rust.decl@2")
        with self.assertRaises(Refusal) as e:   # the relay cannot interpret it
            open_object(oid, data, SHA, frozenset({"rust.decl@1"}))
        self.assertEqual(e.exception.kind, "unsupported")

    def test_relay_refuses_bytes_it_cannot_verify(self):
        oid, data = encode("rust.decl@2", {"records": {}}, alg="blake2b-256")
        with self.assertRaises(Refusal):
            relay_check(oid, data, SHA)
        oid, data = encode("rust.decl@2", {"records": {}})
        with self.assertRaises(Refusal) as e:
            relay_check(oid, data + b"x", SHA)
        self.assertEqual(e.exception.kind, "malformed")


class Converters(unittest.TestCase):
    def test_forward_preserving_round_trip(self):
        body1 = v1_decl_body()
        body2, annot, report = model.decl_v1_to_v2(body1)
        self.assertFalse(report["lossy"])
        self.assertEqual(annot["alpha::f|function"], fx.DEP_F)
        self.assertIsNone(annot["alpha::g|function"])        # explicit "not deprecated"
        self.assertEqual(body2["records"]["alpha::f|function"]["summary"], "Old entry point.")
        self.assertIsNone(model.validate("rust.decl@2", body2))
        back, report = model.decl_v2_to_v1(body2, annot)
        self.assertEqual(back, body1)
        self.assertEqual(report["dropped"], {"summary (derivable)": 3})

    def test_backward_without_annotation_is_refused_not_guessed(self):
        body2, _, _ = model.decl_v1_to_v2(v1_decl_body())
        out, report = model.decl_v2_to_v1(body2, None)
        self.assertIsNone(out)
        self.assertTrue(report["lossy"])
        self.assertEqual(report["dropped"], {"deprecation (unknown, not representable)": 3})
        out, report = model.decl_v2_to_v1(body2, {"alpha::f|function": fx.DEP_F})
        self.assertIsNone(out)
        self.assertEqual(report["dropped"], {"deprecation (unknown, not representable)": 2})

    def test_new_type_form_downconversion_reports_loss(self):
        body2, _, _ = model.decl_v1_to_v2(v1_decl_body())
        rec = dict(body2["records"]["alpha::g|function"], path="alpha::eff", kind=model.NEW_FORM)
        body3 = {"records": dict(body2["records"], **{"alpha::eff|new_form": rec})}
        out, report = model.decl_v3_to_v2(body3)
        self.assertEqual(sorted(out["records"]), sorted(body2["records"]))
        self.assertEqual(report["dropped"], {"kind new_form": 1})
        self.assertEqual(report["omitted_kinds"], ["new_form"])
        self.assertIsNone(model.validate("rust.decl@2", out))


if __name__ == "__main__":
    unittest.main()
