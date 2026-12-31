import unittest
from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import tempfile
import json
from unittest.mock import patch
from workflow_route import route
from workflow_route import resolve, child_state, no_workspace_policy
from _legacy_fixture import legacy_fixture

_legacy_cm = None


def setUpModule():
    global _legacy_cm
    _legacy_cm = legacy_fixture()
    _legacy_cm.__enter__()


def tearDownModule():
    _legacy_cm.__exit__(None, None, None)

WB = {"rule":"wb-free-pool-only","allow":{"upstreams":["codex","claude"],"freePool":True},
      "fallback":{"upstream":"codex","model":"gpt-6.1-terra","thinking":"medium"}}
PERSONAL = {"rule":None}
MINIMAX = "minimax-code/m:minimax:MiniMax-M3.1-Flash:v:thinking"
STEP_FLASH = "pi/stepfun/step-3.7-flash"
STEP_ROUTER = "pi/stepfun/step-router-v1"
DS_FLASH = "codebuddy-code/deepseek-v4.1-flash"
HY4_FLASH = "codebuddy-code/hy4flash"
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


def inventory(policy, hosts):
    """Offline stand-in for the workspace policy and the Paseo provider inventory."""
    def command(args):
        if "--cwd" in args:
            return policy
        if "ls" in args:
            return [{"provider": host, "status": "available", "modes": "Default, Bypass Permissions"}
                    for host in hosts]
        return [{"id": model, "description": "0x Credit"} for model in hosts.get(args[-2], [])]
    return command


class Routes(unittest.TestCase):
    def setUp(self):
        quota = patch("workflow_route.codex_exhaustion", return_value=None)
        quota.start()
        self.addCleanup(quota.stop)

    def pick(self,policy,task,**kw):
        return resolve(policy,task,PROVIDERS,models,**{"parent_provider":"pi", **kw})

    def test_wb(self):
        for task,model in [("read","gpt-6-luna"),("verification","gpt-6.1-terra"),("fix","gpt-6.1-terra"),("development","gpt-6.2-sol")]:
            out=self.pick(WB,task)
            self.assertEqual(out["provider"],"codex/"+model)
            self.assertEqual(out["settings"],{"modeId":"full-access","thinkingOptionId":"medium"})
        self.assertEqual(self.pick(WB,"complex")["settings"]["thinkingOptionId"],"high")
        self.assertEqual(self.pick(WB,"read",thinking="high")["settings"]["thinkingOptionId"],"high")
        self.assertEqual(self.pick(WB,"script")["action"],"run-script")

    def test_personal_topology(self):
        # Default personal read/routine/fix take the cheap tier-1 preferred model.
        # Development keeps the original tier-1 order (MiniMax, Step, HY4).
        for task,expected,tier in [("read",HY4_FLASH,1),("mixed",STEP_FLASH,1),
                                  ("routine",HY4_FLASH,1),("development",MINIMAX,1),
                                  ("fix",HY4_FLASH,1),
                                  ("algorithm",DS_FLASH,2),("complex","pi/stepfun/step-5",3)]:
            with self.subTest(task=task):
                result=self.pick(PERSONAL,task)
                self.assertEqual((result["provider"],result["tier"]),(expected,tier))
                if expected.startswith("pi/"):
                    self.assertNotIn("modeId",result["settings"])
        router = self.pick(PERSONAL,"mixed",only=STEP_ROUTER)
        self.assertEqual((router["provider"],router["tier"]),(STEP_ROUTER,1))
        self.assertEqual(self.pick(PERSONAL,"complex",tier=4)["action"],"blocked")
        review=self.pick(PERSONAL,"review",tier=4)
        self.assertEqual((review["action"],review["provider"],review["tier"]),
                         ("create-child","pi/stepfun/step-5",4))

    def test_default_tier1_falls_back_to_tier2_only_when_nothing_compatible(self):
        # Only tier-2 CodeBuddy models are live; default tier-1 tasks fall through
        # and report the real tier plus a fallback reason.
        providers = {"codebuddy-code": PROVIDERS["codebuddy-code"]}
        catalog = lambda _: [{"id": "glm-5.3-flash", "thinkingOptionIds": ["medium"]}]
        for task in ("read", "routine", "fix", "development"):
            with self.subTest(task=task):
                result = resolve(PERSONAL, task, providers, catalog, parent_provider="pi")
                self.assertEqual(result["provider"], "codebuddy-code/glm-5.3-flash")
                self.assertEqual(result["tier"], 2)
                self.assertEqual(result["fallbackReason"], "no-compatible-model-in-requested-tier")

    def test_explicit_tier_model_or_thinking_never_falls_to_tier2(self):
        providers = {"codebuddy-code": PROVIDERS["codebuddy-code"]}
        two_catalog = lambda _: [{"id": "glm-5.3-flash", "thinkingOptionIds": ["medium"]}]
        # Explicit tier stays inside tier 1 and fails instead of relaxing.
        self.assertEqual(resolve(PERSONAL, "routine", providers, two_catalog,
                                  tier=1, parent_provider="pi")["action"], "unavailable")
        # An explicit model outside the live inventory never becomes another model.
        self.assertEqual(resolve(PERSONAL, "routine", providers, two_catalog,
                                  only="minimax-fast", parent_provider="pi")["action"], "unavailable")
        # Explicit thinking on a tier-1-only inventory does not silently buy tier 2.
        medium_only = lambda _: [{"id": "hy4flash", "thinkingOptionIds": ["medium"]}]
        self.assertEqual(resolve(PERSONAL, "routine", providers, medium_only,
                                  thinking="high", parent_provider="pi")["action"], "unavailable")

    def test_fix_tier2_omits_tier1_preferred(self):
        result = self.pick(PERSONAL, "fix", tier=2)
        self.assertEqual((result["provider"], result["tier"]), ("codebuddy-code/glm-5.3-flash", 2))
        self.assertNotIn("fallbackReason", result)

    def test_first_tier_fallback_and_mac_codebuddy_alias(self):
        p={"codebuddy-local": PROVIDERS["codebuddy-code"]}
        def catalogs(provider):
            return models("codebuddy-code") if provider=="codebuddy-local" else []
        self.assertEqual(resolve(PERSONAL,"routine",p,catalogs)["provider"],"codebuddy-local/hy4flash")
        self.assertEqual(resolve(PERSONAL,"algorithm",p,catalogs)["provider"],
                         "codebuddy-local/deepseek-v4.1-flash")
        old=lambda _: [{"id":"deepseek-v4-flash"}]
        self.assertEqual(resolve(PERSONAL,"algorithm",p,old)["action"],"unavailable")

    def test_permissions_follow_provider_specific_ids(self):
        cases=[
            ("codebuddy-code", "hy4flash", "Always Ask, Auto, Full Access, Bypass Permissions","bypassPermissions"),
            ("codebuddy-code", "hy4flash", "Always Ask, Auto, Full Access","fullAccess"),
            ("codebuddy-code", "hy4flash", "Auto, Accept Edits, Always Ask","default"),
            ("minimax-code", MINIMAX.split("/",1)[1], "Plan, Default", "default"),
            ("codex","gpt-6.1-terra","Default Permissions, Auto-review","auto"),
            ("qoderclicn","gfmodel","Default, Bypass Permissions","yolo")]
        from workflow_route import prepare
        for provider,model,modes,expected in cases:
            with self.subTest(provider=provider,modes=modes):
                out=prepare([provider+"/"+model],{provider:{"modes":modes,"status":"available"}},
                            lambda _: [{"id":model}],"medium")
                self.assertEqual(out["settings"]["modeId"],expected)
        self.assertEqual(resolve(PERSONAL,"complex",PROVIDERS,lambda p:[])["action"],"unavailable")
        self.assertEqual(self.pick({"rule":"custom","allow":{"upstreams":[]}},"development")["action"],"blocked")
        self.assertTrue(no_workspace_policy("~/wb/projects/example",PERSONAL))
        self.assertFalse(no_workspace_policy("~/AgentWorkspace/projects/test",PERSONAL))

    def test_review_is_independent_and_readonly_even_for_same_family(self):
        decision=self.pick(WB,"review",parent_provider="codex")
        self.assertEqual(decision["action"],"create-child")
        self.assertFalse(decision["background"])
        self.assertEqual(decision["access"],"read-only")
        self.assertTrue(decision["requiredInstructions"])
        self.assertEqual(decision["independent"],True)
        p={"codebuddy-code":{"status":"available","modes":"Bypass Permissions, Plan"}}
        out=resolve(PERSONAL,"review",p,models,only="codebuddy-code/glm-5.3-flash")
        self.assertEqual(out["settings"]["modeId"],"plan")
        self.assertEqual(resolve(PERSONAL,"review",p,models,only=STEP_ROUTER)["action"],"blocked")

    def test_native_decisions_use_host_arguments_only(self):
        for parent,spec,tool in [("codex-compact-400k","codex/gpt-6.2-sol","spawn_agent"),
                                 ("Claude Code","claude/sonnet","Agent")]:
            with self.subTest(parent=parent), patch("workflow_route.native_codex_models",return_value=models("codex")):
                out=resolve(WB,"development",{},lambda _:self.fail("Paseo used"),
                            only=spec,parent_provider=parent)
                self.assertEqual((out["action"],out["tool"],out["permission"]),("native-subagent",tool,"inherit"))
                self.assertEqual(out["arguments"]["model"],spec.split("/",1)[1])
                self.assertTrue({"settings","background","notifyOnFinish"}.isdisjoint(out))
                self.assertTrue({"modeId","thinkingOptionId","permission_mode"}.isdisjoint(out["arguments"]))
                if tool=="spawn_agent":
                    self.assertEqual(out["arguments"]["fork_turns"],"none")
                    self.assertEqual(out["arguments"]["reasoning_effort"],"medium")
                else:
                    self.assertEqual(out["arguments"]["effort"],"medium")

    def test_external_wallet_requires_explicit_authorization_in_personal_scope(self):
        spec="claude/sonnet"
        for wallet in [None,"codex"]:
            self.assertEqual(self.pick(PERSONAL,"development",only=spec,parent_provider="claude",
                                       authorize_provider=wallet)["action"],"blocked")
        out=self.pick(PERSONAL,"development",only=spec,parent_provider="claude",authorize_provider="claude")
        self.assertEqual(out["action"],"native-subagent")
        restricted=dict(WB,allow={"upstreams":["codex"]})
        self.assertEqual(self.pick(restricted,"development",only=spec,parent_provider="claude",
                                   authorize_provider="claude")["action"],"blocked")
        self.assertEqual(self.pick(WB,"development",only="claude/typo",parent_provider="claude")["action"],"blocked")
        self.assertEqual(self.pick(WB,"development",only="codex/gpt-6.2-sol",parent_provider="claude")["action"],
                         "create-child")

    def test_detect_parent_prefers_actual_paseo_and_cli_markers(self):
        from workflow_route import detect_parent
        with patch.dict(os.environ,{"PASEO_AGENT_ID":"parent","CODEX_THREAD_ID":"outer"},clear=True), \
                patch("workflow_route.json_command",return_value={"Provider":"claude"}) as inspect:
            self.assertEqual(detect_parent(),"claude")
            inspect.assert_called_once_with(["paseo","inspect","parent","--json"])
        for env,expected in [({"CODEX_THREAD_ID":"id"},"codex"),({"CLAUDECODE":"1"},"claude"),
                             ({"CLAUDE_CODE_OAUTH_TOKEN":"unused"},None),({},None)]:
            with patch.dict(os.environ,env,clear=True):
                self.assertEqual(detect_parent(),expected)
        with patch.dict(os.environ,{"PASEO_AGENT_ID":"unknown","CODEX_THREAD_ID":"outer"},clear=True), \
                patch("workflow_route.json_command",side_effect=OSError()):
            self.assertIsNone(detect_parent())

    def test_native_cli_uses_local_codex_catalog_after_paseo_free_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp,"models_cache.json").write_text(json.dumps({"models":[
                {"slug":"gpt-6.2-sol","supported_reasoning_levels":[{"effort":"medium"}]}]}))
            def command(args):
                if "--cwd" in args:
                    return WB
                if args[:3] == ["paseo", "provider", "ls"]:
                    return []
                self.fail("unexpected external catalog or probe " + str(args))
            with patch.dict(os.environ,{"CODEX_HOME":tmp,"CODEX_THREAD_ID":"id"},clear=True), \
                    patch("workflow_route.json_command",side_effect=command):
                args=["--cwd","~/wb","--task","development","--pool","paid"]
                self.assertEqual(route(args,lambda *a:self.fail())["action"],"native-subagent")
                self.assertEqual(route(args+["--thinking","max"],lambda *a:self.fail())["action"],"unavailable")
                self.assertEqual(route(args+["--model","codex/gpt-6-luna"],lambda *a:self.fail())["action"],"unavailable")

    def test_explicit_same_tier_replacement_after_minimax_limit(self):
        for only in (STEP_FLASH,"codebuddy-code/hy4flash"):
            with self.subTest(only=only):
                result=self.pick(PERSONAL,"development",tier=1,only=only)
                self.assertEqual((result["tier"],result["provider"]),(1,only))

    def test_claude_paseo_mode_labels_and_review_plan(self):
        providers={"claude":{"status":"available","modes":"Plan Mode, Always Ask, Bypass"}}
        catalog=lambda _: [{"id":"claude-sonnet-5-5","thinkingOptionIds":["medium","high"]}]
        for task,mode in [("development","bypassPermissions"),("review","plan")]:
            with self.subTest(task=task):
                out=resolve(WB,task,providers,catalog,only="claude/claude-sonnet-5-5",parent_provider="codex")
                self.assertEqual(out["settings"]["modeId"],mode)
        self.assertEqual(self.pick(WB,"development",only="claude",parent_provider="codex")["action"],"blocked")
        self.assertEqual(self.pick(WB,"development",parent_provider="codxe")["reason"],"parent-provider-unknown")

    def test_missing_paseo_keeps_cli_fallback_and_free_only_boundary(self):
        def command(args):
            if "--cwd" in args:
                return WB
            raise FileNotFoundError("paseo")
        with patch("workflow_route.json_command",side_effect=command), \
                patch("workflow_route.native_codex_models",return_value=models("codex")):
            args=["--cwd","~/wb","--task","development","--parent-provider","codex"]
            self.assertEqual(route(args,lambda *a:self.fail())["action"],"native-subagent")
            self.assertEqual(route(args+["--pool","free"],lambda *a:self.fail())["action"],"unavailable")

    def test_local_policy_parse_error_is_a_blocked_decision(self):
        with patch("workflow_route.json_command",side_effect=ValueError("bad policy")):
            result=route(["--cwd","~/wb","--task","development"],lambda *a:self.fail())
        self.assertEqual(result,{"action":"blocked","reason":"workspace-policy-unresolved"})

    def test_permission_cannot_be_verified_from_missing_readback(self):
        plan={"provider":"pi/stepfun/step-5","settings":{}}
        self.assertEqual(child_state(plan,{"Status":"running"})["action"],"unknown-permission-state")

    def test_explicit_model_in_same_scope(self):
        self.assertEqual(self.pick(WB,"development",only="codex/gpt-6-luna")["provider"],"codex/gpt-6-luna")
        self.assertEqual(self.pick(WB,"read",only="pi/stepfun/step-5")["action"],"blocked")
        self.assertEqual(self.pick(PERSONAL,"read",only="pi/stepfun/step-5")["tier"],3)
        self.assertEqual(self.pick(PERSONAL,"read",only="pi/stepfun-payg/step-5")["action"],"blocked")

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

    def test_free_only_never_uses_gift_credits(self):
        def catalog(args):
            if "--cwd" in args:
                return WB
            if "ls" in args:
                return [{"provider": "qoderclicn", "status": "available", "modes": "Default, Plan"}]
            return [{"id": "gfmodel", "description": "赠额"}]
        with patch("workflow_route.json_command", side_effect=catalog), \
                patch("workflow_route.gift_active", return_value=True), \
                patch("workflow_route.gift_retired", return_value=False):
            result = route(["--cwd", "/tmp/example", "--task", "read", "--pool", "free"],
                           lambda *a: self.fail("strict free probe should find no candidate"),
                           gift_probe=lambda *a: self.fail("gift must not run under --pool free"))
        self.assertEqual(result, {"action": "unavailable", "reason": "no-eligible-free-model"})

    def test_auto_pool_uses_the_authorized_gift_after_the_free_miss(self):
        calls = []
        def free(agent, mid):
            calls.append(("free", mid))
            return {"eligible": False}
        def gift(agent, mid):
            calls.append(("gift", mid))
            return {"eligible": True, "model": mid}
        for policy, scope in (({"rule": None}, "personal"), (WB, "workspace")):
            with self.subTest(scope=scope), \
                    patch("workflow_route.json_command", side_effect=inventory(policy, {"qoderclicn": ["gfmodel"]})), \
                    patch("workflow_route.gift_active", return_value=True), \
                    patch("workflow_route.gift_retired", return_value=False):
                calls.clear()
                result = route(["--cwd", "/tmp/example", "--task", "read"], free, gift_probe=gift)
            self.assertEqual(result["provider"], "qoderclicn/gfmodel")
            self.assertEqual(result["creditSource"], "gift")
            self.assertEqual(result["scope"], scope)
            self.assertEqual(result["tier"], 0)
            self.assertEqual([call[0] for call in calls], ["gift"])

    def test_free_pool_is_always_tried_before_the_gift_path(self):
        calls = []
        def free(agent, mid):
            calls.append(("free", mid))
            return {"eligible": True, "model": mid}
        def gift(agent, mid):
            calls.append(("gift", mid))
            self.fail("gift must not run when a strict free model qualifies")
        with patch("workflow_route.json_command", side_effect=inventory(
                {"rule": None}, {"codebuddy-code": ["hy4flash-free"]})), \
                patch("workflow_route.gift_active", return_value=True), \
                patch("workflow_route.gift_retired", return_value=False):
            result = route(["--cwd", "/tmp/example", "--task", "read"], free, gift_probe=gift)
        self.assertEqual(result["provider"], "codebuddy-code/hy4flash-free")
        self.assertEqual([call[0] for call in calls], ["free"])

    def test_paid_pool_never_uses_gift_credits(self):
        with patch("workflow_route.json_command", side_effect=inventory(
                {"rule": None}, {"codebuddy-code": ["hy4flash-free"]})), \
                patch("workflow_route.gift_active", return_value=True), \
                patch("workflow_route.gift_retired", return_value=False):
            result = route(["--cwd", "/tmp/example", "--task", "read", "--pool", "paid"],
                           lambda *a: {"eligible": False},
                           gift_probe=lambda *a: self.fail("gift must not run under --pool paid"))
        self.assertNotEqual(result.get("creditSource"), "gift")

    def test_explicit_gift_never_falls_back_to_another_provider(self):
        for pool, expected in (("auto", "qoder-gift-not-authorized"), ("free", "no-eligible-free-model")):
            with self.subTest(pool=pool), \
                    patch("workflow_route.json_command", side_effect=inventory(
                        WB, {"qoderclicn": ["gfmodel"], "codebuddy-code": ["hy4flash-free"]})), \
                    patch("workflow_route.gift_active", return_value=False), \
                    patch("workflow_route.gift_retired", return_value=False):
                result = route(["--cwd", "/tmp/example", "--task", "read", "--pool", pool,
                                "--model", "qoderclicn/gfmodel"],
                               lambda *a: self.fail("no free probe for an explicit gift model"),
                               gift_probe=lambda *a: self.fail("no gift probe without authorization"))
            self.assertEqual(result["reason"], expected)
            self.assertEqual(result["creditSource"], "gift")

    def test_explicit_gift_under_the_paid_pool_is_blocked(self):
        with patch("workflow_route.json_command", side_effect=inventory(
                WB, {"qoderclicn": ["gfmodel"]})), \
                patch("workflow_route.gift_active", return_value=True), \
                patch("workflow_route.gift_retired", return_value=False):
            result = route(["--cwd", "/tmp/example", "--task", "read", "--pool", "paid",
                            "--model", "qoderclicn/gfmodel"],
                           lambda *a: self.fail("no probe for an explicit gift model"),
                           gift_probe=lambda *a: self.fail("no gift probe under the paid pool"))
        self.assertEqual(result["reason"], "gift-credits-are-not-a-paid-pool")

    def test_gift_not_enabled_keeps_original_paid_behavior(self):
        def catalog(args):
            if "--cwd" in args:
                return WB
            if "ls" in args:
                return [{"provider": "codex", "status": "available", "modes": "Default Permissions, Auto-review"}]
            return [{"id": "gpt-6-luna", "thinkingOptionIds": ["medium"]}]
        with patch("workflow_route.json_command", side_effect=catalog), \
                patch("workflow_route.gift_active", return_value=False), \
                patch("workflow_route.gift_retired", return_value=False), \
                patch("workflow_route.native_codex_models", return_value=models("codex")):
            result = route(["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi"],
                           lambda *a: {"eligible": False},
                           gift_probe=lambda *a: self.fail("gift must not run when not enabled"))
        self.assertEqual(result["action"], "create-child")
        self.assertEqual(result["provider"], "codex/gpt-6-luna")

    def test_permission_wait_and_drift(self):
        plan={"provider":"codex/gpt-6-luna","settings":{"modeId":"auto-review","thinkingOptionId":"medium"}}
        row={"Status":"running","Mode":"auto-review","Provider":"codex","Thinking":"medium","Model":"gpt-6-luna","ParentAgentId":"parent","PendingPermissions":[]}
        self.assertEqual(child_state(plan,row,"parent")["action"],"running")
        self.assertEqual(child_state(plan,dict(row, Mode="full-access"),"parent")["action"],"settings-mismatch")
        self.assertEqual(child_state(plan,dict(row, PendingPermissions=[{"id":"request","tool":"Shell","command":"private"}]),"parent"),
                         {"action":"permission-pending","count":1,"requests":[{"id":"request","tool":"Shell"}]})
        self.assertEqual(child_state(plan,dict(row, ParentAgentId="other"),"parent")["action"],"wrong-owner")

    def test_route_create_child_carries_decision_label_and_stays_foreground(self):
        seen = []
        def record(result, task, trace):
            seen.append((result["action"], task))
            return "decision-1214"
        def catalog(args):
            if "--cwd" in args:
                return WB
            if "ls" in args:
                return [{"provider": "codex", **PROVIDERS["codex"]}]
            return [{"id": "gpt-6-luna", "thinkingOptionIds": ["medium"]}]
        argv = ["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi"]
        with patch("workflow_route.json_command", side_effect=catalog), \
                patch("workflow_route.gift_active", return_value=False), \
                patch("workflow_route.gift_retired", return_value=False):
            result = route(argv, lambda *a: {"eligible": False}, record=record)
        self.assertEqual(result["action"], "create-child")
        self.assertFalse(result["background"])
        self.assertEqual(result["decisionId"], "decision-1214")
        self.assertEqual(result["labels"]["rift.decision"], "decision-1214")
        self.assertEqual(seen, [("create-child", "read")])

    def test_legacy_decision_without_settings_is_not_a_false_pass(self):
        legacy = {"channel": "create-child", "provider": "codex/gpt-6-luna"}
        self.assertEqual(
            child_state(legacy, {"Status": "running", "PendingPermissions": []}),
            {"action": "invalid-decision", "reason": "decision-missing-settings"},
        )
        self.assertEqual(
            child_state({"provider": "codex/gpt-6-luna"}, {"PendingPermissions": []}),
            {"action": "invalid-decision", "reason": "decision-missing-settings"},
        )


QODER_MODES = "Default, Bypass Permissions"


def thinking_catalog(policy, host_rows):
    """Offline stand-in whose model rows carry live thinking levels."""
    def command(args):
        if "--cwd" in args:
            return policy
        if "ls" in args:
            return [{"provider": host, "status": "available",
                     "modes": {"qoderclicn": QODER_MODES,
                               "codex": "Default Permissions, Auto-review"}.get(
                         host, "Always Ask, Accept Edits, Auto")}
                    for host in host_rows]
        return host_rows.get(args[-2], [])
    return command


def free_rows(levels, default="high"):
    row = {"id": "hy4flash-free", "thinkingOptionIds": levels, "description": "0x Credit"}
    if levels and default:
        row["defaultThinkingOptionId"] = default
    return [row]


class ThinkingAdaptationTests(unittest.TestCase):
    """Free and gift candidates adapt the requested thinking level; paid keeps it."""

    def route_free(self, policy, host_rows, argv, probe, record=None, active=False, gift_probe=None):
        with patch("workflow_route.json_command",
                   side_effect=thinking_catalog(policy, host_rows)), \
                patch("workflow_route.gift_active", return_value=active), \
                patch("workflow_route.gift_retired", return_value=False):
            return route(argv, probe, record=record, gift_probe=gift_probe)

    def test_explicit_thinking_falls_back_to_free_model_default(self):
        calls = []
        probe = lambda agent, mid: calls.append(mid) or {"eligible": True, "model": mid}
        result = self.route_free({"rule": None}, {"codebuddy-code": free_rows(["high"])},
                                 ["--cwd", "/tmp/example", "--task", "read", "--pool", "free",
                                  "--thinking", "medium"], probe)
        self.assertEqual(result["provider"], "codebuddy-code/hy4flash-free")
        self.assertEqual(result["settings"]["thinkingOptionId"], "high")
        self.assertEqual(calls, ["hy4flash-free"])

    def test_free_thinking_omitted_when_model_default_is_invalid(self):
        probe = lambda *a: {"eligible": True, "model": a[1]}
        for levels, default in (([], None), (["high", "enabled"], "low")):
            with self.subTest(levels=levels, default=default):
                result = self.route_free({"rule": None},
                                         {"codebuddy-code": free_rows(levels, default)},
                                         ["--cwd", "/tmp/example", "--task", "read",
                                          "--pool", "free", "--thinking", "medium"], probe)
                self.assertEqual(result["action"], "create-child")
                self.assertNotIn("thinkingOptionId", result["settings"])

    def test_gift_thinking_follows_supported_level(self):
        rows = [{"id": "gfmodel", "thinkingOptionIds": ["high"], "defaultThinkingOptionId": "high"}]
        gift = lambda agent, mid: {"eligible": True, "model": mid}
        result = self.route_free(WB, {"qoderclicn": rows},
                                 ["--cwd", "~/wb", "--task", "read", "--thinking", "medium"],
                                 lambda *a: self.fail("free probe not expected"),
                                 active=True, gift_probe=gift)
        self.assertEqual(result["provider"], "qoderclicn/gfmodel")
        self.assertEqual(result["creditSource"], "gift")
        self.assertEqual(result["settings"]["thinkingOptionId"], "high")

    def test_paid_fallback_keeps_requested_thinking(self):
        rows = [{"id": "gpt-6-luna", "thinkingOptionIds": ["low", "high"]}]
        result = self.route_free(WB, {"codex": rows},
                                 ["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi",
                                  "--thinking", "medium"], lambda *a: {"eligible": False})
        self.assertEqual(result["action"], "unavailable")

    def test_trace_records_free_attempts_before_paid_fallback(self):
        seen = {}
        def record(result, task, trace):
            seen["trace"] = trace
            return "decision-1214b"
        def probe(agent, mid):
            return {"eligible": False, "reason": "model-queued", "cooldownSeconds": 300}
        rows = free_rows(["high"]) + [{"id": "gpt-6-luna", "thinkingOptionIds": ["medium"]}]
        result = self.route_free(WB, {"codebuddy-code": rows, "codex": rows[1:]},
                                 ["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi"],
                                 probe, record=record)
        self.assertEqual(result["provider"], "codex/gpt-6-luna")
        trace = seen["trace"]
        self.assertEqual(trace["status"], "paid-fallback")
        entry = next(c for c in trace["candidates"]
                     if c.get("model") == "codebuddy-code/hy4flash-free")
        self.assertEqual(entry["stage"], "free")
        self.assertFalse(entry["eligible"])
        self.assertEqual(entry["reason"], "model-queued")
        self.assertEqual(entry["cooldownSeconds"], 300)
        self.assertFalse(entry["cached"])
        self.assertEqual(entry["thinking"], "high")
        self.assertEqual(entry["thinkingSource"], "model-default")

    def test_trace_records_selected_free_candidate_and_cache(self):
        seen = {}
        def record(result, task, trace):
            seen["trace"] = trace
            return "decision-1214c"
        def probe(agent, mid):
            return {"eligible": True, "model": mid, "cached": True}
        result = self.route_free({"rule": None}, {"codebuddy-code": free_rows(["high"])},
                                 ["--cwd", "/tmp/example", "--task", "read", "--pool", "free",
                                  "--thinking", "medium"], probe, record=record)
        self.assertEqual(result["provider"], "codebuddy-code/hy4flash-free")
        trace = seen["trace"]
        self.assertEqual(trace["status"], "selected")
        entry = next(c for c in trace["candidates"]
                     if c.get("model") == "codebuddy-code/hy4flash-free")
        self.assertTrue(entry["eligible"])
        self.assertTrue(entry["cached"])
        self.assertEqual(entry["thinking"], "high")
        self.assertEqual(entry["thinkingSource"], "model-default")

    def test_trace_records_skipped_candidates_with_reason_codes(self):
        seen = {}
        def record(result, task, trace):
            seen["trace"] = trace
            return "decision-1214d"
        rows = [{"id": "other", "description": "0x Credit"}]
        result = self.route_free(WB, {"codebuddy-code": rows,
                                      "codex": [{"id": "gpt-6-luna", "thinkingOptionIds": ["medium"]}]},
                                 ["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi"],
                                 lambda *a: self.fail("probe not expected"), record=record)
        self.assertEqual(result["provider"], "codex/gpt-6-luna")
        entry = next(c for c in seen["trace"]["candidates"]
                     if c.get("model") == "codebuddy-code/hy4flash-free")
        self.assertEqual(entry["skipped"], "model-not-listed")
        self.assertEqual(seen["trace"]["status"], "paid-fallback")


class AmdCandidateTests(unittest.TestCase):
    def command(self, policy):
        def run(args):
            if "--cwd" in args:
                return policy
            if "ls" in args:
                return [{"provider": "opencode", "status": "available", "modes": "Build, Plan"}]
            return [{"id": "amd-token-factory/DeepSeek-V4.1-Flash", "thinkingOptionIds": []}]
        return run

    def test_amd_models_are_registered_candidates_gated_by_public_input(self):
        model = "amd-token-factory/DeepSeek-V4.1-Flash"
        with patch("workflow_route.json_command", side_effect=self.command({"rule": None})):
            blocked = route(["--cwd", "/tmp/example", "--task", "read", "--pool", "free",
                             "--model", model], lambda *a: self.fail("probe before public input"))
        self.assertEqual(blocked, {"action": "blocked", "reason": "public-input-required"})

    def test_amd_probe_with_nonzero_cost_is_billing_unverified_not_unknown_model(self):
        from workflow_route import route
        calls = []
        def probe(agent, mid):
            calls.append((agent, mid))
            return {"eligible": False, "reason": "opencode-billing-unverified"}
        with patch("workflow_route.json_command", side_effect=self.command({"rule": None})):
            result = route(["--cwd", "/tmp/example", "--task", "read", "--pool", "free",
                            "--public-input", "--model", "amd-token-factory/DeepSeek-V4.1-Flash"], probe)
        self.assertEqual(result.get("reason"), "no-eligible-free-model")
        self.assertEqual(calls, [("opencode", "amd-token-factory/DeepSeek-V4.1-Flash")])


class ReceiptMatchTests(unittest.TestCase):
    """A receipt only selects its own model: eligible is True and model matches."""

    def route_free(self, policy, host_rows, argv, probe, record=None, active=False, gift_probe=None):
        with patch("workflow_route.json_command",
                   side_effect=thinking_catalog(policy, host_rows)), \
                patch("workflow_route.gift_active", return_value=active), \
                patch("workflow_route.gift_retired", return_value=False):
            return route(argv, probe, record=record, gift_probe=gift_probe)

    def test_free_rejects_a_receipt_for_a_different_model(self):
        result = self.route_free({"rule": None}, {"codebuddy-code": free_rows(["high"])},
                                 ["--cwd", "/tmp/example", "--task", "read", "--pool", "free"],
                                 lambda *a: {"eligible": True, "model": "other-model"})
        self.assertEqual(result, {"action": "unavailable", "reason": "no-eligible-free-model"})

    def test_gift_rejects_a_receipt_for_a_different_model(self):
        rows = [{"id": "gfmodel", "thinkingOptionIds": ["high"], "defaultThinkingOptionId": "high"}]
        result = self.route_free(WB, {"qoderclicn": rows,
                                      "codex": [{"id": "gpt-6-luna", "thinkingOptionIds": ["medium"]}]},
                                 ["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi"],
                                 lambda *a: self.fail("free probe not expected"),
                                 active=True,
                                 gift_probe=lambda *a: {"eligible": True, "model": "other"})
        self.assertEqual(result["provider"], "codex/gpt-6-luna")
        self.assertNotEqual(result.get("creditSource"), "gift")


class PersonalTraceTests(ThinkingAdaptationTests):
    """Free-candidate trace carries only whitelisted enums and bounded counters."""

    def trace_for(self, probe):
        seen = {}
        def record(result, task, trace):
            seen["trace"] = trace
            return "decision-trace"
        rows = free_rows(["high"]) + [{"id": "gpt-6-luna", "thinkingOptionIds": ["medium"]}]
        result = self.route_free(WB, {"codebuddy-code": rows, "codex": rows[1:]},
                                 ["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi"],
                                 probe, record=record)
        self.assertEqual(result["provider"], "codex/gpt-6-luna")
        entry = next(c for c in seen["trace"]["candidates"]
                     if c.get("model") == "codebuddy-code/hy4flash-free")
        return entry

    def test_trace_whitelists_account_action_and_clamps_probe_attempts(self):
        entry = self.trace_for(lambda agent, mid: {
            "eligible": False, "reason": "account-quota", "account_action": "switched",
            "probeAttempts": 9, "rawError": "secret@account", "account": "private"})
        self.assertEqual(entry["account_action"], "switched")
        self.assertEqual(entry["accountAction"], "switched")
        self.assertEqual(entry["probeAttempts"], 2)
        self.assertFalse(entry["eligible"])
        self.assertNotIn("rawError", entry)
        self.assertNotIn("account", entry)

    def test_trace_ignores_unknown_account_action(self):
        entry = self.trace_for(lambda agent, mid: {
            "eligible": False, "reason": "account-quota",
            "account_action": "raw-error-with-account-name"})
        self.assertNotIn("accountAction", entry)
        self.assertEqual(entry["reason"], "account-quota")

    def test_trace_never_marks_wrong_model_eligible(self):
        entry = self.trace_for(lambda agent, mid: {
            "eligible": True, "model": "some-other-model"})
        self.assertFalse(entry["eligible"])

    def test_trace_distinguishes_missing_receipt(self):
        entry = self.trace_for(lambda agent, mid: None)
        self.assertEqual(entry["reason"], "receipt-missing")
        self.assertFalse(entry["eligible"])

    def test_trace_rejects_unknown_reason_and_invalid_field_types(self):
        entry = self.trace_for(lambda agent, mid: {
            "eligible": False, "reason": "raw HTTP 429 secret@account",
            "cooldownSeconds": -5, "cacheRemaining": "300",
            "account_action": ["switched"], "probeAttempts": {"n": 1}})
        self.assertNotIn("reason", entry)
        self.assertNotIn("cooldownSeconds", entry)
        self.assertNotIn("cacheRemaining", entry)
        self.assertNotIn("account_action", entry)
        self.assertNotIn("accountAction", entry)
        self.assertNotIn("probeAttempts", entry)

    def test_trace_accepts_actual_account_action_enums(self):
        for action in ("rsw-unavailable", "login-required", "unauthorized",
                       "gift-slot-not-authorized", "can-switch"):
            with self.subTest(action=action):
                entry = self.trace_for(lambda agent, mid, a=action: {
                    "eligible": False, "reason": "account-quota", "account_action": a})
                self.assertEqual(entry["account_action"], action)

    def test_gift_receipt_without_probe_attempts_omits_counter(self):
        seen = {}
        def record(result, task, trace):
            seen["trace"] = trace
            return "decision-gift"
        rows = [{"id": "gfmodel", "thinkingOptionIds": ["high"], "defaultThinkingOptionId": "high"}]
        self.route_free(WB, {"qoderclicn": rows},
                        ["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi"],
                        lambda *a: self.fail("free probe not expected"),
                        active=True, record=record,
                        gift_probe=lambda *a: {"eligible": True, "model": "gfmodel"})
        entry = next(c for c in seen["trace"]["candidates"] if c.get("stage") == "gift")
        self.assertNotIn("probeAttempts", entry)

    def test_trace_records_non_zero_rate_skip(self):
        seen = {}
        def record(result, task, trace):
            seen["trace"] = trace
            return "decision-rate"
        rows = [{"id": "hy4flash-free", "description": "0.5x Credit",
                 "thinkingOptionIds": ["high"], "defaultThinkingOptionId": "high"},
                {"id": "gpt-6-luna", "thinkingOptionIds": ["medium"]}]
        result = self.route_free(WB, {"codebuddy-code": rows[:1], "codex": rows[1:]},
                                 ["--cwd", "~/wb", "--task", "read", "--parent-provider", "pi"],
                                 lambda *a: self.fail("probe must not run for a paid rate"),
                                 record=record)
        self.assertEqual(result["provider"], "codex/gpt-6-luna")
        entry = next(c for c in seen["trace"]["candidates"]
                     if c.get("model") == "codebuddy-code/hy4flash-free")
        self.assertEqual(entry["skipped"], "non-zero-rate")

    def test_trace_keeps_cooling_and_unverified_reasons_on_paid_fallback(self):
        for reason in ("account-cooling", "gift-receipt-unverified"):
            with self.subTest(reason=reason):
                entry = self.trace_for(lambda agent, mid, r=reason: {
                    "eligible": False, "reason": r})
                self.assertEqual(entry["reason"], reason)
        unknown = self.trace_for(lambda agent, mid: {
            "eligible": False, "reason": "unlisted-reason-code"})
        self.assertNotIn("reason", unknown)


class DecisionAttributionTests(unittest.TestCase):
    """A decision owns only the child whose rift.decision label matches exactly."""

    PLAN = {"decisionId": "d1", "provider": "pi/stepfun/step-5",
            "settings": {"thinkingOptionId": "high"}}
    ROW = {"Id": "child-1", "Status": "running", "Provider": "pi", "Model": "stepfun/step-5",
           "Thinking": "high", "ParentAgentId": "parent", "PendingPermissions": []}

    def plan(self, **extra):
        return dict(self.PLAN, **extra)

    def row(self, **extra):
        return dict(self.ROW, **extra)

    def state(self, plan=None, row=None, labels=None):
        return child_state(plan or self.plan(), row or self.row(), "parent", labels)

    def test_matching_decision_label_is_accepted(self):
        state = self.state(labels={"rift.decision": "d1"})
        self.assertEqual(state["action"], "running")

    def test_missing_decision_label_is_a_mismatch(self):
        state = self.state()
        self.assertEqual(state["action"], "decision-mismatch")
        self.assertFalse(state["matched"])

    def test_wrong_decision_label_is_a_mismatch(self):
        state = self.state(labels={"rift.decision": "other"})
        self.assertEqual(state["action"], "decision-mismatch")
        self.assertFalse(state["matched"])

    def test_invalid_decision_label_is_a_mismatch(self):
        for value in (None, 17, ["d1"], {"id": "d1"}):
            with self.subTest(value=value):
                state = self.state(labels={"rift.decision": value})
                self.assertEqual(state["action"], "decision-mismatch")

    def test_legacy_plan_without_decision_id_stays_compatible(self):
        legacy = {"provider": "pi/stepfun/step-5", "settings": {"thinkingOptionId": "high"}}
        state = self.state(plan=legacy)
        self.assertEqual(state["action"], "running")

    def test_empty_decision_id_is_treated_as_legacy(self):
        state = self.state(plan=self.plan(decisionId=""))
        self.assertEqual(state["action"], "running")

    def test_parent_ownership_still_wins_over_the_decision_label(self):
        state = self.state(row=self.row(ParentAgentId="other"))
        self.assertEqual(state["action"], "wrong-owner")

    def test_labels_are_taken_from_the_inspected_row_when_present(self):
        import workflow_route
        row = self.row(Labels={"rift.decision": "d1"})
        self.assertEqual(workflow_route.child_labels(row, "child-1", "d1"),
                         {"rift.decision": "d1"})

    def test_lowercase_labels_key_is_accepted(self):
        import workflow_route
        row = self.row(labels={"rift.decision": "d1"})
        self.assertEqual(workflow_route.child_labels(row, "child-1", "d1"),
                         {"rift.decision": "d1"})

    def test_decision_label_is_read_from_the_agent_listing_when_inspect_omits_it(self):
        import workflow_route
        listing = [{"id": "child-1", "labels": {"rift.decision": "d1"}}]
        with patch("workflow_route.json_command", side_effect=self.commands(listing)):
            labels = workflow_route.child_labels(self.row(), "child-1", "d1")
        self.assertEqual(labels, {"rift.decision": "d1"})

    def test_listing_entry_for_another_agent_is_not_trusted(self):
        import workflow_route
        listing = [{"id": "child-2", "labels": {"rift.decision": "d1"}}]
        with patch("workflow_route.json_command", side_effect=self.commands(listing)):
            labels = workflow_route.child_labels(self.row(), "child-1", "d1")
        self.assertEqual(labels, {})

    def test_listing_is_queried_with_the_exact_decision_label(self):
        import workflow_route
        seen = []
        def command(args):
            seen.append(args)
            return []
        with patch("workflow_route.json_command", side_effect=command):
            workflow_route.child_labels(self.row(), "child-1", "d1")
        self.assertIn("--label", seen[0])
        self.assertIn("rift.decision=d1", seen[0])
        self.assertIn("--global", seen[0])
        self.assertIn("--all", seen[0])

    def commands(self, listing):
        def command(args):
            if "agent" in args and "ls" in args:
                return listing
            return self.row()
        return command


class ChildReceiptAttributionTests(unittest.TestCase):
    """The receipt names the inspected child, not the parent session."""

    def test_receipt_records_the_inspected_child_id(self):
        import workflow_route
        plan = {"decisionId": "d1", "provider": "pi/stepfun/step-5",
                "settings": {"thinkingOptionId": "high"}}
        row = {"Id": "child-9", "Status": "running", "Provider": "pi", "Model": "stepfun/step-5",
               "Thinking": "high", "ParentAgentId": "parent", "PendingPermissions": [],
               "Labels": {"rift.decision": "d1"}}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"XDG_STATE_HOME": str(Path(tmp) / "state"),
                                        "PASEO_AGENT_ID": "parent-session"}), \
                patch.object(workflow_route, "json_command", return_value=row):
            receipt = workflow_route.child_receipt(plan, row, {"action": "running"}, "child-9")
        self.assertEqual(receipt["childId"], "child-9")
        self.assertTrue(receipt["matched"])

    def test_receipt_is_not_matched_for_a_decision_mismatch(self):
        import workflow_route
        plan = {"decisionId": "d1", "provider": "pi/stepfun/step-5",
                "settings": {"thinkingOptionId": "high"}}
        row = {"Id": "child-9", "Status": "running", "Provider": "pi", "Model": "stepfun/step-5",
               "Thinking": "high", "ParentAgentId": "parent", "PendingPermissions": []}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"XDG_STATE_HOME": str(Path(tmp) / "state"),
                                        "PASEO_AGENT_ID": "parent-session"}), \
                patch.object(workflow_route, "json_command", return_value=row):
            receipt = workflow_route.child_receipt(
                plan, row, {"action": "decision-mismatch", "matched": False}, "child-9")
        self.assertFalse(receipt["matched"])
