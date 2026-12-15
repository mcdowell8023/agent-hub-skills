"""Offline contracts for ordered, explicitly approved personal-plan routing."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dispatch_catalog import CATALOG
import dispatch_control
import dispatch_grants
import workflow_route as routing


WB = {"rule": "wb-free-pool-only", "allow": {"upstreams": ["codex"], "freePool": True},
      "fallback": {"upstream": "codex"}}
LEGACY = "pi/stepfun/step-router-v1"
MODELS = {
    "plan-a": {"provider": "pi", "id": "stepfun/step-5", "usage": "personal"},
    "plan-b": {"provider": "minimax-code", "id": "minimax-fast", "usage": "personal"},
    "plan-c": {"provider": "minimax-code", "id": "minimax-deepseek", "usage": "personal"},
    "plan-d": {"provider": "codebuddy-code", "id": "hy4flash", "usage": "personal"},
    "step-router": {"provider": "pi", "id": "stepfun/step-router-v1", "usage": "personal",
                    "variableModel": True},
    "codex-read": {"provider": "codex", "id": "gpt-6-luna", "usage": "upstream"},
}


class PlanRouteTests(unittest.TestCase):
    def setUp(self):
        patchers = [patch.multiple(CATALOG, free=[], gift=[],
                                   plan_keys=list(MODELS)[:4] + ["step-router"],
                                   legacy_plan_key="step-router")]
        for key, row in MODELS.items():
            row = deepcopy(row)
            patchers.extend([
                patch.dict(CATALOG.models, {key: row}),
                patch.dict(CATALOG.by_name, {(row["provider"], row["id"]): key}),
                patch.dict(CATALOG.by_id, {row["id"]: key}),
            ])
        patchers.extend([
            patch.dict(CATALOG.rank, {"plan-a": 3, "plan-b": 1, "plan-c": 2,
                                      "plan-d": 1, "step-router": 1}),
            patch.dict(CATALOG.providers, {
                "pi": {"billing": "personal", "wallet": "pi/stepfun", "hosts": [], "modes": [],
                       "planEndpoint": {"upstream": "stepfun",
                                        "baseUrls": ["https://api.stepfun.com/step_plan"]}},
                "minimax-code": {"billing": "personal", "wallet": "minimax-code", "hosts": [],
                                 "modes": [["Bypass Permissions", "bypassPermissions"]]},
                "codebuddy-code": {"billing": "personal", "wallet": "codebuddy-code", "hosts": [],
                                   "modes": [["Full Access", "fullAccess"]]},
            }),
            patch.object(routing, "gift_active", return_value=True),
            patch.object(routing, "gift_retired", return_value=False),
            patch.object(routing, "codex_exhaustion", return_value=None),
            patch.object(routing, "detect_parent", return_value="codex"),
            patch.object(dispatch_grants, "plan_grant_details", create=True, return_value=None),
            patch.dict(os.environ, {"PASEO_AGENT_ID": ""}),
        ])
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        endpoint_dir = tempfile.TemporaryDirectory()
        self.addCleanup(endpoint_dir.cleanup)
        Path(endpoint_dir.name, "models.json").write_text(json.dumps({"providers": {"stepfun": {
            "baseUrl": "https://api.stepfun.com/step_plan"}}}))
        env = patch.dict(os.environ, {"PI_CODING_AGENT_DIR": endpoint_dir.name})
        env.start()
        self.addCleanup(env.stop)
        self.calls = []
        self.trace = {}
        self.inventory_rows = {
            "pi": [{"id": "stepfun/step-5", "thinkingOptionIds": ["high"]},
                   {"id": "stepfun/step-router-v1", "thinkingOptionIds": ["high"]}],
            "minimax-code": [{"id": "minimax-fast", "thinkingOptionIds": ["high"]},
                             {"id": "minimax-deepseek", "thinkingOptionIds": ["low"]}],
            "codebuddy-code": [{"id": "hy4flash", "thinkingOptionIds": ["high"]}],
            "codex": [{"id": "gpt-6-luna", "thinkingOptionIds": ["medium"]}],
        }
        self.provider_rows = {
            "pi": {"status": "available", "modes": "Default"},
            "minimax-code": {"status": "available", "modes": "Full Access"},
            "codebuddy-code": {"status": "available", "modes": "Full Access"},
            "codex": {"status": "available", "modes": "Full Access"},
        }

    def grant(self, models, kind="plan-v2", workspace_id="workspace-1"):
        return {"kind": kind, "models": models, "workspace_id": workspace_id}

    def spec(self, key):
        return CATALOG.spec(key)

    def command(self, args):
        if "--cwd" in args:
            return WB
        if "ls" in args:
            return [dict(provider=name, **row) for name, row in self.provider_rows.items()]
        return deepcopy(self.inventory_rows.get(args[-2], []))

    def run_route(self, details=None, extra=(), task="read", record=True):
        dispatch_grants.plan_grant_details.return_value = details
        def record_decision(result, task, trace):
            self.trace.update(deepcopy(trace))
            return "synthetic"
        with patch.object(routing, "json_command", side_effect=self.command):
            return routing.route(["--cwd", "~/wb/projects/test", "--task", task, *extra],
                                 lambda *a: self.fail("strict free pool is empty"),
                                 record=record_decision if record else None)

    def test_mixed_plan_order_skips_unavailable_mode_and_thinking(self):
        details = self.grant([self.spec("plan-a"), self.spec("plan-b"),
                              self.spec("plan-c"), self.spec("plan-d")])
        self.provider_rows["pi"]["status"] = "unavailable"
        result = self.run_route(details, extra=["--thinking", "high"])
        self.assertEqual(result["provider"], self.spec("plan-d"), result)
        self.assertEqual(result["priority"], "personal-plan")
        self.assertEqual(result["grantTrigger"], "post-free")
        self.assertEqual(result["tier"], 1)
        self.assertEqual(result["planWorkspaceId"], "workspace-1")
        skipped = [row for row in self.trace["candidates"] if row["stage"] == "personal-plan"]
        self.assertEqual([row["skipped"] for row in skipped],
                         ["provider-not-available", "compatible-mode-not-listed",
                          "thinking-not-supported"])
        self.assertEqual(self.trace["status"], "personal-plan-selected")
        self.assertEqual(self.trace["tier"], 1)
        self.assertEqual(self.trace["provider"], self.spec("plan-d"))

    def test_missing_models_fall_back_to_original_wb_route(self):
        self.inventory_rows["codebuddy-code"] = []
        result = self.run_route(self.grant([self.spec("plan-d")]),
                                extra=["--work-item", "TEST-1"])
        self.assertEqual(result["provider"], "codex/gpt-6-luna", result)
        dispatch_grants.plan_grant_details.assert_called_once_with(work_item="TEST-1", cwd="~/wb/projects/test")
        self.assertNotIn("scope", self.trace)
        self.assertNotIn("account", self.trace)
        self.assertNotIn("session", self.trace)

    def test_explicit_model_never_downgrades_to_another_plan_or_subscription(self):
        details = self.grant([self.spec("plan-b"), self.spec("plan-d")])
        result = self.run_route(details, extra=["--model", "plan-d"])
        self.assertEqual(result["provider"], self.spec("plan-d"), result)
        self.inventory_rows["codebuddy-code"] = []
        result = self.run_route(details, extra=["--model", "plan-d"])
        self.assertEqual(result["action"], "unavailable", result)
        self.assertNotEqual(result.get("provider"), "codex/gpt-6-luna")

    def test_revoked_grant_cannot_select_any_plan(self):
        result = self.run_route(None, extra=["--work-item", "TEST-1"])
        self.assertEqual(result["provider"], "codex/gpt-6-luna", result)
        result = self.run_route(None, extra=["--work-item", "TEST-1", "--model", "plan-d"])
        self.assertEqual(result["reason"], "workspace-model-not-authorized", result)

    def test_approval_does_not_cross_work_item_or_directory(self):
        def exact(work_item=None, cwd=None):
            return self.grant([self.spec("plan-d")]) if (work_item, cwd) == (
                "TEST-1", "~/wb/projects/test") else None
        with patch.object(dispatch_grants, "plan_grant_details", side_effect=exact):
            selected = self.run_route(extra=["--work-item", "TEST-1"])
            other_item = self.run_route(extra=["--work-item", "TEST-2"])
            other_dir = routing.route(
                ["--cwd", "~/wb/projects/other", "--task", "read", "--work-item", "TEST-1"],
                lambda *a: self.fail("strict free pool is empty"))
        self.assertEqual(selected["provider"], self.spec("plan-d"))
        self.assertEqual(other_item["provider"], "codex/gpt-6-luna")
        self.assertEqual(other_dir["provider"], "codex/gpt-6-luna")

    def test_legacy_v1_receipt_and_error_codes_are_preserved(self):
        details = self.grant([LEGACY], kind="step-plan-v1")
        result = self.run_route(details)
        self.assertEqual(result["provider"], LEGACY)
        self.assertEqual(result["priority"], "step-plan")
        self.assertEqual(result["stepPlanWorkspaceId"], "workspace-1")
        self.assertEqual(self.trace["status"], "step-plan-selected")
        result = self.run_route(details, extra=["--model", LEGACY], task="review")
        self.assertEqual(result["reason"], "step-plan-not-authorized-for-review")
        result = self.run_route(details, extra=["--model", LEGACY, "--pool", "paid"])
        self.assertEqual(result["reason"], "step-plan-not-authorized-for-paid-pool")

    def test_v1_requires_exact_legacy_model_evidence(self):
        missing = self.run_route({"kind": "step-plan-v1", "workspace_id": "workspace-1"})
        self.assertEqual(missing["provider"], "codex/gpt-6-luna", missing)
        wrong = self.run_route(self.grant([self.spec("plan-d")], kind="step-plan-v1"))
        self.assertEqual(wrong["provider"], "codex/gpt-6-luna", wrong)
        real = self.run_route({"kind": "step-plan-v1", "model": LEGACY,
                               "workspace_id": "workspace-1"})
        self.assertEqual(real["provider"], LEGACY, real)

    def test_disabled_legacy_key_does_not_disable_other_plan_candidates(self):
        with patch.object(CATALOG, "legacy_plan_key", None):
            legacy = self.run_route(self.grant([LEGACY], kind="step-plan-v1"))
            self.assertEqual(legacy["provider"], "codex/gpt-6-luna", legacy)
            current = self.run_route(self.grant([self.spec("plan-d")]))
            self.assertEqual(current["provider"], self.spec("plan-d"), current)

    def test_v2_review_paid_and_tier_constraints_are_not_relaxed(self):
        details = self.grant([self.spec("plan-a"), self.spec("plan-d")])
        review = self.run_route(details, task="review")
        self.assertNotEqual(review.get("provider"), self.spec("plan-a"))
        self.assertNotEqual(review.get("provider"), self.spec("plan-d"))
        paid = self.run_route(details, extra=["--model", "plan-d", "--pool", "paid"])
        self.assertEqual(paid["reason"], "personal-plan-not-authorized-for-paid-pool", paid)
        wrong_tier = self.run_route(details, extra=["--tier", "2"])
        self.assertEqual(wrong_tier["reason"], "workspace-model-not-authorized", wrong_tier)
        explicit_wrong_tier = self.run_route(details, extra=["--model", "plan-d", "--tier", "2"])
        self.assertEqual(explicit_wrong_tier["reason"], "workspace-model-not-authorized",
                         explicit_wrong_tier)

    def test_granted_spec_must_match_catalog_prefix_and_endpoint_exactly(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PI_CODING_AGENT_DIR": tmp}):
            Path(tmp, "models.json").write_text(json.dumps({"providers": {"stepfun": {
                "baseUrl": "https://api.stepfun.com/step_plan"}}}))
            wrong_prefix = self.run_route(self.grant(["pi-alias/stepfun/step-5"]))
            self.assertEqual(wrong_prefix["provider"], "codex/gpt-6-luna", wrong_prefix)
            Path(tmp, "models.json").write_text(json.dumps({"providers": {"stepfun": {
                "baseUrl": "https://api.stepfun.com/payg"}}}))
            wrong_endpoint = self.run_route(self.grant([self.spec("plan-a")]))
            self.assertEqual(wrong_endpoint["provider"], "codex/gpt-6-luna", wrong_endpoint)
            skipped = [row for row in self.trace["candidates"] if row["stage"] == "personal-plan"]
            self.assertEqual(skipped[0]["skipped"], "model-not-listed")

    def test_unknown_or_non_personal_grant_entries_are_ignored(self):
        details = self.grant(["pi/stepfun/not-listed", self.spec("codex-read"), self.spec("plan-d")])
        result = self.run_route(details)
        self.assertEqual(result["provider"], self.spec("plan-d"), result)
        self.assertEqual([row["model"] for row in self.trace.get("candidates", [])
                          if row["stage"] == "personal-plan"], [])

    def test_record_whitelist_keeps_priority_tier_provider_but_not_private_fields(self):
        trace = {"status": "personal-plan-selected", "priority": "personal-plan", "tier": 2,
                 "provider": self.spec("plan-c"), "scope": "private scope", "account": "private",
                 "sessionId": "private", "candidates": []}
        safe = dispatch_control.safe_trace(trace)
        self.assertEqual(safe["priority"], "personal-plan")
        self.assertEqual(safe["tier"], 2)
        self.assertEqual(safe["provider"], self.spec("plan-c"))
        for field in ("scope", "account", "sessionId"):
            self.assertNotIn(field, safe)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "HOME": tmp, "XDG_STATE_HOME": str(Path(tmp, "state"))}):
            result = {"action": "create-child", "scope": "workspace", "provider": self.spec("plan-c"),
                      "settings": {}, "tier": 2, "priority": "personal-plan", "grantTrigger": "post-free"}
            identifier = dispatch_control.record_decision(result, "read", dict(trace, candidates=[{
                "stage": "personal-plan", "model": self.spec("plan-d"), "skipped": "model-not-listed"}]))
            path = Path(tmp, "state").rglob(identifier + ".json")
            row = json.loads(next(path).read_text())
        self.assertEqual(row["priority"], "personal-plan")
        self.assertEqual(row["free"]["provider"], self.spec("plan-c"))
        self.assertNotIn("scope", row["free"])
        self.assertNotIn("account", row["free"])
        self.assertNotIn("sessionId", row["free"])


if __name__ == "__main__":
    unittest.main()
