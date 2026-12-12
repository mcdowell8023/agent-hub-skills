import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from dispatch_accounts import handle, stamp


def status(effective):
    return {"installed":True, "effective":effective,"slots":[
        {"name":s,"expires_at":"2099-01-01T00:00:00Z","last_used_at":s}
        for s in ("a","b")]}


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
        self.assertEqual(handle("qoder-cn","HTTP 429 account quota exhausted",True,fake,stamp("qoder-cn","a"))["action"],"switched")
        self.assertEqual(seen[1],("use","qoder-cn","b","--json"))

    def test_deferred_or_ineffective_switch_is_not_success(self):
        def fake(*args):
            return {"agents":[status("a")]} if args[0]=="status" else {}
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,stamp("codebuddy","a"))["action"],"pending")

    def test_old_receipt_cannot_change_the_new_account(self):
        def fake(*args):
            self.assertEqual(args[0],"status")
            return {"agents":[status("b")]}
        self.assertEqual(handle("codebuddy","HTTP 429 account quota exhausted",True,fake,stamp("codebuddy","a"))["action"],"stale-account")

if __name__=="__main__":unittest.main()
