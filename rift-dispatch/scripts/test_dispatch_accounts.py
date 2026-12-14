import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from dispatch_accounts import handle, stamp
import gift_credits


def slot(name, expires_at="2099-01-01T00:00:00Z"):
    return {"name": name, "expires_at": expires_at, "last_used_at": name,
            "identity": {"uid": "uid-" + name, "username": name}}


def status(effective):
    return {"installed":True, "effective":effective,"slots":[slot(s) for s in ("a","b")]}


def account_fingerprint(name):
    """The gift fingerprint follows the account behind a slot."""
    return gift_credits.identity_fingerprint("qoder-cn", slot(name))


class AccountTests(unittest.TestCase):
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
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,stamp("codebuddy","a"))["action"],"pending")

    def test_old_receipt_cannot_change_the_new_account(self):
        def fake(*args):
            self.assertEqual(args[0],"status")
            return {"agents":[status("b")]}
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,stamp("codebuddy","a"))["action"],"stale-account")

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


if __name__=="__main__":unittest.main()
