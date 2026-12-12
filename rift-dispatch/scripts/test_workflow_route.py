import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch
from workflow_route import route
from workflow_route import resolve, child_state, no_workspace_policy

WB = {"rule":"wb-free-pool-only","allow":{"upstreams":["codex","claude"],"freePool":True},
      "fallback":{"upstream":"codex","model":"gpt-6.1-terra","thinking":"medium"}}
PERSONAL = {"rule":None}
PROVIDERS = {
    "codex": {"status":"available","modes":"Default Permissions, Auto-review, Full Access","defaultMode":"auto-review"},
    "codebuddy-code":{"status":"available","modes":"Always Ask, Accept Edits, Auto","defaultMode":"default"},
    "pi":{"status":"available","modes":"","defaultMode":"default"},
    "minimax-code":{"status":"available","modes":"Default, Plan","defaultMode":"default"},
}
IDS = {"codex":["gpt-6-luna","gpt-6.1-terra","gpt-6.2-sol"],
       "codebuddy-code":["hy4flash","glm-5.3-flash","deepseek-v4.1-flash"],
       "pi":["stepfun/step-3.7-flash","stepfun/step-router-v1","stepfun/step-5"],
       "minimax-code":["m:minimax:MiniMax-M3.1-Flash:v:thinking"]}


def models(provider):
    return [{"id":i,"thinkingOptionIds":["medium","high"],"defaultThinkingOptionId":"medium"}
            for i in IDS.get(provider,[])]


class Routes(unittest.TestCase):
    def pick(self,policy,task,**kw):
        return resolve(policy,task,PROVIDERS,models,**kw)

    def test_wb(self):
        for task,model in [("read","gpt-6-luna"),("verification","gpt-6.1-terra"),("fix","gpt-6.1-terra"),("development","gpt-6.2-sol")]:
            out=self.pick(WB,task)
            self.assertEqual(out["provider"],"codex/"+model)
            self.assertEqual(out["settings"],{"modeId":"auto-review","thinkingOptionId":"medium"})
        self.assertEqual(self.pick(WB,"complex")["settings"]["thinkingOptionId"],"high")
        self.assertEqual(self.pick(WB,"read",thinking="high")["settings"]["thinkingOptionId"],"high")
        self.assertEqual(self.pick(WB,"script")["action"],"run-script")

    def test_personal_topology(self):
        for task,expected in [("read","codebuddy-code/hy4flash"),("fix","codebuddy-code/glm-5.3-flash"),
                              ("development","minimax-code/m:minimax:MiniMax-M3.1-Flash:v:thinking"),
                              ("mixed","pi/stepfun/step-router-v1"),("complex","pi/stepfun/step-5")]:
            out=self.pick(PERSONAL,task)
            self.assertEqual(out["provider"],expected)
            if expected.startswith("pi/"):self.assertNotIn("modeId",out["settings"])
        out=self.pick(PERSONAL,"algorithm")
        self.assertEqual(out["provider"],"pi/stepfun/step-3.7-flash")
        self.assertNotIn("deepseek-v4.1-flash",out["provider"])

    def test_bounded_implementation_can_start_in_first_tier_with_write_mode(self):
        self.assertEqual(self.pick(PERSONAL,"routine")["provider"],"codebuddy-code/hy4flash")
        self.assertEqual(self.pick(PERSONAL,"routine")["settings"]["modeId"],"auto")
        self.assertEqual(self.pick(WB,"routine")["provider"],"codex/gpt-6.1-terra")

    def test_mac_can_use_installed_codebuddy_without_losing_the_pinned_catalog(self):
        p=dict(PROVIDERS)
        p["codebuddy-local"]=PROVIDERS["codebuddy-code"]
        def catalogs(provider):
            if provider=="codebuddy-code":return [{"id":"deepseek-v4-flash","thinkingOptionIds":[]}]
            return models("codebuddy-code") if provider=="codebuddy-local" else models(provider)
        self.assertEqual(resolve(PERSONAL,"read",p,catalogs)["provider"],"codebuddy-local/hy4flash")
        self.assertEqual(resolve(PERSONAL,"algorithm",p,catalogs)["provider"],"codebuddy-code/deepseek-v4-flash")

    def test_stop_and_permissions(self):
        self.assertEqual(resolve(PERSONAL,"complex",PROVIDERS,lambda p:[])["action"],"unavailable")
        self.assertEqual(self.pick({"rule":"custom","allow":{"upstreams":[]}},"development")["action"],"blocked")
        p=dict(PROVIDERS)
        p["codebuddy-code"]={"status":"available","modes":"Always Ask, Accept Edits, Plan, Bypass Permissions","defaultMode":"default"}
        out=resolve(PERSONAL,"fix",p,models)
        self.assertEqual(out["settings"]["modeId"],"acceptEdits")
        self.assertTrue(no_workspace_policy("~/wb/projects/example",PERSONAL))
        self.assertFalse(no_workspace_policy("~/AgentWorkspace/projects/test",PERSONAL))

    def test_read_task_uses_plan_mode_when_available(self):
        p=dict(PROVIDERS)
        p["codebuddy-code"]={"status":"available","modes":"Always Ask, Accept Edits, Plan","defaultMode":"default"}
        self.assertEqual(resolve(PERSONAL,"read",p,models)["settings"]["modeId"],"plan")
        self.assertEqual(resolve(PERSONAL,"fix",p,models)["settings"]["modeId"],"acceptEdits")

    def test_permission_cannot_be_verified_from_missing_readback(self):
        plan={"provider":"pi/stepfun/step-5","settings":{}}
        self.assertEqual(child_state(plan,{"Status":"running"})["action"],"unknown-permission-state")

    def test_explicit_model_in_same_scope(self):
        self.assertEqual(self.pick(WB,"development",only="codex/gpt-6-luna")["provider"],"codex/gpt-6-luna")
        self.assertEqual(self.pick(WB,"read",only="pi/stepfun/step-5")["action"],"unavailable")
        self.assertEqual(self.pick(PERSONAL,"read",only="pi/stepfun/step-5")["tier"],4)
        self.assertEqual(self.pick(PERSONAL,"read",only="pi/stepfun-payg/step-5")["action"],"unavailable")

    def test_free_only_stops_with_no_verified_free_result(self):
        def catalog(args):
            if "--cwd" in args:
                return WB
            if "ls" in args:
                return [{"provider":"codebuddy-code", **PROVIDERS["codebuddy-code"]}]
            return [{"id":"hy4flash-free","thinkingOptionIds":[]}]
        with patch("workflow_route.json_command", side_effect=catalog):
            result = route(["--cwd","~/wb","--task","read","--pool","free"],lambda *a: {"eligible":False})
            self.assertEqual(result, {"action":"unavailable","reason":"no-eligible-free-model"})

    def test_missing_target_scope_cannot_choose_personal_wallet(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            route(["--task","script"], lambda *a: self.fail("unexpected probe"))

    def test_permission_wait_and_drift(self):
        plan={"provider":"codex/gpt-6-luna","settings":{"modeId":"auto-review","thinkingOptionId":"medium"}}
        row={"Status":"running","Mode":"auto-review","Provider":"codex","Thinking":"medium","Model":"gpt-6-luna","ParentAgentId":"parent","PendingPermissions":[]}
        self.assertEqual(child_state(plan,row,"parent")["action"],"running")
        self.assertEqual(child_state(plan,dict(row, Mode="full-access"),"parent")["action"],"settings-mismatch")
        self.assertEqual(child_state(plan,dict(row, PendingPermissions=[{"id":"request","tool":"Shell","command":"private"}]),"parent"),
                         {"action":"permission-pending","count":1,"requests":[{"id":"request","tool":"Shell"}]})
        self.assertEqual(child_state(plan,dict(row, ParentAgentId="other"),"parent")["action"],"wrong-owner")
