"""RFC 9162 proofs against brute force; DSSE PAE and Ed25519 against public vectors."""

import hashlib
import unittest

from rote05 import keys, merkle
from rote05.envelope import Refused, open_bounded, pae, seal, verified_keyids


def mth(d):
    """RFC 9162 §2.1.1 MTH, written directly from the definition."""
    if not d:
        return hashlib.sha256(b"").digest()
    if len(d) == 1:
        return hashlib.sha256(b"\x00" + d[0]).digest()
    k = 1
    while k * 2 < len(d):
        k *= 2
    return hashlib.sha256(b"\x01" + mth(d[:k]) + mth(d[k:])).digest()


class MerkleTest(unittest.TestCase):
    def setUp(self):
        self.data = [f"leaf-{i}".encode() for i in range(41)]
        self.log = merkle.Log()
        for x in self.data:
            self.log.append(x)

    def test_hand_vector(self):
        a, b, c = b"a", b"b", b"c"
        la, lb, lc = (hashlib.sha256(b"\x00" + x).digest() for x in (a, b, c))
        ab = hashlib.sha256(b"\x01" + la + lb).digest()
        abc = hashlib.sha256(b"\x01" + ab + lc).digest()
        log = merkle.Log()
        for x in (a, b, c):
            log.append(x)
        self.assertEqual(log.root(2), ab)
        self.assertEqual(log.root(3), abc)
        self.assertEqual(log.inclusion(2, 3), [ab])
        self.assertEqual(log.consistency(2, 3), [lc])
        self.assertEqual(merkle.Log().root(), hashlib.sha256(b"").digest())

    def test_roots_and_proofs_against_brute_force(self):
        for n in range(1, 42):
            root = self.log.root(n)
            self.assertEqual(root, mth(self.data[:n]))
            for m in range(n):
                p = self.log.inclusion(m, n)
                self.assertTrue(merkle.verify_inclusion(self.data[m], m, n, p, root))
                self.assertFalse(merkle.verify_inclusion(self.data[m] + b"x", m, n, p, root))
                if n > 1:
                    self.assertFalse(merkle.verify_inclusion(self.data[m], (m + 1) % n, n, p,
                                                             root))
            for m in range(0, n + 1):
                p = self.log.consistency(m, n)
                self.assertTrue(merkle.verify_consistency(m, n, self.log.root(m), root, p))
                if 0 < m < n:
                    forged = mth(self.data[:n - 1] + [b"evil"])
                    self.assertFalse(merkle.verify_consistency(m, n, self.log.root(m), forged, p))
                    if p:
                        bad = list(p)
                        bad[-1] = b"\0" * 32
                        self.assertFalse(merkle.verify_consistency(
                            m, n, self.log.root(m), root, bad))


class EnvelopeTest(unittest.TestCase):
    LIMITS = {"max_envelope_bytes": 4096, "max_signatures": 2, "max_bundle_bytes": 1}

    def test_dsse_pae_vector(self):
        # DSSE protocol specification example.
        self.assertEqual(pae("http://example.com/HelloWorld", b"hello world"),
                         b"DSSEv1 29 http://example.com/HelloWorld 11 hello world")

    def test_ed25519_rfc8032_vector_1(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        sk = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        s = keys.Signer(Ed25519PrivateKey.from_private_bytes(sk))
        self.assertEqual(s.raw_pub.hex(),
                         "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = s.sign(b"")
        self.assertEqual(sig.hex(), "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e0652249"
                         "01555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertTrue(keys.verify(s.raw_pub, sig, b""))
        self.assertFalse(keys.verify(s.raw_pub, sig, b"x"))

    def test_bounded_open_and_verify(self):
        k1, k2 = keys.seeded("a"), keys.seeded("b")
        env = seal(b"payload", [k1])
        body, sigs = open_bounded(env, self.LIMITS)
        self.assertEqual(body, b"payload")
        self.assertEqual(verified_keyids(body, sigs, {k1.kid: k1.raw_pub}), {k1.kid})
        self.assertEqual(verified_keyids(body, sigs, {k2.kid: k2.raw_pub}), set())
        with self.assertRaises(Refused) as e:
            open_bounded(seal(b"p", [k1, k2, k1]), self.LIMITS)
        self.assertEqual(e.exception.reason, "limits")
        with self.assertRaises(Refused) as e:
            open_bounded(b"x" * 5000, self.LIMITS)
        self.assertEqual(e.exception.reason, "limits")
        with self.assertRaises(Refused) as e:
            open_bounded(b'{"payload":"!!","payloadType":"application/vnd.in-toto+json",'
                         b'"signatures":[{"keyid":"k","sig":"AA=="}]}', self.LIMITS)
        self.assertEqual(e.exception.reason, "malformed")


if __name__ == "__main__":
    unittest.main()
