"""The simulation's independent invariant checks on a small synthetic catalog
(no 00 facts needed), including a deliberately broken client they must catch."""

import unittest
from unittest import mock

from rote05 import canon
from rote05.client import Client, Decision
from rote05.sim import Sim
from rote05.world import seeded_keys


def workload():
    roots, purls = {}, {}
    for i in range(12):
        purl = f"pkg:cargo/c{i // 2}@1.0.0"
        r = canon.hexdigest(f"root-{i}".encode())
        roots[r] = {"purl": purl, "facts_digest": canon.hexdigest(f"f{i % 10}".encode()),
                    "facts_zst_bytes": 1000, "target": f"t{i % 2}",
                    "artifact_sha256": canon.hexdigest(purl.encode())}
        purls.setdefault(purl, []).append(r)
    rs = sorted(roots)
    return {"roots": roots, "purls": purls,
            "consumers": [{"name": f"c{j}", "roots": rs[j * 3:j * 3 + 6]} for j in range(3)]}


SIM = {"horizon_days": 1, "use_sample_min": 30, "client_retry_min": 15,
       "max_clock_uncertainty_s": 300, "withdrawals": 4,
       "withdrawal_reasons": ["erroneous-facts", "license"],
       "network": {"latency_median_ms": 40.0, "latency_sigma": 0.5, "bandwidth_mib_s": 10.0,
                   "timeout_s": 5.0, "concurrency": 4},
       "profiles": {"connected": {}, "travel": {"offline_windows_h": [[4, 14]]}},
       "scenario": [{"kind": "rotate", "at_h": 2, "retire_after_h": 4},
                    {"kind": "outage", "endpoint": "log", "at_h": 7, "hours": 2},
                    {"kind": "lose_state", "at_h": 9, "client": 1},
                    {"kind": "compromise", "at_h": 16}]}
CAND = {"id": "t", "status_validity_h": 2, "checkpoint_interval_min": 15,
        "checkpoint_validity_h": 1, "stale_grace_h": 1, "renew_fraction": 0.5,
        "refresh_fraction": 0.25, "witnesses": 3, "witness_threshold": 2,
        "inclusion_on_renewal": False}


class SimTest(unittest.TestCase):
    def test_small_run_has_no_violations(self):
        r = Sim(CAND, SIM, workload(), seeded_keys(3), 1).run()
        self.assertEqual(r["violations"], 0, r["violation_examples"])
        self.assertEqual(r["withdrawal"]["never_observed"], 0)
        self.assertGreater(r["availability_live_roots"]["fresh"], 0.5)
        self.assertEqual(r["recovery"]["clients_not_recovered"], 0)
        self.assertGreater(r["operator"]["log_leaves"], 0)

    def test_inclusion_on_renewal_variant(self):
        r = Sim(dict(CAND, inclusion_on_renewal=True, batch_refresh=True), SIM, workload(),
                seeded_keys(3), 1).run()
        self.assertEqual(r["violations"], 0, r["violation_examples"])

    def test_invariants_catch_a_client_that_ignores_withdrawals(self):
        orig = Client.use

        def broken(self, root):
            adv = self.s["adverse"].pop(root, None)
            try:
                return orig(self, root)
            finally:
                if adv is not None:
                    self.s["adverse"][root] = adv
        with mock.patch.object(Client, "use", broken):
            r = Sim(CAND, SIM, workload(), seeded_keys(3), 1).run()
        kinds = {v[0] for v in r["violation_examples"]}
        self.assertGreater(r["violations"], 0)
        self.assertIn("use-after-known-withdrawal", kinds)

    def test_invariants_catch_fresh_past_expiry(self):
        with mock.patch.object(Client, "use", lambda self, root: Decision("fresh")):
            r = Sim(CAND, SIM, workload(), seeded_keys(3), 1).run()
        kinds = {v[0] for v in r["violation_examples"]}
        self.assertGreater(r["violations"], 0)
        self.assertTrue(kinds & {"fresh-past-expiry", "use-without-delivered-evidence",
                                 "use-after-known-withdrawal"})


if __name__ == "__main__":
    unittest.main()
