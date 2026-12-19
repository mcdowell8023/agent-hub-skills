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
import gift_credits
import quota_recovery
from _legacy_fixture import legacy_fixture

_legacy_cm = None


def setUpModule():
    global _legacy_cm
    _legacy_cm = legacy_fixture()
    _legacy_cm.__enter__()


def tearDownModule():
    _legacy_cm.__exit__(None, None, None)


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

    def test_verified_gift_prefers_glm_flash_without_claiming_zero_credits(self):
        catalog = [
            {"modelId": "other", "name": "Other", "description": "0.10x Credit"},
            {"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "0.10x Credit"},
        ]
        with patch.object(ctl, "qoder_models", return_value=catalog), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value="a" * 16), \
                patch.object(ctl, "answer", side_effect=lambda provider, name, nonce:
                             {"result": nonce, "total_credits": 7, "modelUsage": {name: {}}}) as answer:
            with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                context = ctl.GiftAdmissionContext()
                self.assertEqual(ctl.verified_gift("qoder-cn", "gfmodel", context)["model"], "gfmodel")
                self.assertEqual(answer.call_args.args[1], "GLM-5.3-Flash")
                self.assertFalse(ctl.verified_gift("qoder-cn", "other", context)["eligible"])
            answer.assert_called()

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
        # CodeBuddy's user quota is switchable; the generic classifier stays conservative.
        self.assertEqual(ctl.codebuddy_recovery(ctx.exception.diagnostic), "account-quota")
        self.assertEqual(ctl.recovery(ctx.exception.diagnostic), "backoff")


class GiftAdmissionTests(unittest.TestCase):
    """A gift probe only runs for an authorized slot, on the catalogued model."""

    STAMP = "a1b2c3d4e5f60718"
    LIVE = [{"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "0.10x Credit"}]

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
                    result = ctl.verified_gift("qoder-cn", "gfmodel", ctl.GiftAdmissionContext())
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
                                  "Mode": "full-access", "Thinking": "medium"},
                             labels={"rift.decision": did})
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


class OpencodeAdmissionTests(unittest.TestCase):
    """OpenCode admission is catalog + live-directory strict, never description based."""

    MODEL = "opencode/big-pickle"

    def setUp(self):
        from types import SimpleNamespace
        self.catalog = SimpleNamespace(
            fingerprint="fixture", free=["open-free"], gift=[],
            models={"open-free": {"provider": "opencode", "id": self.MODEL, "usage": "free"},
                    "open-paid": {"provider": "opencode", "id": "opencode/paid", "usage": "personal"}},
            providers={"opencode": {"probe": {"adapter": "opencode", "cli": "opencode", "agent": "opencode"}}},
            hosts=lambda provider: [provider], family=lambda name: "opencode" if name == "opencode" else None,
            find=lambda value, provider=None: "open-free" if value == self.MODEL else None)
        self.patch_catalog = patch.object(ctl, "CATALOG", self.catalog)
        self.patch_catalog.start()
        self.addCleanup(self.patch_catalog.stop)

    def test_full_model_id_goes_to_opencode_probe_without_description_or_account_lookup(self):
        from unittest.mock import MagicMock
        probe = MagicMock()
        probe.probe.return_value = {"eligible": True, "model": self.MODEL,
                                    "modelIdentity": "match", "reason": "verified-zero"}
        with patch.object(ctl, "opencode_probe", probe, create=True), \
                patch.object(ctl, "account_action") as account, \
                patch.object(ctl, "qoder_models") as qoder:
            result = ctl.verified_candidate("opencode", self.MODEL, {"opencode": [{"id": self.MODEL}]})
        probe.probe.assert_called_once_with(self.MODEL)
        account.assert_not_called()
        qoder.assert_not_called()
        self.assertTrue(result["eligible"])
        self.assertEqual(result["provider"], "opencode")

    def test_live_directory_requires_exact_unique_id_even_when_probe_would_pass(self):
        from unittest.mock import MagicMock
        for rows in ([], [{"id": "opencode/other"}], [{"id": self.MODEL}, {"id": self.MODEL}]):
            with self.subTest(rows=rows), patch.object(ctl, "opencode_probe", MagicMock(), create=True) as probe:
                result = ctl.verified_candidate("opencode", self.MODEL, {"opencode": rows})
            self.assertFalse(result["eligible"])
            self.assertEqual(result["reason"], "no-zero-rate-model")
            probe.probe.assert_not_called()

    def test_model_outside_free_pool_is_never_probed(self):
        from unittest.mock import MagicMock
        with patch.object(ctl, "opencode_probe", MagicMock(), create=True) as probe:
            result = ctl.verified_candidate("opencode", "opencode/paid", {})
        self.assertEqual(result["reason"], "unknown-free-model")
        probe.probe.assert_not_called()

    def test_legacy_free_pool_checks_the_directory_once_then_uses_admission(self):
        with patch.object(ctl, "paseo_models", return_value=[{"id": self.MODEL}]) as listing, \
                patch.object(ctl, "verified_candidate", return_value={"eligible": True}) as verify:
            result = ctl.pool("opencode")
        verify.assert_called_once_with("opencode", self.MODEL, {"opencode": [{"id": self.MODEL}]})
        listing.assert_called_once_with("opencode")
        self.assertTrue(result["eligible"])

    def test_legacy_free_pool_rejects_a_missing_live_id_without_probing(self):
        from unittest.mock import MagicMock
        with patch.object(ctl, "paseo_models", return_value=[]), \
                patch.object(ctl, "opencode_probe", MagicMock(), create=True) as probe:
            result = ctl.pool("opencode")
        self.assertFalse(result["eligible"])
        probe.probe.assert_not_called()


class GiftDirectoryTests(unittest.TestCase):
    STAMP = "a1b2c3d4e5f60718"

    def test_gift_listing_requires_exact_id_name_and_live_point_one_rate(self):
        row = {"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "赠额 · 0.10x Credit"}
        with patch.object(ctl, "qoder_models", return_value=[row]):
            self.assertTrue(ctl.gift_listing("qoder-glm", {}))
        for changed in (dict(row, description="赠额"), dict(row, description="0.00x Credit"),
                        dict(row, description="0.1x Credit"), dict(row, modelId="other"),
                        dict(row, name="Other"), dict(row, name="Qwen3.8-Max")):
            with self.subTest(changed=changed), patch.object(ctl, "qoder_models", return_value=[changed]):
                self.assertFalse(ctl.gift_listing("qoder-glm", {}))

    def test_verified_gift_tries_another_exact_model_without_replaying_the_first(self):
        calls = []
        def reply(probe, model, nonce):
            calls.append(model)
            served = "Other" if len(calls) == 1 else "Qwen3.8-Flash"
            return {"result": nonce, "total_credits": 2, "modelUsage": {served: {}}}
        rows = [{"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "0.10x Credit"},
                {"modelId": "qfmodel", "name": "Qwen3.8-Flash", "description": "0.10x Credit"}]
        with patch.object(ctl.CATALOG, "gift", ["qoder-glm", "qoder-flash"]), \
                patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl, "qoder_models", return_value=rows), \
                patch.object(ctl, "answer", side_effect=reply):
            with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                context = ctl.GiftAdmissionContext()
                first = ctl.verified_gift("qoder-cn", "gfmodel", context)
                result = ctl.verified_gift("qoder-cn", "qfmodel", context)
        self.assertFalse(first["eligible"])
        self.assertTrue(result["eligible"])
        self.assertEqual(result["model"], "qfmodel")
        self.assertEqual(calls, ["GLM-5.3-Flash", "Qwen3.8-Flash"])

    def test_verified_gift_never_probes_an_unauthorized_identity(self):
        with patch.object(ctl.CATALOG, "gift", ["qoder-glm"]), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=False), \
                patch.object(ctl, "qoder_models") as listing, patch.object(ctl, "answer") as answer:
            result = ctl.verified_gift("qoder-cn", "gfmodel", ctl.GiftAdmissionContext())
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "gift-slot-not-authorized")
        listing.assert_not_called()
        answer.assert_not_called()

    def test_expired_total_budget_never_spends_gift_credits(self):
        with patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(ctl, "qoder_models") as listing, patch.object(ctl, "answer") as answer:
            with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
                result = ctl.verified_gift("qoder-cn", "gfmodel", ctl.GiftAdmissionContext(deadline=0))
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "gift-probe-budget-exhausted")
        listing.assert_not_called()
        answer.assert_not_called()

    def test_real_five_model_route_shares_directory_and_queue_cooldown(self):
        import workflow_route as route_module
        keys = list(ctl.CATALOG.gift)
        self.assertEqual(len(keys), 5)
        self.assertIn("qoder-minimax", keys)
        rows = [{"modelId": ctl.CATALOG.models[k]["id"], "name": ctl.CATALOG.models[k]["cliName"],
                 "description": "0.10x Credit"} for k in keys]
        calls = []
        def reply(probe, model, nonce):
            calls.append(model)
            if len(calls) < len(keys):
                raise ProbeFailure("RESOURCE_LIMIT isQueued=true retryAfterSeconds=60")
            return {"result": nonce, "total_credits": 2, "modelUsage": {model: {}}}

        def command(args, **kwargs):
            if args[1].endswith("local-policy.py"):
                return {}
            if args[1:3] == ["provider", "ls"]:
                return [{"provider": "qoderclicn", "status": "available", "modes": "Default"}]
            if args[1:3] == ["provider", "models"]:
                return [dict(row, id=row["modelId"]) for row in rows]
            raise AssertionError(args)

        context = ctl.GiftAdmissionContext()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                patch.object(ctl.gift_credits, "is_retired", return_value=False), \
                patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value=self.STAMP), \
                patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                patch.object(route_module, "gift_active", return_value=True), \
                patch.object(route_module, "gift_retired", return_value=False), \
                patch.object(route_module, "json_command", side_effect=command), \
                patch.object(ctl, "qoder_models", return_value=rows) as listing, \
                patch.object(ctl, "answer", side_effect=reply):
            result = route_module.route(["--cwd", tmp, "--task", "read", "--pool", "auto"],
                                        lambda agent, model: {"eligible": False, "reason": "backoff"},
                                        gift_probe=lambda agent, model: ctl.verified_gift(agent, model, context))
            self.assertEqual(result["action"], "create-child")
            self.assertEqual(result["provider"], "qoderclicn/" + ctl.CATALOG.models[keys[-1]]["id"])
            self.assertEqual(calls, [ctl.CATALOG.models[k]["cliName"] for k in keys])
            listing.assert_called_once_with("qoderclicn")
            # Queued receipts stay cool; a second pass cannot spend them again.
            for key in keys[:-1]:
                again = ctl.verified_gift("qoder-cn", ctl.CATALOG.models[key]["id"], context)
                self.assertTrue(again.get("cached"))
                self.assertEqual(again["reason"], "model-queued")
                self.assertGreaterEqual(again["cooldownSeconds"], 300)
            self.assertEqual(len(calls), 5)
            listing.assert_called_once_with("qoderclicn")


class DecisionWhitelistTests(unittest.TestCase):
    def test_decision_records_only_whitelisted_trigger_and_selected_evidence(self):
        result = {"action": "create-child", "provider": "opencode/opencode/big-pickle",
                  "grantTrigger": "post-free", "settings": {}, "scope": "personal"}
        trace = {"status": "paid-fallback", "probes": 1, "private": "raw-account",
                 "grantTrigger": "post-free", "elapsedMs": 123,
                 "candidates": [{"stage": "free", "model": "opencode/opencode/big-pickle",
                                 "eligible": True, "raw": "secret", "elapsedMs": 45,
                                 "recent": {"window": 20, "count": 1, "successes": 1,
                                            "successRate": 1, "avgDurationMs": 45, "lastDurationMs": 45,
                                            "raw": "secret"},
                                 "reason": "opencode-probe-failed"}]}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            ctl.record_decision(result, "read", trace)
            row = json.loads(next((Path(tmp) / "rift-dispatch" / "decisions").glob("*/*.json")).read_text())
        self.assertEqual(row["grantTrigger"], "post-free")
        self.assertTrue(row["selected"])
        self.assertEqual(row["free"]["status"], "paid-fallback")
        self.assertEqual(row["free"]["grantTrigger"], "post-free")
        self.assertEqual(row["free"]["elapsedMs"], 123)
        self.assertEqual(row["free"]["candidates"][0]["elapsedMs"], 45)
        self.assertEqual(row["free"]["candidates"][0]["recent"]["count"], 1)
        self.assertNotIn("raw", row["free"]["candidates"][0]["recent"])
        self.assertEqual(row["free"]["candidates"][0]["reason"], "opencode-probe-failed")
        self.assertNotIn("private", row["free"])
        self.assertNotIn("raw", row["free"]["candidates"][0])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            ctl.record_decision(dict(result, grantTrigger="raw-trigger"), "read", trace)
            row = json.loads(next((Path(tmp) / "rift-dispatch" / "decisions").glob("*/*.json")).read_text())
        self.assertNotIn("grantTrigger", row)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            ctl.record_decision(dict(result, grantTrigger="codex-exhausted"), "read", {"status": "paid-fallback"})
            row = json.loads(next((Path(tmp) / "rift-dispatch" / "decisions").glob("*/*.json")).read_text())
        self.assertNotIn("grantTrigger", row)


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


class CodeBuddyQuotaTests(unittest.TestCase):
    """Only explicit CodeBuddy user-quota evidence may switch accounts."""

    CLI = ("429 您的使用量已超出频率限制，将在 2026-12-15 00:28:32 UTC+8 重置，"
           "您也可以切换其他模型继续使用。")

    def acp(self, **extra):
        error = {"code": 6004, "message": "429 您的使用量已超出配额限制",
                 "data": {"category": "quota", "resetAt": "2026-12-15T00:28:32+08:00"}}
        error.update(extra)
        return json.dumps(error, ensure_ascii=False).lower()

    def test_cli_user_quota_switches(self):
        self.assertEqual(ctl.codebuddy_recovery(self.CLI), "account-quota")

    def test_acp_json_429_code_6004_and_nested_quota_category_switches(self):
        self.assertEqual(ctl.codebuddy_recovery(self.acp()), "account-quota")

    def test_generic_account_quota_wording_still_switches(self):
        self.assertEqual(ctl.codebuddy_recovery("HTTP 429 account quota exhausted"), "account-quota")

    def test_public_limits_queues_retry_after_and_bare_signals_never_switch(self):
        cases = (
            "HTTP 429 Too many requests",
            json.dumps({"code": 6004, "message": "429 quota exceeded"}, ensure_ascii=False),
            json.dumps({"code": 6004, "message": "429 quota exceeded",
                        "data": {"category": "concurrency"}}, ensure_ascii=False),
            "429 您的使用量已超出频率限制 RESOURCE_LIMIT isQueued=true",
            "429 您的使用量已超出频率限制 retryAfterSeconds=60",
            "HTTP 429 organization quota exhausted",
            "HTTP 429 account quota exhausted; retry-after: 60",
        )
        for message in cases:
            with self.subTest(message=message):
                self.assertEqual(ctl.codebuddy_recovery(message), "backoff")
        bare_code = json.dumps({"code": 6004, "message": "request rejected"}, ensure_ascii=False)
        bare_category = json.dumps({"code": 6004, "data": {"category": "quota"}},
                                   ensure_ascii=False)
        self.assertEqual(ctl.codebuddy_recovery(bare_code), "diagnose")
        self.assertNotEqual(ctl.codebuddy_recovery(bare_category), "account-quota")

    def test_auth_negation_shared_and_fake_code_never_switch(self):
        cases = (
            "HTTP 401 Invalid token. Check your quota limits",
            "您的使用量未超出频率限制，将在 2026-12-15 00:28:32 UTC+8 重置",
            "429 your quota is not exhausted",
            "429 user quota exceeded: shared rate limit",
            '{"statusCode":429,"requestId":"6004","category":"quota"}',
        )
        for message in cases:
            with self.subTest(message=message):
                self.assertNotEqual(ctl.codebuddy_recovery(message), "account-quota")

    def test_structured_status_code_with_a_real_code_field_switches(self):
        message = json.dumps({"statusCode": 429, "code": 6004, "data": {"category": "quota"}},
                             ensure_ascii=False)
        self.assertEqual(ctl.codebuddy_recovery(message), "account-quota")

    def test_capacity_settings_and_requestid_429_never_switch(self):
        cases = (
            "429 insufficient capacity for your quota limits",
            '{"requestId":"429","code":6004,"category":"quota"}',
            "HTTP 429 user quota limits can be checked in settings",
        )
        for message in cases:
            with self.subTest(message=message):
                self.assertNotEqual(ctl.codebuddy_recovery(message), "account-quota")

    def test_other_providers_never_honor_codebuddy_markers(self):
        self.assertEqual(ctl.recovery(self.CLI), "backoff")
        self.assertEqual(ctl.recovery(self.acp()), "backoff")


class CodeBuddySwitchReprobeTests(unittest.TestCase):
    """A confirmed switch is followed by one probe of the new slot, never a second switch."""

    AGENT = "codebuddy"
    MODEL = "hy4flash-free"
    RESET_MSG = ("429 您的使用量已超出频率限制，将在 2026-12-15 00:28:32 UTC+8 重置，"
                 "您也可以切换其他模型继续使用。")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        quota_recovery.authorize("codebuddy", [self.status("a")["identity"],
                                               self.status("b")["identity"]])
        self.statuses = []
        self.last_status = self.status("b")
        self.applies = []
        self.probes = []
        self.failures = [self.RESET_MSG]
        self.apply_result = {"action": "switched", "verifiedIdentity":
                             gift_credits.identity_fingerprint(
                                 "codebuddy", {"identity": {"uid": "uid-b", "username": "b"}})}

    def status(self, name):
        mark = gift_credits.identity_fingerprint(
            self.AGENT, {"identity": {"uid": "uid-" + name, "username": name}})
        return {"agent": self.AGENT, "stamp": mark, "effective": True,
                "identity": mark, "registered": 2}

    def account(self, agent, args, diagnostic=""):
        if args[0] == "--status":
            return self.statuses.pop(0) if self.statuses else self.last_status
        if args[0] == "--apply":
            self.applies.append(args)
            return self.apply_result
        return {}

    def answer(self, probe, model, nonce):
        self.probes.append(nonce)
        if self.failures:
            raise ProbeFailure(self.failures.pop(0))
        return {"type": "result", "subtype": "success", "result": nonce,
                "rawUsage": {"credit": 0}, "total_cost_usd": 0}

    def route(self):
        with patch.object(ctl, "account_action", side_effect=self.account), \
                patch.object(ctl, "answer", side_effect=self.answer), \
                patch.object(ctl, "paseo_models", return_value=[
                    {"id": self.MODEL, "name": self.MODEL, "description": "0.00x Credit"}]):
            return ctl.verified_candidate(self.AGENT, self.MODEL)

    def test_confirmed_switch_probes_the_new_slot_once(self):
        self.statuses = [self.status("a"), self.status("b")]
        result = self.route()
        self.assertTrue(result["eligible"])
        self.assertEqual(result["account_action"], "switched")
        self.assertEqual(result["probeAttempts"], 2)
        self.assertEqual(self.applies, [["--apply", "--stamp", self.status("a")["identity"]]])
        self.assertEqual(len(self.probes), 2)

    def test_second_failure_cools_the_new_account_without_again_switching(self):
        self.failures = [self.RESET_MSG, self.RESET_MSG]
        self.statuses = [self.status("a"), self.status("b")]
        result = self.route()
        self.assertFalse(result["eligible"])
        self.assertEqual(result["account_action"], "switched")
        self.assertEqual(result["probeAttempts"], 2)
        self.assertEqual(len(self.applies), 1)
        self.assertEqual(len(self.probes), 2)
        cooled = {"name": "b", "identity": {"uid": "uid-b", "username": "b"}}
        self.assertTrue(quota_recovery.slot_cooling(self.AGENT, cooled))
        # A later route on the cooled slot reuses the receipt: no further probe or switch.
        self.statuses = []
        self.last_status = self.status("b")
        again = self.route()
        self.assertEqual(again["reason"], "account-cooling")
        self.assertFalse(again["eligible"])
        self.assertEqual(again["probeAttempts"], 0)
        self.assertEqual(len(self.applies), 1)
        self.assertEqual(len(self.probes), 2)

    def test_pending_switch_is_not_a_confirmed_switch(self):
        self.apply_result = {"action": "pending"}
        self.statuses = [self.status("a"), self.status("b")]
        result = self.route()
        self.assertFalse(result["eligible"])
        self.assertEqual(result["account_action"], "pending")
        self.assertEqual(result["probeAttempts"], 1)
        self.assertEqual(len(self.probes), 1)

    def test_a_new_slot_receipt_is_never_written_under_the_old_slot_key(self):
        self.statuses = [self.status("a"), self.status("b")]
        self.assertTrue(self.route()["eligible"])
        self.assertEqual(len(self.probes), 2)
        # An observer still holding the old stamp sees the old failure, not the new success.
        self.statuses = [self.status("a")]
        self.last_status = self.status("a")
        old = self.route()
        self.assertFalse(old["eligible"])
        self.assertTrue(old.get("cached"))
        self.assertEqual(len(self.probes), 2)
        self.assertEqual(len(self.applies), 1)
        # The new stamp reads its own successful receipt.
        self.statuses = [self.status("b")]
        self.last_status = self.status("b")
        new = self.route()
        self.assertTrue(new["eligible"])
        self.assertTrue(new.get("cached"))
        self.assertEqual(len(self.probes), 2)

    def test_an_old_cached_switch_without_a_verified_identity_is_not_reused(self):
        self.apply_result = {"action": "switched"}  # an older receipt has no verified identity
        self.statuses = [self.status("a"), self.status("b")]
        result = self.route()
        self.assertFalse(result["eligible"])
        self.assertEqual(result["account_action"], "pending")
        self.assertEqual(result["probeAttempts"], 1)
        self.assertEqual(len(self.probes), 1)

    def test_cooled_current_account_skips_the_real_probe(self):
        self.failures = []
        self.statuses = [self.status("a")]
        self.assertTrue(self.route()["eligible"])
        quota_recovery.observe_identity(self.AGENT, self.status("a")["identity"],
                                        "HTTP 429 account quota exhausted")
        self.statuses = [self.status("a")]
        result = self.route()
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "account-cooling")
        self.assertEqual(result["probeAttempts"], 0)
        self.assertEqual(len(self.probes), 1)

    def test_a_rebound_slot_does_not_inherit_the_old_receipt(self):
        self.statuses = [self.status("a")]
        self.failures = []
        self.assertTrue(self.route()["eligible"])
        self.assertEqual(len(self.probes), 1)
        rebound = self.status("a")
        rebound["identity"] = gift_credits.identity_fingerprint(
            self.AGENT, {"identity": {"uid": "uid-other", "username": "a"}})
        rebound["stamp"] = rebound["identity"]
        self.statuses = [rebound]
        self.assertTrue(self.route()["eligible"])
        self.assertEqual(len(self.probes), 2)
