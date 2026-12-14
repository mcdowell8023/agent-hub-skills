import json
import os
import subprocess
import sys
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import dispatch_control as ctl
from dispatch_probes import decode_answer, ProbeFailure


class DispatchTests(unittest.TestCase):
    def test_catalog_rate_formats_seen_on_real_paseo_hosts(self):
        for description, valid in (
            ("x0.00 credits", True), ("GLM · 0.00x Credit", True),
            ("x0.03 credits", False), ("GLM · 0.10x Credit", False),
            ("old x0.00 credits; now 0.1x Credit", False),
            ("x1.00 credits", False), ("x0.00000000001 credits", False),
        ):
            with self.subTest(description=description):
                row = {"modelId":"fixture","name":"Fixture","description":description}
                self.assertEqual(bool(ctl.free_models([row])),valid)

    def test_roles(self):
        self.assertTrue(ctl.options("child","read",None)["notifyOnFinish"])
        self.assertFalse(ctl.options("report","development",None)["notifyOnFinish"])
        self.assertFalse(ctl.options("peer","read",None)["notifyOnFinish"])
        self.assertEqual(ctl.options("child","read",None)["settings"]["thinkingOptionId"],ctl.CATALOG.tasks["read"]["thinking"])
        self.assertTrue(ctl.options("child","fix",None)["previewOnly"])
        self.assertEqual(ctl.options("child","development",None)["settings"]["thinkingOptionId"],"medium")
        self.assertEqual(ctl.options("child","read","high")["settings"]["thinkingOptionId"],"high")

    def test_existing_agent_notification_uses_real_parent_and_subscriptions(self):
        a="11111111-1111-4111-8111-111111111111"
        b="22222222-2222-4222-8222-222222222222"
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            folder=root/"agents"/"workspace"
            folder.mkdir(parents=True)
            agent=folder/(b+".json")
            agent.write_text(json.dumps({"id":b,"labels":{}}))
            self.assertFalse(ctl.follow_existing(root,a,b,False))
            agent.write_text(json.dumps({"id":b,"labels":{"paseo.parent-agent-id":a}}))
            self.assertFalse(ctl.follow_existing(root,a,b,False))              # explicit intent required
            self.assertTrue(ctl.follow_existing(root,a,b,False,True))
            self.assertFalse(ctl.follow_existing(root,a,b,True,True))
            (root/"finish-subscriptions.json").write_text(json.dumps([{"childAgentId":a,"callerAgentId":b}]))
            self.assertFalse(ctl.follow_existing(root,a,b,False,True))

    def test_free_catalog_requires_current_explicit_zero(self):
        def row(mid, desc):
            return {"modelId":mid,"name":mid,"description":desc}
        rows=[row("paid","0.10x Credit"),row("free","Reasoning · 0.00x Credit"),
              row("u","unknown"),row("tier","10x Credit"),row("z","0x Credit until yesterday; now 1x Credit")]
        self.assertEqual([x["modelId"] for x in ctl.free_models(rows)],["free"])

    def test_strict_free_pool_never_contains_gift_models(self):
        catalog = [{"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "0x Credit"}]
        with patch.object(ctl, "qoder_models", return_value=catalog), patch.object(ctl, "answer") as answer:
            self.assertEqual(ctl.pool("qoder-cn")["reason"], "no-zero-rate-model")
            self.assertFalse(ctl.pool("qoder-cn", "gfmodel")["eligible"])
            answer.assert_not_called()
        self.assertEqual(ctl.free_keys("qoder-cn"), [])
        self.assertNotIn("qoder-glm", ctl.CATALOG.free)

    def test_gift_pool_prefers_glm_flash_without_claiming_zero_credits(self):
        catalog = [
            {"modelId": "other", "name": "Other", "description": "赠额"},
            {"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "赠额"},
        ]
        with patch.object(ctl, "qoder_models", return_value=catalog), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value="a" * 16), \
                patch.object(ctl, "answer", side_effect=lambda provider, name, nonce:
                             {"result": nonce, "total_credits": 7, "modelUsage": {name: {}}}) as answer:
            self.assertEqual(ctl.gift_pool("qoder-cn")["model"], "gfmodel")
            self.assertEqual(answer.call_args.args[1], "GLM-5.3-Flash")
            self.assertFalse(ctl.gift_pool("qoder-cn", "other")["eligible"])

    def test_gift_receipt_accepts_positive_credits_but_rejects_cash(self):
        data = {"result": "RIFT_OK", "total_credits": 7, "modelUsage": {"GLM-5.3-Flash": {}}}
        self.assertTrue(ctl.gift_probe_result(data, "qoder-acp", "RIFT_OK", {"GLM-5.3-Flash"}))
        self.assertFalse(ctl.probe_result(data, "qoder-acp", "RIFT_OK", {"GLM-5.3-Flash"}))
        self.assertFalse(ctl.gift_probe_result(dict(data, total_cost_usd=1), "qoder-acp", "RIFT_OK", {"GLM-5.3-Flash"}))
        self.assertFalse(ctl.gift_probe_result(dict(data, is_error=True), "qoder-acp", "RIFT_OK", {"GLM-5.3-Flash"}))
        self.assertFalse(ctl.gift_probe_result(data, "qoder-acp", "RIFT_OK", {"other"}))
        self.assertFalse(ctl.gift_probe_result(data, "codebuddy", "RIFT_OK", {"GLM-5.3-Flash"}))

    def test_gift_probe_failure_observes_exhaustion_signal(self):
        with patch.object(ctl, "answer", side_effect=ProbeFailure("gift credits exhausted")), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value="a" * 16), \
                patch.object(ctl.gift_credits, "observe") as observe:
            result = ctl.gift_run_probe("qoder-glm")
            self.assertFalse(result["eligible"])
            self.assertEqual(result["creditSource"], "gift")
            self.assertEqual(observe.call_args.args[1], "probe")

    def test_answer_gate(self):
        self.assertTrue(ctl.probe_result({"result":"RIFT_OK","total_credits":0,"modelUsage":{"m":{}}},"qoder-acp","RIFT_OK",{"m"}))
        self.assertFalse(ctl.probe_result({"result":"RIFT_OK"},"qoder-acp","RIFT_OK",{"m"}))
        self.assertFalse(ctl.probe_result({"result":"RIFT_OK","total_credits":0.1},"qoder-acp","RIFT_OK",{"m"}))
        self.assertFalse(ctl.probe_result({"is_error":True,"result":"RIFT_OK","total_credits":0,"modelUsage":{"m":{}}},"qoder-acp","RIFT_OK",{"m"}))
        self.assertFalse(ctl.probe_result([{"type":"result","subtype":"success","result":"","rawUsage":{"credit":0}}],"codebuddy","RIFT_OK",{"m"}))
        self.assertFalse(ctl.probe_result({"type":"result","result":"RIFT_OK","rawUsage":{"credit":False}},"codebuddy","RIFT_OK",{"m"}))
        self.assertTrue(ctl.probe_result([{"type":"result","subtype":"success","result":"RIFT_OK","rawUsage":{"credit":0}}],"codebuddy","RIFT_OK",{"m"}))

    def test_recovery(self):
        self.assertEqual(ctl.recovery('403 RESOURCE_LIMIT isQueued=true retryAfterSeconds=60'),"backoff")
        self.assertEqual(ctl.recovery("HTTP 429 Too many requests"),"backoff")
        self.assertEqual(ctl.recovery("HTTP 429 account quota exhausted"),"account-quota")
        self.assertEqual(ctl.recovery("HTTP 429 organization quota exhausted"),"backoff")
        self.assertEqual(ctl.recovery("HTTP 429 account quota exhausted; retry-after: 60"),"backoff")
        self.assertEqual(ctl.recovery("used 4290 tokens"),"diagnose")
        self.assertEqual(ctl.recovery(""),"diagnose")

    def test_success_receipt_and_assistant_credit_can_be_separate(self):
        data=[{"type":"assistant","message":{"rawUsage":{"credit":0}}},
              {"type":"result","subtype":"success","result":"RIFT_OK","total_cost_usd":0}]
        self.assertTrue(ctl.probe_result(data,"codebuddy","RIFT_OK",{"m"}))
        data.insert(0,{"type":"assistant","message":{"rawUsage":{"credit":1}}})
        self.assertFalse(ctl.probe_result(data,"codebuddy","RIFT_OK",{"m"}))

    def test_codebuddy_current_cli(self):
        data=[{"type":"assistant","providerData":{"rawUsage":{"credit":0}}},
              {"type":"result","subtype":"success","result":"RIFT_OK","total_cost_usd":0}]
        self.assertTrue(ctl.probe_result(data,"codebuddy","RIFT_OK",{"m"}))

    def test_free_receipts_cache_by_account_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[]
            def check():
                calls.append(1)
                return {"eligible":True,"model":"m"}
            for tag in ("first","first","second"):
                self.assertTrue(ctl.cached_check(Path(tmp),"codebuddy",None,tag,check,100)["eligible"])
            self.assertEqual(len(calls),2)
            ctl.cached_check(Path(tmp),"codebuddy",None,"first",check,900)
            self.assertEqual(len(calls),3)

    def test_cli_limit_returned_only_on_stderr_with_success_exit(self):
        with self.assertRaises(ProbeFailure) as ctx:
            decode_answer(0,b"", "429 您的使用量已超出频率限制，将在 2026-12-13 00:13:05 UTC+8 重置".encode())
        self.assertEqual(ctl.recovery(ctx.exception.diagnostic),"backoff")


class GiftAdmissionTests(unittest.TestCase):
    """A gift probe only runs for an authorized slot, on the catalogued model."""

    STAMP = "a1b2c3d4e5f60718"
    LIVE = [{"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "赠额"}]

    @staticmethod
    def _reply(probe, model, nonce):
        return {"result": nonce, "total_credits": 3, "modelUsage": {"GLM-5.3-Flash": {}}}

    def test_receipt_requires_disclosed_finite_non_negative_credits(self):
        base = {"result": "RIFT_OK", "modelUsage": {"GLM-5.3-Flash": {}}}
        names = {"GLM-5.3-Flash"}
        self.assertFalse(ctl.gift_probe_result(base, "qoder-acp", "RIFT_OK", names))
        self.assertTrue(ctl.gift_probe_result(dict(base, total_credits=7), "qoder-acp", "RIFT_OK", names))
        self.assertTrue(ctl.gift_probe_result(dict(base, total_credits=0), "qoder-acp", "RIFT_OK", names))
        self.assertFalse(ctl.gift_probe_result(dict(base, total_credits=-1), "qoder-acp", "RIFT_OK", names))
        self.assertFalse(ctl.gift_probe_result(dict(base, total_credits=float("inf")), "qoder-acp", "RIFT_OK", names))
        self.assertFalse(ctl.gift_probe_result(dict(base, total_credits=float("nan")), "qoder-acp", "RIFT_OK", names))
        self.assertFalse(ctl.gift_probe_result(dict(base, total_credits=7, total_cost_usd=0.5),
                                               "qoder-acp", "RIFT_OK", names))

    def test_unauthorized_or_exhausted_slot_is_never_probed(self):
        with patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=False), \
                patch.object(ctl, "answer") as answer:
            result = ctl.gift_run_probe("qoder-glm")
        answer.assert_not_called()
        self.assertEqual(result["reason"], "gift-slot-not-authorized")

    def test_verified_gift_checks_the_live_cli_model_with_one_request(self):
        for catalog, allowed in ((self.LIVE, True),
                                  ([{"modelId": "qmodel_38max", "name": "Qwen3.8-Max"}], False)):
            with self.subTest(catalog=catalog), \
                    patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                    patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                    patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                    patch.object(ctl, "qoder_models", return_value=catalog), \
                    patch.object(ctl, "answer", side_effect=self._reply) as answer:
                with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                    result = ctl.verified_gift("qoder-cn", "gfmodel")
                self.assertEqual(result["eligible"], allowed)
                self.assertEqual(answer.call_count, 1 if allowed else 0)
                if not allowed:
                    self.assertEqual(result["reason"], "gift-model-not-offered")

    def test_probe_reuse_is_short_and_keyed_by_launch_slot_and_model(self):
        calls = []
        def reply(probe, model, nonce):
            calls.append(model)
            return self._reply(probe, model, nonce)
        with patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl, "qoder_models", return_value=self.LIVE), \
                patch.object(ctl, "answer", side_effect=reply):
            with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                first = ctl.verified_gift("qoder-cn", "gfmodel")
                second = ctl.verified_gift("qoder-cn", "gfmodel")
        self.assertTrue(first["eligible"])
        self.assertTrue(second["eligible"])
        self.assertTrue(second.get("cached"))
        self.assertEqual(calls, ["GLM-5.3-Flash"])

    def test_a_new_launch_slot_does_not_reuse_the_old_receipt(self):
        calls = []
        def reply(probe, model, nonce):
            calls.append(model)
            return self._reply(probe, model, nonce)
        with patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl, "qoder_models", return_value=self.LIVE), \
                patch.object(ctl, "answer", side_effect=reply):
            with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                for stamp in (self.STAMP, "b" * 16):
                    with patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=stamp):
                        ctl.verified_gift("qoder-cn", "gfmodel")
        self.assertEqual(len(calls), 2)

    def test_retirement_outranks_a_cached_receipt(self):
        calls = []
        def reply(probe, model, nonce):
            calls.append(model)
            return self._reply(probe, model, nonce)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl, "qoder_models", return_value=self.LIVE), \
                patch.object(ctl, "answer", side_effect=reply):
            self.assertTrue(ctl.verified_gift("qoder-cn", "gfmodel")["eligible"])
            self.assertEqual(len(calls), 1)
            with patch.object(ctl.gift_credits, "is_retired", return_value=True):
                result = ctl.verified_gift("qoder-cn", "gfmodel")
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "qoder-gift-credits-exhausted")
        self.assertEqual(len(calls), 1)

    def test_probe_does_not_widen_the_frozen_authorization(self):
        import gift_credits
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            gift_credits.enable("existing gift credits", "user-authorized", None, user_approved=True,
                                slots=["c" * 16])
            with patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                    patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                    patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                    patch.object(ctl, "qoder_models", return_value=self.LIVE), \
                    patch.object(ctl, "answer", side_effect=self._reply):
                ctl.verified_gift("qoder-cn", "gfmodel")
            self.assertEqual(gift_credits.authorized_slots(), ["c" * 16])

    def test_concurrent_routes_probe_the_gift_slot_once(self):
        import threading
        import time
        calls = []
        def reply(probe, model, nonce):
            calls.append(model)
            time.sleep(0.01)
            return self._reply(probe, model, nonce)
        results = []
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl, "qoder_models", return_value=self.LIVE), \
                patch.object(ctl, "answer", side_effect=reply):
            def run():
                results.append(ctl.verified_gift("qoder-cn", "gfmodel"))
            threads = [threading.Thread(target=run) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(row["eligible"] for row in results))


class DecisionFileAndDelegationTests(unittest.TestCase):
    """A landed decision must be checkable directly; follow-up needs explicit intent."""

    A = "11111111-1111-4111-8111-111111111111"
    B = "22222222-2222-4222-8222-222222222222"

    def test_landed_decision_has_action_settings_and_is_directly_checkable(self):
        result = {"action": "create-child", "provider": "codex/gpt-6-luna",
                  "settings": {"modeId": "full-access", "thinkingOptionId": "medium"},
                  "tier": None, "scope": "workspace", "labels": {"rift.decision": "placeholder"}}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            did = ctl.record_decision(result, "read", {"status": "selected", "probes": 0})
            files = list((Path(tmp) / "rift-dispatch" / "decisions").glob("*/*.json"))
            self.assertEqual(len(files), 1)
            row = json.loads(files[0].read_text())
        self.assertEqual(row["decisionId"], did)
        self.assertEqual(row["action"], "create-child")
        self.assertEqual(row["channel"], "create-child")
        self.assertEqual(row["provider"], "codex/gpt-6-luna")
        self.assertEqual(row["settings"], result["settings"])
        self.assertEqual(row["labels"], result["labels"])
        from workflow_route import child_state
        state = child_state(row, {"Status": "running", "PendingPermissions": [],
                                  "Provider": "codex", "Model": "gpt-6-luna",
                                  "Mode": "full-access", "Thinking": "medium"})
        self.assertEqual(state["action"], "running")

    def test_existing_requires_explicit_parent_delegation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "agents" / "workspace"
            folder.mkdir(parents=True)
            (folder / (self.A + ".json")).write_text(json.dumps({"id": self.A, "labels": {}}))
            (folder / (self.B + ".json")).write_text(
                json.dumps({"id": self.B, "labels": {"paseo.parent-agent-id": self.A}}))
            self.assertFalse(ctl.follow_existing(root, self.A, self.B, False))        # default false
            self.assertTrue(ctl.follow_existing(root, self.A, self.B, False, True))   # explicit parent->child
            self.assertFalse(ctl.follow_existing(root, self.B, self.A, False, True))  # reverse false
            self.assertFalse(ctl.follow_existing(root, self.A, self.B, True, True))   # cross-machine false
            (root / "finish-subscriptions.json").write_text(
                json.dumps([{"callerAgentId": self.A, "childAgentId": self.B}]))
            self.assertFalse(ctl.follow_existing(root, self.A, self.B, False, True))  # in-flight false

    def test_existing_cli_flag_wires_delegation_intent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "agents" / "workspace"
            folder.mkdir(parents=True)
            (folder / (self.B + ".json")).write_text(
                json.dumps({"id": self.B, "labels": {"paseo.parent-agent-id": self.A}}))
            env = dict(os.environ, PASEO_AGENT_ID=self.A, PASEO_HOME=temp)
            cmd = [sys.executable, str(Path(ctl.__file__)), "existing", "--target", self.B]
            plain = subprocess.run(cmd, capture_output=True, text=True, env=env)
            self.assertFalse(json.loads(plain.stdout)["notifyOnFinish"])
            explicit = subprocess.run(cmd + ["--delegate"], capture_output=True, text=True, env=env)
            self.assertTrue(json.loads(explicit.stdout)["notifyOnFinish"])


if __name__=="__main__":unittest.main()


class CooldownTests(unittest.TestCase):
    """TTL counts from probe completion; queue and timeout cool down >= 300s."""

    STAMP = "a1b2c3d4e5f60718"

    @staticmethod
    def _clock(times):
        remaining = iter(times)
        return lambda: next(remaining)

    def test_cached_check_ttl_counts_from_probe_completion(self):
        calls = []
        def check():
            calls.append(1)
            return {"eligible": True, "model": "m"}
        with tempfile.TemporaryDirectory() as tmp:
            ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, self._clock([100.0, 145.0]))
            ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, 444)
            self.assertEqual(len(calls), 1)
            ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, 446)
        self.assertEqual(len(calls), 2)

    def test_queued_and_timed_out_probes_cool_down_at_least_300_seconds(self):
        for reason in ("model-queued", "probe-timeout"):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                calls = []
                def check():
                    calls.append(1)
                    return {"eligible": False, "reason": reason}
                result = ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check,
                                          self._clock([100.0, 145.0]))
                self.assertEqual(result["cooldownSeconds"], 300)
                ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, 400)
                self.assertEqual(len(calls), 1)
                self.assertTrue(ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, 444).get("cached"))
                ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, 446)
                self.assertEqual(len(calls), 2)

    def test_transient_probe_errors_cool_down_briefly(self):
        calls = []
        def check():
            calls.append(1)
            return {"eligible": False, "reason": "OSError"}
        with tempfile.TemporaryDirectory() as tmp:
            result = ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check,
                                      self._clock([100.0, 145.0]))
            self.assertEqual(result["cooldownSeconds"], 60)
            ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, 200)
            self.assertEqual(len(calls), 1)
            ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, 206)
        self.assertEqual(len(calls), 2)

    def test_eligible_results_carry_no_failure_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = ctl.cached_check(Path(tmp), "codebuddy", None, "tag",
                                      lambda: {"eligible": True, "model": "m"}, 100.0)
        self.assertNotIn("cooldownSeconds", result)

    def test_gift_queue_and_timeout_cool_down_at_least_300_seconds(self):
        for reason in ("model-queued", "probe-timeout"):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(ctl.gift_credits, "is_retired", return_value=False):
                calls = []
                def check():
                    calls.append(1)
                    return {"eligible": False, "reason": reason, "creditSource": "gift"}
                result = ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check,
                                         self._clock([100.0, 145.0]))
                self.assertEqual(result["cooldownSeconds"], 300)
                ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check, 400)
                self.assertEqual(len(calls), 1)
                ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check, 500)
                self.assertEqual(len(calls), 2)

    def test_gift_transient_errors_cool_down_briefly(self):
        calls = []
        def check():
            calls.append(1)
            return {"eligible": False, "reason": "backoff", "creditSource": "gift"}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(ctl.gift_credits, "is_retired", return_value=False):
            result = ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check,
                                     self._clock([100.0, 145.0]))
            self.assertEqual(result["cooldownSeconds"], 30)
            ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check, 170)
            self.assertEqual(len(calls), 1)
            ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check, 176)
        self.assertEqual(len(calls), 2)

    def test_gift_honors_a_longer_server_reset(self):
        calls = []
        def check():
            calls.append(1)
            return {"eligible": False, "reason": "account-quota",
                    "provider_reset": "2026-12-20 00:00:00 UTC+8"}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(ctl.gift_credits, "is_retired", return_value=False):
            ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check,
                            self._clock([100.0, 145.0]))
            ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check, 5000)
            self.assertEqual(len(calls), 1)

    def test_gift_probe_reasons_distinguish_queue_timeout_and_quota(self):
        cases = [
            (ProbeFailure("RESOURCE_LIMIT isQueued=true retryAfterSeconds=60"), "model-queued"),
            (subprocess.TimeoutExpired("cli", 45), "probe-timeout"),
            (ProbeFailure("HTTP 429 account quota exhausted"), "account-quota"),
            (OSError("disk gone"), "OSError"),
        ]
        for exc, expected in cases:
            with self.subTest(expected=expected), \
                    patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                    patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                    patch.object(ctl.gift_credits, "observe") as observe, \
                    patch.object(ctl, "answer", side_effect=exc):
                result = ctl.gift_run_probe("qoder-glm")
            self.assertEqual(result["reason"], expected)
            self.assertFalse(result["eligible"])
            # Only a provider diagnostic is observed; local timeouts and OS errors are not.
            (self.assertEqual if isinstance(exc, ProbeFailure) else self.assertNotEqual)(
                observe.call_count, 1)

    def test_queue_is_never_a_gift_balance_exhaustion(self):
        self.assertFalse(ctl.gift_credits.explicit_balance_exhaustion(
            "RESOURCE_LIMIT isQueued=true retryAfterSeconds=60"))

    def test_concurrent_cached_checks_probe_once(self):
        import threading
        calls = []
        release = threading.Event()
        def check():
            calls.append(1)
            release.wait(2)
            return {"eligible": True, "model": "m"}
        with tempfile.TemporaryDirectory() as tmp:
            results = []
            def run():
                results.append(ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check))
            threads = [threading.Thread(target=run) for _ in range(4)]
            for thread in threads:
                thread.start()
            release.set()
            for thread in threads:
                thread.join()
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(row["eligible"] for row in results))


class QueueCooldownTests(unittest.TestCase):
    """Queue cooldown honors retryAfterSeconds; not-queued errors stay short."""

    STAMP = "a1b2c3d4e5f60718"

    @staticmethod
    def _clock(times):
        remaining = iter(times)
        return lambda: next(remaining)

    def _queued_attempt(self, diagnostic):
        with patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl.gift_credits, "observe"), \
                patch.object(ctl, "answer", side_effect=ProbeFailure(diagnostic)):
            return ctl.gift_run_probe("qoder-glm")

    def test_queue_with_retry_after_cools_down_at_least_that_long(self):
        attempt = self._queued_attempt('{"isQueued": true, "retryAfterSeconds": 450}')
        self.assertEqual(attempt["reason"], "model-queued")
        self.assertEqual(attempt["retry_after"], 450)
        calls = []
        def check():
            calls.append(1)
            return attempt
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(ctl.gift_credits, "is_retired", return_value=False):
            result = ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check,
                                     self._clock([100.0, 145.0]))
            self.assertEqual(result["cooldownSeconds"], 450)
            ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check, 594)
            self.assertEqual(len(calls), 1)
            self.assertTrue(ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check, 594).get("cached"))
            ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, check, 596)
            self.assertEqual(len(calls), 2)

    def test_free_queue_with_retry_after_cools_down_at_least_that_long(self):
        calls = []
        def check():
            calls.append(1)
            return {"eligible": False, "reason": "model-queued", "retry_after": 450}
        with tempfile.TemporaryDirectory() as tmp:
            result = ctl.cached_check(Path(tmp), "qoder-cn", "gfmodel", "tag", check,
                                      self._clock([100.0, 145.0]))
            self.assertEqual(result["cooldownSeconds"], 450)
            ctl.cached_check(Path(tmp), "qoder-cn", "gfmodel", "tag", check, 594)
            self.assertEqual(len(calls), 1)
            ctl.cached_check(Path(tmp), "qoder-cn", "gfmodel", "tag", check, 596)
        self.assertEqual(len(calls), 2)

    def test_not_queued_server_error_only_short_cache(self):
        attempt = self._queued_attempt('{"isQueued": false, "code": 500}')
        self.assertEqual(attempt["reason"], "diagnose")
        self.assertNotIn("retry_after", attempt)
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(ctl.gift_credits, "is_retired", return_value=False):
            result = ctl.gift_cached(Path(tmp), "qoder-glm", self.STAMP, lambda: attempt,
                                     self._clock([100.0, 145.0]))
            self.assertEqual(result["cooldownSeconds"], 30)

    def test_cached_hit_reports_remaining_seconds(self):
        calls = []
        def check():
            calls.append(1)
            return {"eligible": True, "model": "m"}
        with tempfile.TemporaryDirectory() as tmp:
            ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check,
                             self._clock([100.0, 145.0]))
            hit = ctl.cached_check(Path(tmp), "codebuddy", None, "tag", check, 400)
        self.assertEqual(len(calls), 1)
        self.assertEqual(hit["cacheRemaining"], 45)
