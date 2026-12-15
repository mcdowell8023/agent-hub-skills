import unittest
from unittest.mock import patch
import qoder_acp
from qoder_acp import PendingPrompts
from qoder_acp import session_command
from qoder_acp import queued_since
from pathlib import Path
import tempfile
import time

class PromptTests(unittest.TestCase):
    def test_session_command_follows_catalog_and_respects_explicit_arguments(self):
        from types import SimpleNamespace
        catalog = SimpleNamespace(families={"qoder-cn":"qoder","codebuddy":"cb"},
                                  providers={"qoder":{"sessionDefault":"default-flash"},"cb":{}},
                                  models={"default-flash":{"cliName":"Flash renamed","provider":"qoder"}})
        prefix = ["qoderclicn","--acp"]
        with patch("qoder_acp.gift_credits.is_retired", return_value=False), \
                patch("qoder_acp.gift_credits.is_enabled", return_value=True):
            self.assertEqual(session_command("qoder-cn", prefix, catalog), prefix+["--model","Flash renamed"])
            for override in (["-m","explicit"],["--model","explicit"],["--model=explicit"],
                             ["-m","MiniMax-M3.1-Flash"],["--model","Qwen3.8-Flash"]):
                self.assertEqual(session_command("qoder-cn",prefix+override,catalog),prefix+override)
            self.assertEqual(session_command("codebuddy",["codebuddy","--acp"],catalog),["codebuddy","--acp"])
        # 退役后不再给后续会话注入赠额默认型号，显式指定仍然保留
        with patch("qoder_acp.gift_credits.is_retired", return_value=True), \
                patch("qoder_acp.gift_credits.is_enabled", return_value=False):
            self.assertEqual(session_command("qoder-cn", prefix, catalog), prefix)
            self.assertEqual(session_command("qoder-cn", prefix + ["-m", "explicit"], catalog),
                             prefix + ["-m", "explicit"])
    def test_queue_signal_belongs_to_our_process_and_current_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for pid in (11,111):
                d=root/("run-p"+str(pid));d.mkdir()
                (d/"qodercli.log").write_text("2026-12-12T01:02:03+00:00 INFO operation=inference.queue.getStatus\n")
            self.assertTrue(queued_since(root,{11},0))
            self.assertFalse(queued_since(root,{1},0))
            self.assertFalse(queued_since(root,{11},time.time()+99999999))

    def test_reports_empty_success_while_preserving_actual_text(self):
        state = PendingPrompts()
        p = {"id": 1, "method": "session/prompt", "params": {"sessionId": "s"}}
        state.client(p, 0)
        self.assertEqual(len(state.tick(30)),1)
        self.assertEqual(state.tick(90),[])
        end = {"id":1,"result":{"stopReason":"end_turn"}}
        events = state.server(end)
        self.assertIn("error",events[-1])
        self.assertIn("空",events[0]["params"]["update"]["content"]["text"])
        state.client(p,100)
        update = {"method":"session/update","params":{"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"OK"}}}}
        self.assertEqual(state.server(update),[update])
        self.assertEqual(state.server(end),[end])

    def test_no_replay_or_false_error_for_cancel(self):
        state = PendingPrompts()
        state.client({"id":2,"method":"session/prompt","params":{"sessionId":"s"}},0)
        state.client({"method":"session/cancel","params":{"sessionId":"s"}},1)
        end={"id":2,"result":{"stopReason":"cancelled"}}
        self.assertEqual(state.tick(90),[])
        self.assertEqual(state.server(end),[end])

    def test_acp_error_observes_attributable_balance_exhaustion(self):
        with patch("qoder_acp.gift_credits.observe") as observe:
            state = PendingPrompts(stamp="abcd1234abcd1234")
            state.client({"id": 1, "method": "session/prompt", "params": {"sessionId": "s"}}, 0)
            error = {"id": 1, "error": {"message": "gift credits exhausted"}}
            state.server(error)
            observe.assert_called_once_with('{"message": "gift credits exhausted"}', "acp", "abcd1234abcd1234")

    def test_queue_error_survives(self):
        state=PendingPrompts()
        state.client({"id":1,"method":"session/prompt","params":{"sessionId":"s"}},0)
        err={"id":1,"error":{"code":-32603,"message":"RESOURCE_LIMIT isQueued retryAfterSeconds=60"}}
        items=state.server(err)
        self.assertIn("排队",items[0]["params"]["update"]["content"]["text"])
        self.assertEqual(items[-1],err)


class GiftSessionTests(unittest.TestCase):
    """A retired gift path stops new work and never widens the authorization."""

    def test_start_refuses_before_the_process_is_spawned(self):
        with patch("qoder_acp.gift_credits.is_retired", return_value=True), \
                patch("qoder_acp.subprocess.Popen") as popen, \
                patch("qoder_acp.account_action") as account:
            code = qoder_acp.main(["qoder-cn", "--", "qoderclicn", "--acp"])
        popen.assert_not_called()
        account.assert_not_called()
        self.assertNotEqual(code, 0)

    def test_new_prompt_after_retirement_is_refused_and_keeps_in_flight(self):
        state = PendingPrompts()
        state.client({"id": 1, "method": "session/prompt", "params": {"sessionId": "s"}}, 0)
        with patch("qoder_acp.gift_credits.is_retired", return_value=True):
            events, forward = state.client({"id": 2, "method": "session/prompt",
                                             "params": {"sessionId": "s"}}, 1)
        self.assertFalse(forward)
        self.assertEqual(events[0]["id"], 2)
        self.assertIn("error", events[0])
        self.assertIn("赠额", events[0]["error"]["message"])
        self.assertEqual(len(state.requests), 1)

    def test_prompt_is_forwarded_while_the_gift_path_is_alive(self):
        state = PendingPrompts()
        with patch("qoder_acp.gift_credits.is_retired", return_value=False):
            events, forward = state.client({"id": 3, "method": "session/prompt",
                                             "params": {"sessionId": "s"}}, 0)
        self.assertTrue(forward)
        self.assertEqual(events, [])
        self.assertEqual(len(state.requests), 1)

    def test_other_provider_errors_do_not_write_the_gift_state(self):
        with patch("qoder_acp.gift_credits.observe") as observe:
            state = PendingPrompts(provider="codebuddy")
            state.client({"id": 1, "method": "session/prompt", "params": {"sessionId": "s"}}, 0)
            state.server({"id": 1, "error": {"message": "gift credits exhausted"}})
        observe.assert_not_called()

    def test_codebuddy_limit_handler_stamps_the_account_identity(self):
        account = {"effective": True, "stamp": "name-derived", "identity": "a" * 16}
        with patch("qoder_acp.account_action") as action:
            action.return_value = {"action": "switched"}
            self.assertEqual(qoder_acp.limit_handler("codebuddy", account, "429 quota"), "switched")
        self.assertEqual(action.call_args.args[1], ["--apply", "--stamp", "a" * 16])

    def test_codebuddy_limit_handler_requires_an_identity(self):
        account = {"effective": True, "stamp": "name-derived"}
        with patch("qoder_acp.account_action") as action:
            self.assertEqual(qoder_acp.limit_handler("codebuddy", account, "429 quota"),
                             "no-active-account")
        action.assert_not_called()

    def test_switch_stops_once_the_gift_path_is_retired(self):
        account = {"effective": True, "stamp": "a" * 16}
        with patch("qoder_acp.gift_credits.is_retired", return_value=True), \
                patch("qoder_acp.account_action") as action:
            self.assertEqual(qoder_acp.limit_handler("qoder-cn", account, "429"), "gift-retired")
        action.assert_not_called()

    def test_the_launch_attribution_uses_the_account_fingerprint(self):
        with patch("qoder_acp.gift_credits.current_slot_fingerprint", return_value="b" * 16):
            self.assertEqual(qoder_acp.gift_launch_stamp("qoder-cn"), "b" * 16)
            self.assertIsNone(qoder_acp.gift_launch_stamp("codebuddy"))

    def test_an_unidentified_slot_leaves_the_attribution_empty(self):
        with patch("qoder_acp.gift_credits.current_slot_fingerprint", return_value=None):
            self.assertIsNone(qoder_acp.gift_launch_stamp("qoder-cn"))
        state = PendingPrompts(stamp=None)
        state.client({"id": 1, "method": "session/prompt", "params": {"sessionId": "s"}}, 0)
        with patch("qoder_acp.gift_credits.observe") as observe:
            state.server({"id": 1, "error": {"message": "gift credits exhausted"}})
        observe.assert_called_once_with('{"message": "gift credits exhausted"}', "acp", None)

    def test_codebuddy_acp_quota_error_switches_once_without_replaying_business(self):
        seen=[]
        state = PendingPrompts(provider="codebuddy",
                               recover=lambda message: seen.append(message) or "switched")
        state.client({"id":1,"method":"session/prompt","params":{"sessionId":"s"}},0)
        error = {"id":1,"error":{"code":6004,"message":"429 您的使用量已超出配额限制",
                                 "data":{"category":"quota"}}}
        events = state.server(error)
        self.assertEqual(len(seen),1)
        self.assertIn("6004",seen[0])
        self.assertIn("配额",seen[0])          # ensure_ascii=False keeps the diagnostic readable
        self.assertIn("category",seen[0])      # nested data is part of the classification
        self.assertEqual(events[-1],error)     # no business replay

    def test_qoder_never_honors_the_codebuddy_specific_code(self):
        seen=[]
        state = PendingPrompts(provider="qoder-cn",
                               recover=lambda message: seen.append(message) or "switched")
        state.client({"id":1,"method":"session/prompt","params":{"sessionId":"s"}},0)
        error = {"id":1,"error":{"code":6004,"message":"429 您的使用量已超出配额限制",
                                 "data":{"category":"quota"}}}
        with patch("qoder_acp.gift_credits.observe") as observe:
            state.server(error)
        observe.assert_called_once()
        self.assertEqual(seen,[])

    def test_session_default_is_only_pinned_for_an_authorized_gift_path(self):
        from types import SimpleNamespace
        catalog = SimpleNamespace(families={"qoder-cn": "qoder"},
                                  providers={"qoder": {"sessionDefault": "default-flash"}},
                                  models={"default-flash": {"cliName": "Flash renamed", "provider": "qoder"}})
        prefix = ["qoderclicn", "--acp"]
        with patch("qoder_acp.gift_credits.is_retired", return_value=False), \
                patch("qoder_acp.gift_credits.is_enabled", return_value=True):
            self.assertEqual(qoder_acp.session_command("qoder-cn", prefix, catalog),
                             prefix + ["--model", "Flash renamed"])
        with patch("qoder_acp.gift_credits.is_retired", return_value=False), \
                patch("qoder_acp.gift_credits.is_enabled", return_value=False):
            self.assertEqual(qoder_acp.session_command("qoder-cn", prefix, catalog), prefix)


if __name__=="__main__":unittest.main()
