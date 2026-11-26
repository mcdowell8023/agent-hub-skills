from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "plan_window.py"
SPEC = importlib.util.spec_from_file_location("plan_window", SCRIPT)
PLAN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PLAN)


def window(used, reset=None):
    return {"usedPercent": used, "resetsAt": reset}


def utc(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


class PlanWindowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "original home"
        self.auth_home = self.root / "auth store"
        self.sqlite_home = self.root / "sqlite only"
        self.bin = self.root / "bin"
        for directory in (self.home, self.auth_home, self.sqlite_home, self.bin):
            directory.mkdir(mode=0o700)
        self.binding = {
            "sqlite_home": str(self.sqlite_home),
            "launch_env": {
                "HOME": str(self.home), "CODEX_HOME": str(self.auth_home),
                "CODEX_SQLITE_HOME": str(self.sqlite_home),
            },
        }
        self.capture = self.root / "transport.jsonl"
        self.fixture = self.root / "response.json"
        self.fake = self.bin / "codex"
        self.fake.write_text(f"#!{sys.executable}\n" + r"""
import json
import os
from pathlib import Path
import sys
import time

capture = Path(__file__).resolve().parents[1] / "transport.jsonl"
fixture = json.loads(capture.with_name("response.json").read_text())
with capture.open("a") as log:
    def record(value):
        print(json.dumps(value), file=log, flush=True)

    record(dict(pid=os.getpid(), args=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd()))
    Path(os.environ["CODEX_SQLITE_HOME"], "synthetic-sqlite").touch()
    for line in sys.stdin:
        request = json.loads(line)
        record(request)
        method = request["method"]
        if method == fixture.get("stall"):
            time.sleep(60)
        if "id" not in request:
            continue
        if method == "initialize":
            reply = {"result": {"userAgent": "synthetic"}}
        elif method == "account/read":
            reply = {"result": fixture["account"]}
        elif method == "account/rateLimits/read":
            print(json.dumps({"method": "account/rateLimits/updated",
                              "params": {"ignored": "synthetic"}}), flush=True)
            reply = fixture["limits"]
        else:
            raise RuntimeError(method)
        print(json.dumps(dict(reply, id=request["id"])), flush=True)
""")
        self.fake.chmod(0o700)
        env = patch.dict(os.environ, {
            "PATH": str(self.bin),
            "HOME": str(self.root),
            "OPENAI_API_KEY": "synthetic-key",
            "CODEX_API_KEY": "synthetic-codex-key",
            "OPENAI_BASE_URL": "https://unrelated.invalid",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.next_reset = int(time.time()) + 3600
        self.account = {"account": {"type": "chatgpt", "planType": "plus"}}

    def lookup(self, limits=None, *, rpc_error=None, stall=None):
        payload = {"error": rpc_error} if rpc_error is not None else {"result": limits}
        self.fixture.write_text(json.dumps({"account": self.account, "limits": payload, "stall": stall}))
        if self.capture.exists():
            self.capture.unlink()
        return PLAN.lookup_plan_window(self.binding)

    def transport(self):
        return [json.loads(line) for line in self.capture.read_text().splitlines()]

    def assert_state(self, result, state, reset=None):
        self.assertEqual(result, {"state": state, "reset_at": reset})

    def test_legacy_snapshot_uses_latest_exhausted_window(self):
        later = self.next_reset + 120
        result = self.lookup({"rateLimits": {
            "primary": window(100, self.next_reset), "secondary": window(101, later),
        }})
        self.assert_state(result, "limited", utc(later))

    def test_mapped_codex_excludes_other_buckets_and_unexhausted_windows(self):
        result = self.lookup({
            "ordinaryUsageAllowed": False,
            "rateLimits": {"limitId": "codex_other", "spendControlReached": True},
            "rateLimitsByLimitId": {
                "codex": {"limitId": "codex", "primary": window(100, self.next_reset),
                          "secondary": window(99, self.next_reset + 200)},
                "codex_other": {"primary": window(100, self.next_reset + 500)},
            },
        })
        self.assert_state(result, "limited", utc(self.next_reset))

    def test_ignores_only_other_bucket_and_ambiguous_legacy_snapshot(self):
        for legacy in ({"limitId": "codex_other"}, {"primary": window(100, self.next_reset)}):
            with self.subTest(legacy=legacy):
                self.assert_state(self.lookup({
                    "rateLimits": legacy,
                    "rateLimitsByLimitId": {"codex_other": {"limitId": "codex_other"}},
                }), "unknown")

    def test_explicit_backend_permission_and_valid_quota_is_available(self):
        self.assert_state(self.lookup({
            "ordinaryUsageAllowed": True,
            "rateLimits": {"limitId": "codex", "primary": window(52)},
        }), "available")

    def test_sparse_or_legacy_under_quota_does_not_confirm_recovery(self):
        for response in (
            {"rateLimits": {"primary": window(0)}},
            {"ordinaryUsageAllowed": True},
            {"ordinaryUsageAllowed": True, "rateLimits": {"primary": None}},
            {"ordinaryUsageAllowed": True, "rateLimits": {"primary": window(True)}},
        ):
            with self.subTest(response=response):
                self.assert_state(self.lookup(response), "unknown")

    def test_definitive_quota_without_future_reset_stays_limited(self):
        for bucket in (
            {"primary": window(100, int(time.time()) - 1)},
            {"secondary": window(100, 10**30)},
            {"rateLimitReachedType": "rate_limit_reached"},
        ):
            with self.subTest(bucket=bucket):
                self.assert_state(self.lookup({"rateLimits": bucket}), "limited")

    def test_workspace_and_spend_limits_are_hard(self):
        blocks = (
            {"spendControlReached": True},
            {"rateLimitReachedType": "workspace_owner_credits_depleted"},
            {"rateLimitReachedType": "workspace_member_credits_depleted"},
            {"rateLimitReachedType": "workspace_member_usage_limit_reached"},
        )
        for block in blocks:
            with self.subTest(block=block):
                self.assert_state(self.lookup({"rateLimits": {
                    **block, "primary": window(100, self.next_reset),
                }}), "hard_limit")

    def test_rpc_errors_are_unknown_except_structured_billing_failures(self):
        self.assert_state(self.lookup(rpc_error={"code": -32603, "message": "internal error"}), "unknown")
        self.assert_state(self.lookup(rpc_error={
            "code": -32603, "data": {"code": "billing_hard_limit_reached"},
        }), "hard_limit")
        self.assert_state(self.lookup(rpc_error={
            "code": -32603, "data": {"status": 402},
        }), "hard_limit")

    def test_only_the_official_legacy_http_status_is_accepted_as_billing_failure(self):
        self.assert_state(self.lookup(rpc_error={
            "code": -32603,
            "message": ("failed to fetch codex rate limits: GET https://chatgpt.com/backend-api/wham/usage "
                        "failed: 402 Payment Required; content-type=; body=synthetic"),
        }), "hard_limit")
        self.assert_state(self.lookup(rpc_error={
            "code": -32603,
            "message": ("failed to fetch codex rate limits: GET https://chatgpt.com/backend-api/wham/usage "
                        "failed: 500 Internal Server Error; content-type=; body=synthetic 402 Payment Required"),
        }), "unknown")

    def test_uses_original_home_without_forwarding_credentials_or_switching_account(self):
        self.assert_state(self.lookup({"rateLimits": {"primary": window(100, self.next_reset)}}),
                          "limited", utc(self.next_reset))
        launch, *requests = self.transport()
        self.assertIn("app-server", launch["args"])
        self.assertIn('chatgpt_base_url="https://chatgpt.com/backend-api/"', launch["args"])
        self.assertEqual(launch["cwd"], str(self.home))
        for key in ("HOME", "CODEX_HOME"):
            self.assertEqual(launch["env"][key], self.binding["launch_env"][key])
        scratch = Path(launch["env"]["CODEX_SQLITE_HOME"])
        self.assertIn(f"sqlite_home={json.dumps(str(scratch), ensure_ascii=False)}", launch["args"])
        self.assertNotEqual(scratch, self.sqlite_home)
        self.assertFalse(scratch.exists())
        self.assertEqual(list(self.sqlite_home.iterdir()), [])
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"):
            self.assertNotIn(key, launch["env"])
        self.assertEqual([req["method"] for req in requests], [
            "initialize", "initialized", "account/read", "account/rateLimits/read",
        ])
        self.assertEqual(requests[2]["params"], {"refreshToken": False})
        self.assertNotIn("params", requests[3])

    def test_default_auth_home_is_independent_of_sqlite_home(self):
        del self.binding["launch_env"]["CODEX_HOME"]
        default_auth = self.home / ".codex"
        default_auth.mkdir(mode=0o700)
        self.assert_state(self.lookup({"rateLimits": {"primary": window(100, self.next_reset)}}),
                          "limited", utc(self.next_reset))
        self.assertEqual(self.transport()[0]["env"]["CODEX_HOME"], str(default_auth))

    def test_unverified_home_cannot_open_transport(self):
        self.binding["launch_env"]["CODEX_HOME"] = "relative"
        self.assert_state(self.lookup({}), "unknown")
        self.assertFalse(self.capture.exists())

    def test_world_writable_auth_home_cannot_open_transport(self):
        self.auth_home.chmod(0o777)
        self.assert_state(self.lookup({}), "unknown")
        self.assertFalse(self.capture.exists())

    def test_auth_home_writable_by_other_group_members_cannot_open_transport(self):
        from types import SimpleNamespace

        group = SimpleNamespace(gr_name="shared", gr_mem=["synthetic-other"])
        self.auth_home.chmod(0o770)
        with patch("grp.getgrgid", return_value=group):
            self.assert_state(self.lookup({"rateLimits": {
                "primary": window(100, self.next_reset),
            }}), "unknown")
        self.assertFalse(self.capture.exists())

    def test_api_key_account_cannot_query_rate_limits(self):
        self.account = {"account": {"type": "apiKey"}}
        self.assert_state(self.lookup({}), "unknown")
        self.assertEqual(self.transport()[-1]["method"], "account/read")

    def test_response_with_conflicting_account_is_unknown(self):
        self.account["workspaceRouting"] = {"chatgptAccountId": "account-original"}
        self.assert_state(self.lookup({
            "accountId": "account-other", "ordinaryUsageAllowed": True,
            "rateLimits": {"primary": window(20)},
        }), "unknown")

    def test_one_deadline_covers_rpc_and_terminates_child(self):
        start = time.monotonic()
        with patch.object(PLAN, "RPC_TIMEOUT", 0.25):
            self.assert_state(self.lookup(stall="account/rateLimits/read"), "unknown")
        self.assertLess(time.monotonic() - start, 2)
        launch = self.transport()[0]
        with self.assertRaises(ProcessLookupError):
            os.kill(launch["pid"], 0)
        self.assertFalse(Path(launch["env"]["CODEX_SQLITE_HOME"]).exists())


if __name__ == "__main__":
    unittest.main()
