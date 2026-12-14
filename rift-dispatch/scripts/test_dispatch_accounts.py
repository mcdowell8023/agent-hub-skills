import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from dispatch_accounts import handle, stamp, status_result
import gift_credits
import quota_recovery


def slot(name, expires_at="2099-01-01T00:00:00Z"):
    return {"name": name, "expires_at": expires_at, "last_used_at": name,
            "identity": {"uid": "uid-" + name, "username": name}}


def status(effective):
    return {"installed":True, "effective":effective,"slots":[slot(s) for s in ("a","b")]}


def account_fingerprint(name):
    """The gift fingerprint follows the account behind a slot."""
    return gift_credits.identity_fingerprint("qoder-cn", slot(name))


def codebuddy_identity(name):
    """The account fingerprint behind a CodeBuddy slot, used as the launch stamp."""
    return gift_credits.identity_fingerprint("codebuddy", slot(name))


class AccountTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        quota_recovery.authorize("codebuddy", [codebuddy_identity("a"), codebuddy_identity("b")])

    def test_queue_never_switches(self):
        def forbidden(*args):raise AssertionError("unexpected rsw call")
        self.assertEqual(handle("qoder-cn","403 RESOURCE_LIMIT isQueued",True,forbidden)["action"],"backoff")

    def test_account_scope_switch_only_after_readback(self):
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":return {"agents":[status("b" if len(seen)>2 else "a")]}
            return {"ok":True}
        # The generic switch path must not depend on the host's gift lifecycle state.
        with patch("dispatch_accounts.gift_credits.is_enabled", return_value=False):
            self.assertEqual(handle("qoder-cn","HTTP 429 account quota exhausted",True,fake,stamp("qoder-cn","a"))["action"],"switched")
        self.assertEqual(seen[1],("use","qoder-cn","b","--json"))

    def test_gift_active_host_state_reproduces_no_available_slot(self):
        """Synthetic active gift state reproduces the polluted generic switch."""
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":return {"agents":[status("b" if len(seen)>2 else "a")]}
            return {"ok":True}
        with patch("dispatch_accounts.gift_credits.is_enabled", return_value=True), \
                patch("dispatch_accounts.gift_credits.available_slots", return_value=[]):
            self.assertEqual(handle("qoder-cn","HTTP 429 account quota exhausted",True,fake,
                                    stamp("qoder-cn","a"))["action"],"no-available-slot")
        self.assertEqual([args for args in seen if args[0]=="use"],[])

    def test_deferred_or_ineffective_switch_is_not_success(self):
        def fake(*args):
            return {"agents":[status("a")]} if args[0]=="status" else {}
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,codebuddy_identity("a"))["action"],"pending")

    def test_old_receipt_cannot_change_the_new_account(self):
        def fake(*args):
            self.assertEqual(args[0],"status")
            return {"agents":[status("b")]}
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,codebuddy_identity("a"))["action"],"stale-account")

    def test_gift_switch_only_uses_authorized_slots_with_balance(self):
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":return {"agents":[status("b" if len(seen)>2 else "a")]}
            return {"ok":True}
        allowed=[account_fingerprint("a")]
        with patch("dispatch_accounts.gift_credits.is_enabled", return_value=True), \
                patch("dispatch_accounts.gift_credits.available_slots", return_value=allowed):
            # Only slot "a" is authorized and it is the current one, so nothing can be used.
            self.assertEqual(handle("qoder-cn","HTTP 429 account quota exhausted",True,fake,
                                    stamp("qoder-cn","a"))["action"],"no-available-slot")
        self.assertEqual([args for args in seen if args[0]=="use"],[])
        with patch("dispatch_accounts.gift_credits.is_enabled", return_value=True), \
                patch("dispatch_accounts.gift_credits.available_slots",
                      return_value=[account_fingerprint("a"), account_fingerprint("b")]):
            self.assertEqual(handle("qoder-cn","HTTP 429 account quota exhausted",True,fake,
                                    stamp("qoder-cn","a"))["action"],"switched")
        self.assertEqual([args[:3] for args in seen if args[0]=="use"], [("use","qoder-cn","b")])

    def test_gift_switch_ignores_an_expired_snapshot(self):
        # A gift slot may report a stale expiry and still be authorized.
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":
                return {"agents":[{"installed":True,"effective":"b" if len(seen)>2 else "a","slots":[
                    slot("a","2020-01-01T00:00:00Z"), slot("b","2020-01-01T00:00:00Z")]}]}
            return {"ok":True}
        with patch("dispatch_accounts.gift_credits.is_enabled", return_value=True), \
                patch("dispatch_accounts.gift_credits.available_slots",
                      return_value=[account_fingerprint("a"), account_fingerprint("b")]):
            self.assertEqual(handle("qoder-cn","HTTP 429 account quota exhausted",True,fake,
                                    stamp("qoder-cn","a"))["action"],"switched")

    def test_a_rebound_slot_is_never_used_for_the_gift_path(self):
        # The same slot name now belongs to another account, so it carries no authorization.
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":
                return {"agents":[{"installed":True,"effective":"a","slots":[
                    {"name":"a","expires_at":"2099-01-01T00:00:00Z","last_used_at":"a",
                     "identity":{"uid":"uid-other","username":"a"}}]}]}
            return {"ok":True}
        with patch("dispatch_accounts.gift_credits.is_enabled", return_value=True), \
                patch("dispatch_accounts.gift_credits.available_slots",
                      return_value=[account_fingerprint("a")]):
            self.assertEqual(handle("qoder-cn","HTTP 429 account quota exhausted",True,fake,
                                    stamp("qoder-cn","a"))["action"],"no-available-slot")
        self.assertEqual([args for args in seen if args[0]=="use"],[])

    def test_codebuddy_cli_user_quota_switches(self):
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":return {"agents":[status("b" if len(seen)>2 else "a")]}
            return {"ok":True}
        message = ("429 您的使用量已超出频率限制，将在 2026-12-15 00:28:32 UTC+8 重置，"
                   "您也可以切换其他模型继续使用。")
        self.assertEqual(handle("codebuddy",message,True,fake,codebuddy_identity("a"))["action"],"switched")
        self.assertEqual(seen[1],("use","codebuddy","b","--json"))

    def test_qoder_ignores_the_codebuddy_cli_quota_message(self):
        def forbidden(*args):raise AssertionError("unexpected rsw call")
        message = "429 您的使用量已超出频率限制，将在 2026-12-15 00:28:32 UTC+8 重置"
        self.assertEqual(handle("qoder-cn",message,True,forbidden,stamp("qoder-cn","a"))["action"],"backoff")

    def test_same_identity_alias_of_the_exhausted_account_is_skipped(self):
        seen=[]
        alias = {"name":"a2","expires_at":"2099-01-01T00:00:00Z","last_used_at":"a2",
                 "identity":{"uid":"uid-a","username":"a"}}
        def fake(*args):
            seen.append(args)
            if args[0]=="status":
                return {"agents":[{"installed":True,"effective":"b" if len(seen)>2 else "a","slots":[
                    slot("a"),alias,slot("b")]}]}
            return {"ok":True}
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,
                                codebuddy_identity("a"))["action"],"switched")
        self.assertEqual([args[:3] for args in seen if args[0]=="use"],[("use","codebuddy","b")])

    def test_cooled_account_slot_is_never_selected(self):
        def fake(*args):
            if args[0]=="status":return {"agents":[status("a")]}
            raise AssertionError("unexpected rsw call")
        quota_recovery.observe("codebuddy", {"effective":"b","slots":[slot("a"),slot("b")]},
                               "HTTP 429 account quota exhausted")
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,
                                codebuddy_identity("a"))["action"],"no-available-slot")

    def test_switch_cools_the_account_being_left(self):
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":return {"agents":[status("b" if len(seen)>2 else "a")]}
            return {"ok":True}
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,
                                codebuddy_identity("a"))["action"],"switched")
        self.assertTrue(quota_recovery.slot_cooling("codebuddy",slot("a")))
        self.assertFalse(quota_recovery.slot_cooling("codebuddy",slot("b")))

    def test_no_available_slot_still_cools_the_exhausted_account(self):
        def fake(*args):
            if args[0]=="status":
                return {"agents":[{"installed":True,"effective":"a","slots":[slot("a")]}]}
            raise AssertionError("unexpected rsw call")
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,
                                codebuddy_identity("a"))["action"],"no-available-slot")
        self.assertTrue(quota_recovery.slot_cooling("codebuddy",slot("a")))

    def test_a_target_rebound_after_use_is_deferred(self):
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":
                if any(a[0]=="use" for a in seen):
                    rebound = {"name":"b","expires_at":"2099-01-01T00:00:00Z",
                               "last_used_at":"b","identity":{"uid":"uid-other","username":"b"}}
                    return {"agents":[{"installed":True,"effective":"b","slots":[slot("a"),rebound]}]}
                return {"agents":[status("a")]}
            return {"ok":True}
        result = handle("codebuddy","HTTP 429 account quota exhausted",True,fake,
                        codebuddy_identity("a"))
        self.assertEqual(result["action"],"pending")
        self.assertNotIn("verifiedIdentity",result)
        self.assertEqual(len([a for a in seen if a[0]=="use"]),1)

    def test_unconfigured_authorization_never_switches(self):
        quota_recovery.auth_path("codebuddy").unlink()
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":return {"agents":[status("a")]}
            return {"ok":True}
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,
                                codebuddy_identity("a"))["action"],"no-available-slot")
        self.assertEqual([args for args in seen if args[0]=="use"],[])

    def test_unauthorized_current_or_candidate_never_switches(self):
        seen=[]
        def fake(*args):
            seen.append(args)
            if args[0]=="status":return {"agents":[status("a")]}
            return {"ok":True}
        # Current identity is not frozen, so even an authorized candidate is ignored.
        quota_recovery.authorize("codebuddy",[codebuddy_identity("b")],replace=True)
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,
                                codebuddy_identity("a"))["action"],"no-available-slot")
        # Current identity is frozen but the only candidate is not.
        quota_recovery.authorize("codebuddy",[codebuddy_identity("a")],replace=True)
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,
                                codebuddy_identity("a"))["action"],"no-available-slot")
        self.assertEqual([args for args in seen if args[0]=="use"],[])

    def test_status_is_redacted_and_codebuddy_stamp_follows_the_account(self):
        cb = status_result("codebuddy", status("a"))
        self.assertTrue(cb["effective"])
        self.assertEqual(cb["stamp"],codebuddy_identity("a"))
        self.assertEqual(cb["identity"],codebuddy_identity("a"))
        self.assertNotIn("slots",cb)
        self.assertNotIn("uid-a",json.dumps(cb))
        qoder = status_result("qoder-cn", status("a"))
        self.assertEqual(qoder["stamp"],stamp("qoder-cn","a"))
        self.assertTrue(qoder["effective"])


if __name__=="__main__":unittest.main()
