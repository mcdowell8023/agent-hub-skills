import json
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
            self.assertTrue(ctl.follow_existing(root,a,b,False))
            self.assertFalse(ctl.follow_existing(root,a,b,True))
            (root/"finish-subscriptions.json").write_text(json.dumps([{"childAgentId":a,"callerAgentId":b}]))
            self.assertFalse(ctl.follow_existing(root,a,b,False))

    def test_free_catalog_requires_current_explicit_zero(self):
        def row(mid, desc):
            return {"modelId":mid,"name":mid,"description":desc}
        rows=[row("paid","0.10x Credit"),row("free","Reasoning · 0.00x Credit"),
              row("u","unknown"),row("tier","10x Credit"),row("z","0x Credit until yesterday; now 1x Credit")]
        self.assertEqual([x["modelId"] for x in ctl.free_models(rows)],["free"])

    def test_qoder_prefers_glm_flash_among_eligible_models(self):
        catalog = [
            {"modelId": "other", "name": "Other", "description": "0x Credit"},
            {"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "0x Credit"},
        ]
        with patch.object(ctl, "qoder_models", return_value=catalog), \
                patch.object(ctl, "answer", side_effect=lambda provider, name, nonce:
                             {"result": nonce, "total_credits": 0, "modelUsage": {name: {}}}) as answer:
            self.assertEqual(ctl.pool("qoder-cn")["model"], "gfmodel")
            self.assertEqual(answer.call_args.args[1], "GLM-5.3-Flash")
            self.assertFalse(ctl.pool("qoder-cn", "other")["eligible"])

    def test_qoder_never_probes_paid_glm_flash_as_free(self):
        catalog = [{"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "0.10x Credit"}]
        with patch.object(ctl, "qoder_models", return_value=catalog), patch.object(ctl, "answer") as answer:
            self.assertEqual(ctl.pool("qoder-cn")["reason"], "no-zero-rate-model")
            self.assertFalse(ctl.pool("qoder-cn", "gfmodel")["eligible"])
            answer.assert_not_called()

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


if __name__=="__main__":unittest.main()
