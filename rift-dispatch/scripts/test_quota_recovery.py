"""Account-level quota cooldown and frozen authorization tests."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import gift_credits
import quota_recovery


def slot(name, uid=None):
    return {"name": name, "identity": {"uid": uid or ("uid-" + name), "username": name}}


def row(effective, names=("a", "b")):
    return {"effective": effective, "slots": [slot(n) for n in names]}


def fingerprint(agent, name):
    return gift_credits.identity_fingerprint(agent, slot(name))


RESET_MSG = "429 您的使用量已超出频率限制，将在 2026-12-15 00:28:32 UTC+8 重置"
EXPECTED = datetime(2026, 12, 15, 0, 28, 32, tzinfo=timezone(timedelta(hours=8))).timestamp()


class QuotaRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def test_reset_instant_sets_the_cooldown_end(self):
        started = EXPECTED - 300
        result = quota_recovery.observe("codebuddy", row("a"), RESET_MSG, now=started)
        self.assertEqual(result["action"], "cooled")
        self.assertAlmostEqual(result["until"], EXPECTED, delta=1)
        self.assertTrue(quota_recovery.slot_cooling("codebuddy", slot("a"), now=EXPECTED - 1))
        self.assertFalse(quota_recovery.slot_cooling("codebuddy", slot("a"), now=EXPECTED + 1))

    def test_failure_without_a_reset_cools_down_briefly(self):
        result = quota_recovery.observe("codebuddy", row("a"),
                                        "HTTP 429 account quota exhausted", now=1000.0)
        self.assertEqual(result["until"], 1060.0)

    def test_a_past_reset_instant_falls_back_to_a_short_cooldown(self):
        after = datetime(2026, 12, 16, tzinfo=timezone.utc).timestamp()
        result = quota_recovery.observe("codebuddy", row("a"), RESET_MSG, now=after)
        self.assertAlmostEqual(result["until"], after + 60, delta=1)

    def test_a_later_failure_never_shortens_a_same_identity_cooldown(self):
        mark = fingerprint("codebuddy", "a")
        quota_recovery.observe_identity("codebuddy", mark, RESET_MSG, now=EXPECTED - 300)
        result = quota_recovery.observe_identity("codebuddy", mark,
                                                 "HTTP 429 account quota exhausted",
                                                 now=EXPECTED - 240)
        self.assertAlmostEqual(result["until"], EXPECTED, delta=1)

    def test_reset_at_epoch_seconds_milliseconds_and_lowercase_key(self):
        epoch = int(EXPECTED)
        diagnostics = (
            '{"code":6004,"data":{"category":"quota","resetAt":%d}}' % epoch,
            '{"code":6004,"data":{"category":"quota","resetAt":"%d"}}' % epoch,
            '{"code":6004,"data":{"category":"quota","resetat":%d000}}' % epoch,
        )
        for diagnostic in diagnostics:
            with self.subTest(diagnostic=diagnostic):
                self.assertAlmostEqual(quota_recovery.reset_instant(diagnostic), epoch, delta=1)
        result = quota_recovery.observe_identity("codebuddy", fingerprint("codebuddy", "a"),
                                                 diagnostics[0], now=epoch - 300)
        self.assertAlmostEqual(result["until"], epoch, delta=1)

    def test_unattributed_row_is_ignored(self):
        result = quota_recovery.observe("codebuddy", {"effective": "a", "slots": [{"name": "a"}]},
                                        RESET_MSG)
        self.assertEqual(result["action"], "unattributed")
        self.assertFalse(quota_recovery.slot_cooling("codebuddy", slot("a")))

    def test_cooldown_is_keyed_by_the_account_identity(self):
        quota_recovery.observe("codebuddy", row("a"), RESET_MSG, now=EXPECTED - 300)
        self.assertTrue(quota_recovery.slot_cooling("codebuddy", slot("a"), now=EXPECTED - 1))
        self.assertFalse(quota_recovery.slot_cooling("codebuddy", slot("b"), now=EXPECTED - 1))
        # A renamed slot for the same account keeps the cooldown.
        self.assertTrue(quota_recovery.slot_cooling("codebuddy", slot("renamed", uid="uid-a"),
                                                    now=EXPECTED - 1))

    def test_store_never_writes_account_names_or_diagnostics(self):
        diagnostic = "429 account of user carol exhausted SECRET-TOKEN"
        quota_recovery.observe("codebuddy", row("a"), diagnostic, now=1000.0)
        text = (quota_recovery.root() / "codebuddy.json").read_text()
        self.assertNotIn("carol", text)
        self.assertNotIn("SECRET-TOKEN", text)
        self.assertNotIn("uid-a", text)
        for entry in json.loads(text).values():
            self.assertEqual(set(entry), {"until", "reason"})

    def test_expired_entries_are_pruned_on_the_next_write(self):
        quota_recovery.observe("codebuddy", row("a"), "HTTP 429 account quota exhausted",
                               now=1000.0)
        quota_recovery.observe("codebuddy", row("b"), "HTTP 429 account quota exhausted",
                               now=5000.0)
        text = (quota_recovery.root() / "codebuddy.json").read_text()
        self.assertNotIn(fingerprint("codebuddy", "a"), text)
        self.assertIn(fingerprint("codebuddy", "b"), text)

    def test_authorization_list_is_explicit_frozen_and_redacted(self):
        first, second = fingerprint("codebuddy", "a"), fingerprint("codebuddy", "b")
        self.assertEqual(quota_recovery.authorized_identities("codebuddy"), set())
        quota_recovery.authorize("codebuddy", [first, second])
        self.assertEqual(quota_recovery.authorized_identities("codebuddy"), {first, second})
        text = quota_recovery.auth_path("codebuddy").read_text()
        self.assertNotIn("carol", text)
        self.assertNotIn("uid-a", text)
        self.assertEqual(set(json.loads(text)), {"version", "fingerprints"})
        with self.assertRaises(ValueError):
            quota_recovery.authorize("codebuddy", [first])
        quota_recovery.authorize("codebuddy", [first], replace=True)
        self.assertEqual(quota_recovery.authorized_identities("codebuddy"), {first})
        with self.assertRaises(ValueError):
            quota_recovery.authorize("codebuddy", ["not-a-fingerprint"])

    def test_identity_cooling_matches_the_slot_view(self):
        mark = fingerprint("codebuddy", "a")
        quota_recovery.observe_identity("codebuddy", mark,
                                        "HTTP 429 account quota exhausted", now=1000.0)
        self.assertTrue(quota_recovery.identity_cooling("codebuddy", mark, now=1001.0))
        self.assertFalse(quota_recovery.identity_cooling("codebuddy", mark, now=1061.0))

    def test_cli_rejects_other_agents(self):
        with patch("quota_recovery.discover_identities") as discover:
            for argv in (["fingerprints", "--agent", "qoder-cn"],
                         ["authorize", "--agent", "qoder-cn", "--fingerprint", "a" * 16]):
                with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        quota_recovery.main(argv)
                    self.assertEqual(ctx.exception.code, 2)
        discover.assert_not_called()

    def test_discover_identities_reads_fake_rsw_status_without_names(self):
        def fake(*args):
            self.assertEqual(args, ("status", "codebuddy", "--json"))
            return {"agents": [{"id": "codebuddy", "installed": True,
                                "slots": [slot("a"), slot("b")]}]}
        found = quota_recovery.discover_identities("codebuddy", fake)
        self.assertEqual(found, sorted([fingerprint("codebuddy", "a"),
                                        fingerprint("codebuddy", "b")]))
        self.assertNotIn("uid-a", json.dumps(found))


if __name__ == "__main__":
    unittest.main()
