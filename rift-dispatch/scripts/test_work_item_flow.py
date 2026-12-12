"""Policy-bound end-to-end smoke without a live authorization or model call."""
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import dispatch_grants
from dispatch_catalog import CATALOG
from dispatch_control import record_decision
import workflow_route


class WorkItemFlow(unittest.TestCase):
    def test_free_then_verified_exhaustion_then_grant_and_closeout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "HOME": tmp, "XDG_STATE_HOME": str(Path(tmp) / "state")
        }):
            target = Path(tmp) / "wb" / "project"
            target.mkdir(parents=True)
            allow = {"rule": "wb-free-pool-only", "allow": {"upstreams": ["codex"], "freePool": True},
                     "fallback": {"upstream": "codex"}}
            first = CATALOG.models[CATALOG.free[0]]
            personal_key = CATALOG.tasks["development"]
            tier = personal_key["personalTier"]
            chosen = next(k for k in CATALOG.tiers[tier] if CATALOG.providers[CATALOG.models[k]["provider"]]["wallet"] == "minimax-code")
            personal = CATALOG.models[chosen]
            rows = {CATALOG.hosts(first["provider"])[0]: [first], personal["provider"]: [personal]}
            def inventory(args):
                if "--cwd" in args:
                    return allow
                if "ls" in args:
                    return [{"provider": name, "status": "available", "modes": "Default, Always Ask"} for name in rows]
                return [{"id": model["id"], "description":"0x Credit"} for model in rows.get(args[-2], [])]
            acct = {"type":"chatgpt", "planType":"pro", "email":"fixture@example.invalid"}
            evidence = (acct, {"rateLimits": {"limitId":"codex","rateLimitReachedType":"rate_limit_reached",
                        "primary":{"usedPercent":100, "resetsAt":int(time.time())+3600}}}, acct)
            args = ["--cwd",str(target),"--task","development","--work-item","TEST-1","--pool","paid"]
            with patch.object(workflow_route, "json_command", side_effect=inventory), \
                 patch.object(dispatch_grants, "_codex_snapshot", return_value=evidence) as quota:
                def verified(agent, model):
                    return {"eligible":True, "model":model}
                def rejected(agent, model):
                    return {"eligible":False, "reason":"unavailable"}
                free = workflow_route.route(args, verified, record_decision)
                self.assertEqual(free["tier"], 0)
                quota.assert_not_called()
                self.assertEqual(workflow_route.route(args, rejected)["reason"], "work-item-grant-required")
                grant_args = ["--work-item","TEST-1","--cwd",str(target)]
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(dispatch_grants.main(["grant",*grant_args,"--wallet","minimax-code",
                        "--scope","synthetic test files", "--user-approved"]),0)
                paid = workflow_route.route(args, rejected, record_decision)
                self.assertEqual((paid["action"], paid["scope"], paid["workItem"]),
                                 ("create-child","workspace","TEST-1"))
                self.assertEqual(paid["provider"],CATALOG.spec(chosen))
                ledger = list((Path(tmp)/"state"/"rift-dispatch"/"decisions").rglob("*.json"))
                self.assertEqual(len(ledger),2)
                for path in ledger:
                    self.assertNotIn("synthetic test files",path.read_text())
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(dispatch_grants.main(["revoke", *grant_args]),0)
                self.assertEqual(workflow_route.route(args,rejected)["reason"],"work-item-grant-required")
