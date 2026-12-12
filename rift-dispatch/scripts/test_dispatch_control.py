import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent))
import dispatch_control as ctl


class DispatchTests(unittest.TestCase):
    def test_roles(self):
        self.assertTrue(ctl.options("child","read",None)["notifyOnFinish"])
        self.assertFalse(ctl.options("report","development",None)["notifyOnFinish"])
        self.assertFalse(ctl.options("peer","read",None)["notifyOnFinish"])
        self.assertEqual(ctl.options("child","read",None)["settings"]["thinkingOptionId"],"low")
        self.assertEqual(ctl.options("child","development",None)["settings"]["thinkingOptionId"],"medium")
        self.assertEqual(ctl.options("child","read","high")["settings"]["thinkingOptionId"],"high")

    def test_free_catalog_requires_current_explicit_zero(self):
        def row(mid, desc):
            return {"modelId":mid,"name":mid,"description":desc}
        rows=[row("paid","0.10x Credit"),row("free","Reasoning · 0.00x Credit"),
              row("u","unknown"),row("tier","10x Credit"),row("z","0x Credit until yesterday; now 1x Credit")]
        self.assertEqual([x["modelId"] for x in ctl.free_models(rows)],["free"])

    def test_answer_gate(self):
        self.assertTrue(ctl.probe_result({"result":"RIFT_OK","total_credits":0},"qoder-cn","RIFT_OK"))
        self.assertFalse(ctl.probe_result({"result":"RIFT_OK"},"qoder-cn","RIFT_OK"))
        self.assertFalse(ctl.probe_result({"result":"RIFT_OK","total_credits":0.1},"qoder-cn","RIFT_OK"))
        self.assertFalse(ctl.probe_result({"is_error":True,"result":"RIFT_OK","total_credits":0},"qoder-cn","RIFT_OK"))
        self.assertFalse(ctl.probe_result([{"type":"result","subtype":"success","result":"","rawUsage":{"credit":0}}],"codebuddy","RIFT_OK"))
        self.assertFalse(ctl.probe_result({"type":"result","result":"RIFT_OK","rawUsage":{"credit":False}},"codebuddy","RIFT_OK"))
        self.assertTrue(ctl.probe_result([{"type":"result","subtype":"success","result":"RIFT_OK","rawUsage":{"credit":0}}],"codebuddy","RIFT_OK"))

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
        self.assertTrue(ctl.probe_result(data,"codebuddy","RIFT_OK"))
        data.insert(0,{"type":"assistant","message":{"rawUsage":{"credit":1}}})
        self.assertFalse(ctl.probe_result(data,"codebuddy","RIFT_OK"))

    def test_codebuddy_current_cli(self):
        data=[{"type":"assistant","providerData":{"rawUsage":{"credit":0}}},
              {"type":"result","subtype":"success","result":"RIFT_OK","total_cost_usd":0}]
        self.assertTrue(ctl.probe_result(data,"codebuddy","RIFT_OK"))

if __name__=="__main__":unittest.main()
