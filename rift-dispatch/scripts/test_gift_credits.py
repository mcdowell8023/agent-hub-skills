"""Offline lifecycle tests for the non-cash Qoder gift-credit path."""
import json
import os
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import gift_credits as gift


def slot(name, uid=None, username=None, expires_at="2020-01-01T00:00:00Z", **extra):
    """An rsw slot row. The stable account identity is what authorizes it."""
    row = {"name": name, "expires_at": expires_at}
    identity = {}
    if uid:
        identity["uid"] = uid
    if username:
        identity["username"] = username
    if identity:
        row["identity"] = identity
    row.update(extra)
    return row


def fingerprint(name, uid=None, username=None):
    return gift.identity_fingerprint(gift.AGENT, slot(name, uid=uid, username=username))


class GiftLifecycleTests(unittest.TestCase):
    SLOTS = [fingerprint("slot-a", uid="uid-a"), fingerprint("slot-b", uid="uid-b")]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        discovery = patch.object(gift, "discover_slot_records",
                                 return_value=[{"name": "slot-a", "fingerprint": self.SLOTS[0]},
                                               {"name": "slot-b", "fingerprint": self.SLOTS[1]}])
        discovery.start()
        self.addCleanup(discovery.stop)

    def test_unconfigured_keeps_original_strict_behavior(self):
        self.assertFalse(gift.is_enabled())
        self.assertFalse(gift.is_retired())
        status = gift.status()
        self.assertEqual((status["enabled"], status["active"], status["retired"]), (False, False, False))
        self.assertIsNone(status["expires_at"])

    def test_enable_requires_user_approval_and_is_device_local(self):
        with self.assertRaises(ValueError):
            gift.enable("scope", "source", None, user_approved=False)
        self.assertFalse(gift.is_enabled())
        gift.enable("existing gift credits", "user-authorized", None, user_approved=True)
        self.assertTrue(gift.is_enabled())
        directory = gift.state_dir()
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        path = directory / gift.STATE_NAME
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        row = json.loads(path.read_text())
        self.assertEqual((row["enabled"], row["retired"]), (True, False))
        self.assertNotIn("password", json.dumps(row))

    def test_enable_supports_time_limit(self):
        gift.enable("scope", "source", "2099-01-01T00:00:00Z", user_approved=True)
        self.assertTrue(gift.is_enabled())
        path = gift.state_dir() / gift.STATE_NAME
        row = json.loads(path.read_text())
        row["expires_at"] = "2020-01-01T00:00:00+00:00"
        path.write_text(json.dumps(row))
        os.chmod(path, 0o600)
        self.assertFalse(gift.is_enabled())

    def test_exhaust_requires_user_approval_and_is_permanent(self):
        gift.enable("scope", "source", None, user_approved=True)
        with self.assertRaises(ValueError):
            gift.exhaust("evidence", user_approved=False)
        self.assertFalse(gift.is_retired())
        gift.exhaust("vendor receipt", user_approved=True)
        self.assertTrue(gift.is_retired())
        self.assertFalse(gift.is_enabled())
        gift.exhaust("vendor receipt", user_approved=True)
        with self.assertRaises(ValueError):
            gift.enable("scope", "source", None, user_approved=True)
        self.assertTrue(gift.is_retired())

    def test_disable_stops_path_but_does_not_reverse_retirement(self):
        gift.enable("scope", "source", None, user_approved=True)
        gift.disable()
        self.assertFalse(gift.is_enabled())
        gift.enable("scope", "source", None, user_approved=True)
        gift.exhaust("evidence", user_approved=True)
        gift.disable()
        self.assertTrue(gift.is_retired())
        self.assertFalse(gift.is_enabled())

    def test_status_reads_back_without_payload_details(self):
        gift.enable("secret scope value", "user-authorized", None, user_approved=True)
        status = gift.status()
        self.assertTrue(status["active"])
        self.assertNotIn("secret scope value", json.dumps(status))

    def test_tampered_or_unreadable_state_fail_closed(self):
        gift.enable("scope", "source", None, user_approved=True)
        path = gift.state_dir() / gift.STATE_NAME
        path.write_text("not json")
        self.assertFalse(gift.is_enabled())
        gift.enable("scope", "source", None, user_approved=True)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IROTH)
        self.assertFalse(gift.is_enabled())
        with self.assertRaises(ValueError):
            gift.exhaust("evidence", user_approved=True)

    def test_enable_freezes_fingerprints_and_never_adds_new_slots(self):
        gift.enable("scope", "source", None, user_approved=True)
        path = gift.state_dir() / gift.STATE_NAME
        row = json.loads(path.read_text())
        self.assertEqual([s["fingerprint"] for s in row["slots"]], sorted(self.SLOTS))
        self.assertNotIn("slot-a", path.read_text())
        with patch.object(gift, "discover_slot_records",
                          return_value=[{"name": "new-slot", "fingerprint": fingerprint("new-slot", uid="uid-new")}]):
            gift.enable("scope", "source", None, user_approved=True)
        row = json.loads(path.read_text())
        self.assertEqual([s["fingerprint"] for s in row["slots"]], sorted(self.SLOTS))

    def test_explicit_slot_signals_retire_only_when_all_slots_exhausted(self):
        gift.enable("scope", "source", None, user_approved=True)
        first = gift.observe("Add-on gift credits exhausted " + self.SLOTS[0], "probe", self.SLOTS[0])
        self.assertEqual(first["action"], "slot-exhausted")
        self.assertFalse(first["retired"])
        self.assertTrue(gift.is_enabled())
        second = gift.observe("赠额余额耗尽 " + self.SLOTS[1], "acp", self.SLOTS[1])
        self.assertTrue(second["retired"])
        self.assertTrue(gift.is_retired())
        self.assertFalse(gift.is_enabled())
        self.assertEqual(gift.status()["exhaustedSlots"], 2)
        # After retirement no further signal can change the conclusion.
        self.assertEqual(gift.observe("gift credits exhausted " + self.SLOTS[0], "probe", self.SLOTS[0])["action"],
                         "ignored")

    def test_public_limits_queues_and_unknown_slots_do_not_mark(self):
        gift.enable("scope", "source", None, user_approved=True)
        transient = (
            "RESOURCE_LIMIT isQueued=true retryAfterSeconds=60",
            "HTTP 429 rate limit reached",
            "HTTP 429 organization quota exhausted",
            "五小时窗口限流，请稍后重试",
            "单槽并发名额已满",
            "HTTP 429 five hour window limit",
        )
        for diagnostic in transient:
            with self.subTest(diagnostic=diagnostic):
                self.assertEqual(gift.observe(diagnostic, "probe", self.SLOTS[0])["action"], "ignored")
        unknown = fingerprint("new-paid-slot", uid="uid-paid")
        self.assertEqual(gift.observe("gift credits exhausted", "probe", unknown)["action"], "ignored")
        self.assertEqual(gift.status()["exhaustedSlots"], 0)
        self.assertFalse(gift.is_retired())

    def test_concurrent_slot_marks_do_not_overwrite_each_other(self):
        import threading
        gift.enable("scope", "source", None, user_approved=True)
        errors = []
        def mark(fp):
            try:
                gift.mark_slot_exhausted(fp, "evidence", "probe")
            except Exception as exc:  # noqa: BLE001 - surfaced in assertion below
                errors.append(exc)
        threads = [threading.Thread(target=mark, args=(fp,)) for fp in self.SLOTS]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertTrue(gift.is_retired())
        self.assertEqual(gift.status()["exhaustedSlots"], 2)

    def test_manual_exhaust_marks_every_frozen_slot(self):
        gift.enable("scope", "source", None, user_approved=True)
        gift.exhaust("full explicit conclusion", user_approved=True)
        status = gift.status()
        self.assertTrue(status["retired"])
        self.assertEqual((status["exhaustedSlots"], status["frozenSlots"]), (2, 2))

    def test_rate_limit_queue_and_window_do_not_retire(self):
        from dispatch_control import recovery
        diagnostics = (
            "RESOURCE_LIMIT isQueued=true retryAfterSeconds=60",
            "HTTP 429 rate limit reached",
            "HTTP 429 single slot limit, retry-after: 3600",
            "HTTP 429 five hour window limit",
        )
        for diagnostic in diagnostics:
            with self.subTest(diagnostic=diagnostic):
                self.assertEqual(recovery(diagnostic), "backoff")
        self.assertFalse(gift.is_retired())
        self.assertFalse((gift.state_dir() / gift.STATE_NAME).exists())

    def test_cli_enable_can_freeze_only_the_current_slot(self):
        # Two accounts are registered, but only the effective one is frozen.
        run = lambda *args: {"agents": [{"id": gift.AGENT, "installed": True, "effective": "slot-a",
                                          "slots": [slot("slot-a", uid="uid-a"), slot("slot-b", uid="uid-b")]}]}
        command = ["enable", "--scope", "s", "--source", "user-authorized", "--user-approved",
                   "--current-slot-only"]
        with patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}), \
                patch.object(gift, "_default_run", side_effect=run):
            self.assertEqual(gift.main(command), 0)
            status = gift.status()
            self.assertEqual(status["frozenSlots"], 1)
            self.assertEqual(gift.authorized_slots(), [fingerprint("slot-a", uid="uid-a")])

    def test_cli_current_slot_only_reports_the_missing_item(self):
        # No effective slot with a stable identity: the command reports the gap
        # and never falls back to every registered slot.
        run = lambda *args: {"agents": [{"id": gift.AGENT, "installed": True, "effective": None,
                                          "slots": [slot("slot-a", uid="uid-a"), slot("slot-b", uid="uid-b")]}]}
        command = ["enable", "--scope", "s", "--source", "user-authorized", "--user-approved",
                   "--current-slot-only"]
        out = StringIO()
        with patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}), \
                patch.object(gift, "_default_run", side_effect=run), \
                redirect_stdout(out):
            self.assertEqual(gift.main(command), 2)
        report = json.loads(out.getvalue())
        self.assertTrue(report["missing"])
        self.assertIn("stable identity", report["error"])
        self.assertFalse(gift.is_enabled())
        self.assertEqual(gift.status()["frozenSlots"], 0)

    def test_cli_current_slot_only_never_widens_an_existing_authorization(self):
        run = lambda *args: {"agents": [{"id": gift.AGENT, "installed": True, "effective": "slot-a",
                                          "slots": [slot("slot-a", uid="uid-a"), slot("slot-b", uid="uid-b")]}]}
        with patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}), \
                patch.object(gift, "_default_run", side_effect=run):
            self.assertEqual(gift.main(["enable", "--scope", "s", "--source", "user-authorized",
                                        "--user-approved"]), 0)
            frozen = gift.authorized_slots()
            self.assertEqual(len(frozen), 2)
            self.assertEqual(gift.main(["enable", "--scope", "s", "--source", "user-authorized",
                                        "--user-approved", "--current-slot-only"]), 0)
        self.assertEqual(gift.authorized_slots(), frozen)
        self.assertEqual(gift.status()["frozenSlots"], 2)

    def test_cli_status_exhaust_and_unapproved_enable(self):
        command = ["enable", "--scope", "s", "--source", "user-authorized", "--user-approved"]
        with patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
            self.assertEqual(gift.main(["status"]), 0)
            self.assertEqual(gift.main(command), 0)
            self.assertTrue(gift.is_enabled())
            self.assertEqual(gift.main(command[:-1]), 2)
            self.assertEqual(gift.main(["exhaust", "--evidence", "e"]), 2)
            self.assertEqual(gift.main(["exhaust", "--evidence", "e", "--user-approved"]), 0)
            self.assertTrue(gift.is_retired())
            self.assertEqual(gift.main(command), 2)


class SlotDiscoveryTests(unittest.TestCase):
    """Registration decides authorization; the balance is proven by a live probe."""

    @staticmethod
    def _run(slots, effective=None):
        row = {"id": gift.AGENT, "installed": True, "effective": effective, "slots": slots}
        return lambda *args: {"agents": [row]}

    def test_expired_snapshots_are_still_frozen(self):
        run = self._run([slot("slot-a", uid="uid-a"), slot("slot-b", uid="uid-b")])
        slots = gift.discover_slots(run)
        self.assertEqual(slots, sorted([fingerprint("slot-a", uid="uid-a"),
                                        fingerprint("slot-b", uid="uid-b")]))
        self.assertEqual(len(slots), 2)

    def test_effective_slot_is_frozen_even_when_the_snapshot_is_stale(self):
        run = self._run([slot("slot-a", uid="uid-a"), slot("slot-b", uid="uid-b")], effective="slot-b")
        self.assertIn(fingerprint("slot-b", uid="uid-b"), gift.discover_slots(run))

    def test_enable_freezes_two_expired_registered_slots(self):
        run = self._run([slot("slot-a", uid="uid-a"), slot("slot-b", uid="uid-b")])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            with patch.object(gift, "_default_run", side_effect=run):
                gift.enable("existing gift credits", "user-authorized", None, user_approved=True)
            self.assertTrue(gift.is_enabled())
            row = json.loads((gift.state_dir() / gift.STATE_NAME).read_text())
            self.assertEqual(len(row["slots"]), 2)
            self.assertEqual(gift.status()["frozenSlots"], 2)

    def test_unnamed_and_unreadable_slots_are_not_frozen(self):
        run = self._run([slot("", uid="uid-empty"), slot("slot-a")])
        self.assertEqual(gift.discover_slots(run), [])
        self.assertEqual(gift.discover_slots(lambda *args: (_ for _ in ()).throw(ValueError("no"))), [])

    def test_fingerprint_follows_the_account_not_the_slot_name(self):
        first = gift.identity_fingerprint(gift.AGENT, slot("mcdowell", uid="uid-1"))
        rebound = gift.identity_fingerprint(gift.AGENT, slot("mcdowell", uid="uid-2"))
        self.assertNotEqual(first, rebound)
        self.assertEqual(first, gift.identity_fingerprint(gift.AGENT, slot("other-name", uid="uid-1")))

    def test_a_refreshed_credential_keeps_the_same_fingerprint(self):
        before = gift.identity_fingerprint(gift.AGENT, slot("mcdowell", uid="uid-1", fingerprint="sha256:aaa",
                                                            generation=2))
        after = gift.identity_fingerprint(gift.AGENT, slot("mcdowell", uid="uid-1", fingerprint="sha256:bbb",
                                                           generation=9))
        self.assertEqual(before, after)

    def test_the_raw_identity_is_never_persisted(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            run = self._run([slot("mcdowell", uid="019efce7-aa09-774d-bcaa-9dca4a2cea0b",
                                  username="mcdowell")])
            with patch.object(gift, "_default_run", side_effect=run):
                gift.enable("scope", "source", None, user_approved=True)
            text = (gift.state_dir() / gift.STATE_NAME).read_text()
            self.assertNotIn("019efce7-aa09-774d-bcaa-9dca4a2cea0b", text)
            self.assertNotIn("mcdowell", text)

    def test_a_rebound_slot_is_not_authorized_and_not_probed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            run = self._run([slot("mcdowell", uid="uid-1")])
            with patch.object(gift, "_default_run", side_effect=run):
                gift.enable("scope", "source", None, user_approved=True)
            frozen = gift.authorized_slots()
            self.assertEqual(frozen, [gift.identity_fingerprint(gift.AGENT, slot("mcdowell", uid="uid-1"))])
            # The same slot name now points at another account.
            rebound = self._run([slot("mcdowell", uid="uid-2")])
            with patch.object(gift, "_default_run", side_effect=rebound):
                self.assertNotEqual(gift.current_slot_fingerprint(), frozen[0])
                self.assertFalse(gift.may_probe(gift.current_slot_fingerprint()))
            self.assertFalse(gift.may_probe("0" * 16))

    def test_a_slot_without_a_stable_identity_is_never_authorized(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            run = self._run([slot("mcdowell")])
            with patch.object(gift, "_default_run", side_effect=run):
                with self.assertRaises(ValueError):
                    gift.enable("scope", "source", None, user_approved=True)
            self.assertFalse(gift.is_enabled())
        run = self._run([slot("mcdowell"), slot("other", uid="uid-2")])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            with patch.object(gift, "_default_run", side_effect=run):
                gift.enable("scope", "source", None, user_approved=True)
            self.assertEqual(gift.status()["frozenSlots"], 1)
            self.assertEqual(gift.status()["unidentifiedSlots"], 1)
            self.assertFalse(gift.may_probe(gift.identity_fingerprint(gift.AGENT, slot("mcdowell"))))

    def test_a_username_only_slot_is_authorized_with_the_weaker_identity(self):
        run = self._run([slot("mcdowell", username="mcdowell")])
        self.assertEqual(gift.discover_slots(run),
                         [gift.identity_fingerprint(gift.AGENT, slot("mcdowell", username="mcdowell"))])

    def test_an_old_name_only_state_is_read_as_not_configured(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            gift.enable("scope", "source", None, user_approved=True, slots=["a" * 16])
            path = gift.state_dir() / gift.STATE_NAME
            row = json.loads(path.read_text())
            row["version"] = 1
            path.write_text(json.dumps(row))
            os.chmod(path, 0o600)
            self.assertFalse(gift.is_enabled())
            self.assertFalse(gift.is_retired())
            self.assertEqual(gift.authorized_slots(), [])

    def test_an_old_retired_state_stays_retired_after_the_change(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            gift.enable("scope", "source", None, user_approved=True, slots=["a" * 16])
            path = gift.state_dir() / gift.STATE_NAME
            row = json.loads(path.read_text())
            row["version"] = 1
            row["retired"] = True
            path.write_text(json.dumps(row))
            os.chmod(path, 0o600)
            self.assertTrue(gift.is_retired())
            with self.assertRaises(ValueError):
                gift.enable("scope", "source", None, user_approved=True)


class ExhaustionSignalTests(unittest.TestCase):
    """Only an account-attributed gift balance running out counts."""

    SLOTS = [fingerprint("slot-a", uid="uid-a"), fingerprint("slot-b", uid="uid-b")]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        discovery = patch.object(gift, "discover_slot_records",
                                 return_value=[{"name": "slot-a", "fingerprint": self.SLOTS[0]},
                                               {"name": "slot-b", "fingerprint": self.SLOTS[1]}])
        discovery.start()
        self.addCleanup(discovery.stop)
        gift.enable("scope", "source", None, user_approved=True)

    def test_official_usage_report_is_not_exhaustion(self):
        for diagnostic in ("Plan Credits Used 0/0, Add-on Credits Used 1/600",
                           "Add-on Credits Used 1/600",
                           "Plan Credits Used 0/0",
                           "Add-on Credits 0/600",
                           "Credits Used 0/0"):
            with self.subTest(diagnostic=diagnostic):
                self.assertFalse(gift.explicit_balance_exhaustion(diagnostic))

    def test_unclear_source_and_plain_limits_are_not_exhaustion(self):
        for diagnostic in ("HTTP 429 Too many requests",
                           "credits exhausted",
                           "quota exhausted",
                           "recharge exhausted, credits used up",
                           "Plan Credits Used 0/0, 赠额已用尽"):
            with self.subTest(diagnostic=diagnostic):
                self.assertFalse(gift.explicit_balance_exhaustion(diagnostic))

    def test_account_attributed_gift_balance_counts(self):
        for diagnostic in ("Add-on gift credits exhausted",
                           "赠额余额耗尽",
                           "赠送额度已用完",
                           "已用完本账户赠送额度",
                           "your gift credit balance is exhausted",
                           "Add-on Credits: 0 remaining",
                           "no gift credits left"):
            with self.subTest(diagnostic=diagnostic):
                self.assertTrue(gift.explicit_balance_exhaustion(diagnostic))

    def test_an_explicit_denial_is_not_exhaustion(self):
        for diagnostic in ("gift credits are not exhausted",
                           "add-on gift credits are not exhausted yet",
                           "gift credits have not been exhausted",
                           "赠额未耗尽",
                           "赠送额度没有用完",
                           "gift credits are not depleted"):
            with self.subTest(diagnostic=diagnostic):
                self.assertFalse(gift.explicit_balance_exhaustion(diagnostic))
                self.assertEqual(gift.observe(diagnostic, "probe", self.SLOTS[0])["action"], "ignored")
        self.assertEqual(gift.status()["exhaustedSlots"], 0)

    def test_observe_never_falls_back_to_the_current_slot(self):
        with patch.object(gift, "current_slot_fingerprint", return_value=self.SLOTS[1]):
            result = gift.observe("赠额余额耗尽", "probe", None)
        self.assertEqual(result["action"], "unattributed")
        self.assertEqual(gift.status()["exhaustedSlots"], 0)
        with patch.object(gift, "current_slot_fingerprint", return_value=self.SLOTS[1]):
            result = gift.observe("赠额余额耗尽", "probe", "not-a-fingerprint")
        self.assertEqual(result["action"], "unattributed")
        self.assertEqual(gift.status()["exhaustedSlots"], 0)

    def test_state_keeps_reason_codes_and_drops_raw_diagnostics(self):
        gift.observe("赠额余额耗尽 raw provider detail 42", "probe", self.SLOTS[0])
        text = (gift.state_dir() / gift.STATE_NAME).read_text()
        self.assertNotIn("raw provider detail", text)
        row = json.loads(text)
        marked = [s for s in row["slots"] if s.get("exhausted")]
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0]["reason"], "gift-balance-exhausted")

    def test_retirement_records_a_reason_code(self):
        gift.observe("赠额余额耗尽 first", "probe", self.SLOTS[0])
        gift.observe("赠额余额耗尽 second", "acp", self.SLOTS[1])
        self.assertTrue(gift.is_retired())
        row = json.loads((gift.state_dir() / gift.STATE_NAME).read_text())
        self.assertEqual(row.get("reason"), "gift-balance-exhausted")
        self.assertNotIn("first", json.dumps(row))
        self.assertNotIn("second", json.dumps(row))

    def test_http_429_prefix_does_not_hide_account_gift_exhaustion(self):
        # A 429 status code must not override an explicit, account-attributed
        # gift balance that is actually gone.
        for diagnostic in (
            "HTTP 429 your gift credit balance is exhausted",
            "HTTP 429 Add-on gift credits exhausted",
            "HTTP 429 赠额余额耗尽",
            "HTTP 429 no gift credits left",
            "HTTP 429 Add-on Credits: 0 remaining",
            "HTTP 429 已用完本账户赠送额度",
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertTrue(gift.explicit_balance_exhaustion(diagnostic))

    def test_http_429_shared_queue_window_and_partial_zero_stay_ignored(self):
        # A 429 status code must not turn a shared, queued, periodic or partial
        # balance signal into a permanent gift exhaustion.
        for diagnostic in (
            "HTTP 429 5-hour window gift credits exhausted",
            "HTTP 429 shared gift credits exhausted",
            "HTTP 429 queue: your gift credits exhausted",
            "HTTP 429 Too Many Requests: gift credits quota exhausted per minute",
            "HTTP 429 共享赠额耗尽",
            "HTTP 429 今日赠额额度耗尽",
            "HTTP 429 Your gift balance is 0.5 credits",
            "HTTP 429 request quota exhausted (gift credits still available)",
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertFalse(gift.explicit_balance_exhaustion(diagnostic))

    def test_http_429_exhaustion_must_attach_to_gift_balance(self):
        # The exhaustion word must sit in a gift-bearing clause, and a full
        # zero value must be a standalone zero, not a trailing decimal digit.
        for diagnostic in (
            "HTTP 429 request quota exhausted; your gift credit balance is 100",
            "HTTP 429 your gift credits have 10.0 left",
            "HTTP 429 Gift credits: 1.0 remaining",
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertFalse(gift.explicit_balance_exhaustion(diagnostic))
        self.assertTrue(gift.explicit_balance_exhaustion(
            "HTTP 429 gift credit balance is 0.00"))

    def test_clause_boundaries_and_sentence_periods(self):
        # Each clause must carry its own gift source and exhaustion; a sentence
        # period must not block a valid trailing zero.
        for diagnostic in (
            "HTTP 429 Request quota exhausted. Your gift balance is 100.",
            "HTTP 429 当前请求额度耗尽。赠额余额为100",
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertFalse(gift.explicit_balance_exhaustion(diagnostic))
        for diagnostic in (
            "HTTP 429 Your gift balance is 0.",
            "HTTP 429 Your gift balance is 0.00.",
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertTrue(gift.explicit_balance_exhaustion(diagnostic))

    def test_http_429_with_shared_or_window_limits_stays_ignored(self):
        # A shared or per-window limit is not an account gift exhaustion, even
        # when an HTTP 429 status code is present.
        for diagnostic in (
            "HTTP 429 organization gift credits exhausted",
            "HTTP 429 five hour window gift credits exhausted",
            "HTTP 429 workspace gift credits exhausted",
            "HTTP 429 rate limit, gift credits exhausted",
            "HTTP 429 five-hour window, 赠额耗尽",
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertFalse(gift.explicit_balance_exhaustion(diagnostic))

    def test_bare_429_and_non_gift_signals_stay_ignored(self):
        for diagnostic in (
            "HTTP 429",
            "HTTP 429 Too many requests",
            "HTTP 429 quota exhausted",
            "HTTP 429 Plan Credits Used 0/0",
            "HTTP 429 recharge gift credits exhausted",
            "HTTP 429 gift credits are not exhausted",
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertFalse(gift.explicit_balance_exhaustion(diagnostic))

    def test_http_429_exhaustion_keeps_stamp_attribution(self):
        # The stamp captured at call start decides attribution; only that slot
        # is marked, and the reason code is still the only persisted detail.
        gift.observe("HTTP 429 your gift credit balance is exhausted", "probe", self.SLOTS[0])
        self.assertEqual(gift.status()["exhaustedSlots"], 1)
        row = json.loads((gift.state_dir() / gift.STATE_NAME).read_text())
        marked = [s for s in row["slots"] if s.get("exhausted")]
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0]["fingerprint"], self.SLOTS[0])
        self.assertEqual(marked[0]["reason"], "gift-balance-exhausted")


if __name__ == "__main__":
    unittest.main()
