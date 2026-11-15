"""Hand fixtures: client == independent oracle == literal expectation, and rule
mutations that the fixtures must catch."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rote05 import fixtures, records
from rote05.client import Client, FileStore


def mismatches(only=None):
    bad = []
    for f in fixtures.FIXTURES:
        s = f()
        if only and s.name not in only:
            continue
        for r in s.run():
            if not r["client"] == r["oracle"] == r["expected"]:
                bad.append((s.name, r))
    return bad


class FixtureTest(unittest.TestCase):
    def test_every_fixture_agrees_three_ways(self):
        for f in fixtures.FIXTURES:
            s = f()
            with self.subTest(fixture=s.name):
                for r in s.run():
                    self.assertEqual((r["client"], r["oracle"]), (r["expected"], r["expected"]),
                                     f"{s.name}: {r['step']}")

    def test_fixture_coverage(self):
        names = {f().name for f in fixtures.FIXTURES}
        for want in ("cold-and-cached", "withdrawal-precedence", "withdrawal-expiry",
                     "restart-and-lost-state", "rotation-retirement", "compromise",
                     "missed-rotations", "checkpoint-rollback-fork", "split-view-new-client",
                     "witness-threshold", "purge-no-reinstatement", "bad-signature-and-signer",
                     "expired-and-unlogged", "replay-does-not-restart-grace",
                     "clock-uncertainty"):
            self.assertIn(want, names)

    def test_expected_outcomes_include_refusals(self):
        refusals = {r[3] for f in fixtures.FIXTURES for r in f().steps
                    if r[3].startswith("refused:")}
        for want in ("refused:bad-signature", "refused:unknown-signer", "refused:expired",
                     "refused:withdrawn", "refused:rollback", "refused:equivocation",
                     "refused:checkpoint-rollback", "refused:checkpoint-fork",
                     "refused:consistency", "refused:witness-threshold",
                     "refused:stale-deadline", "refused:not-logged", "refused:no-time",
                     "refused:compromised-signer", "refused:retired-signer",
                     "refused:anchor-skip", "refused:anchor-threshold", "refused:purged",
                     "refused:reinstatement-forbidden", "refused:state-lost",
                     "refused:authority-ordering", "refused:bundle-digest"):
            self.assertIn(want, refusals)

    def test_split_view_honest_witness_refused(self):
        s = fixtures.split_view_new_client()
        self.assertEqual(s.honest_refusals, 1)

    def test_file_store_restart(self):
        s = fixtures.restart_and_loss()
        with tempfile.TemporaryDirectory() as d:
            rows = s.run(store=FileStore(Path(d) / "state.json"))
        for r in rows:
            self.assertEqual(r["client"], r["expected"], r["step"])


class MutationTest(unittest.TestCase):
    """Each mutation weakens one rule; some fixture must then disagree."""

    def assertCaught(self, only=None):
        self.assertTrue(mismatches(only), "mutation not caught by fixtures")

    def test_withdrawal_not_retained(self):
        orig = Client._status_commit

        def weak(self, st, rid, kid):
            if st["state"] == "withdrawn":
                return
            orig(self, st, rid, kid)
        with mock.patch.object(Client, "_status_commit", weak):
            self.assertCaught({"withdrawal-precedence", "withdrawal-expiry"})

    def test_inclusion_not_verified(self):
        def weak(self, rid, incl):
            return incl[0] if incl else 0
        with mock.patch.object(Client, "_inclusion", weak):
            self.assertCaught({"expired-and-unlogged"})

    def test_witness_threshold_one(self):
        orig = Client.offer_checkpoint

        def weak(self, *a):
            self.p = dict(self.p, witness_threshold=1)
            return orig(self, *a)
        with mock.patch.object(Client, "offer_checkpoint", weak):
            self.assertCaught({"witness-threshold"})

    def test_unbounded_grace(self):
        orig = Client.use

        def weak(self, root):
            self.p = dict(self.p, stale_grace=10 ** 9)
            return orig(self, root)
        with mock.patch.object(Client, "use", weak):
            self.assertCaught({"replay-does-not-restart-grace", "cold-and-cached"})

    def test_purge_class_reinstatable(self):
        with mock.patch.object(records, "PURGE_REASONS", ()):
            self.assertCaught({"purge-no-reinstatement"})

    def test_compromise_ignored(self):
        orig = Client.update_anchor

        def weak(self, env, incl=None):
            r = orig(self, env, incl)
            for v in self.s["removed"].values():
                v["disposition"] = "retired"
            return r
        with mock.patch.object(Client, "update_anchor", weak):
            self.assertCaught({"compromise"})


if __name__ == "__main__":
    unittest.main()
