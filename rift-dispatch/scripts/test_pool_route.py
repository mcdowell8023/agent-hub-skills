"""Offline pool-order, Step Plan and child-receipt contracts."""
import json
import os
from copy import deepcopy
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dispatch_catalog import CATALOG
import workflow_route as routing


WB = {"rule": "wb-free-pool-only", "allow": {"upstreams": ["codex"], "freePool": True},
      "fallback": {"upstream": "codex"}}
STEP = "pi/stepfun/step-router-v1"
MODELS = {
    "pool-a": {"provider": "opencode", "id": "vendor/free-a", "usage": "free"},
    "pool-b": {"provider": "opencode", "id": "vendor/free-b", "usage": "free"},
    "gift-a": {"provider": "qoderclicn", "id": "gift-a", "usage": "gift",
               "creditSource": "gift", "cliName": "Gift A"},
    "gift-b": {"provider": "qoderclicn", "id": "gift-b", "usage": "gift",
               "creditSource": "gift", "cliName": "Gift B"},
    "step-router": {"provider": "pi", "id": "stepfun/step-router-v1", "usage": "personal"},
    "codex-read": {"provider": "codex", "id": "gpt-6-luna", "usage": "upstream"},
}


class PoolRouteTests(unittest.TestCase):
    def setUp(self):
        self.catalog_patch = patch.multiple(
            CATALOG, free=["pool-a", "pool-b"], gift=["gift-a", "gift-b"],
            plan_keys=["step-router", *CATALOG.plan_keys],
            legacy_plan_key="step-router",
            rank={**CATALOG.rank, "step-router": 1})
        self.catalog_patch.start()
        self.addCleanup(self.catalog_patch.stop)
        env = patch.dict(os.environ, {'PASEO_AGENT_ID': ''})
        env.start()
        self.addCleanup(env.stop)
        for key, row in MODELS.items():
            row = deepcopy(row)
            patcher = patch.dict(CATALOG.models, {key: row})
            patcher.start()
            self.addCleanup(patcher.stop)
            patcher = patch.dict(CATALOG.by_name, {(row['provider'], row['id']): key,
                                                   (row['provider'], row.get('cliName', row['id'])): key})
            patcher.start()
            self.addCleanup(patcher.stop)
        provider_patch = patch.dict(CATALOG.providers, {
            "opencode": {"billing": "free", "hosts": [], "modes": [],
                         "probe": {"agent": "opencode", "cli": "opencode", "adapter": "opencode"}},
            "qoderclicn": {"billing": "gift", "hosts": [], "modes": [],
                           "probe": {"agent": "qoder-cn", "cli": "qoderclicn", "adapter": "qoder-acp"}},
            "pi": {"billing": "personal", "wallet": "pi/stepfun", "hosts": [], "modes": []},
        })
        provider_patch.start()
        self.addCleanup(provider_patch.stop)
        for name, value in (("gift_active", True), ("gift_retired", False),
                            ("codex_exhaustion", None)):
            patcher = patch.object(routing, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def inventory(self, policy=WB, ids=None, shared=False):
        ids = ids or [row["id"] for row in MODELS.values()]
        def command(args):
            if "--cwd" in args:
                return policy
            if "ls" in args:
                return [{"provider": name, "status": "available",
                         "modes": "Default Permissions, Full Access" if name == "codex" else "Default"}
                        for name in ("opencode", "qoderclicn", "pi", "codex")]
            provider = args[-2]
            rows = []
            for mid in ids:
                if provider == "opencode" and (mid.startswith("vendor/") or mid.startswith("opencode/")
                                                or mid.startswith("openrouter-verified/")):
                    rows.append({"id": mid, "description": "", "thinkingOptionIds": ["medium"]})
                elif provider == "qoderclicn" and mid.startswith("gift-"):
                    rows.append({"id": mid, "thinkingOptionIds": ["high"]})
                elif provider == "pi" and mid == STEP.split("/", 1)[1]:
                    rows.append({"id": mid})
                elif provider == "codex" and mid == "gpt-6-luna":
                    rows.append({"id": mid, "thinkingOptionIds": ["medium"]})
            return rows
        return command

    def run_route(self, probe, gift=None, extra=(), policy=WB, record=None, ids=None):
        with patch.object(routing, "json_command", side_effect=self.inventory(policy, ids=ids)):
            return routing.route(["--cwd", "~/wb/projects/test", "--task", "read", *extra],
                                 probe, record=record, gift_probe=gift)

    def test_free_order_public_only_and_shared_limit(self):
        CATALOG.models["pool-b"]["publicOnly"] = True
        calls = []
        result = self.run_route(lambda agent, mid: calls.append(mid) or {"eligible": False, "reason": "model-queued"},
                                extra=["--pool", "free"])
        self.assertEqual(calls, ["vendor/free-a"])
        self.assertEqual(result["reason"], "no-eligible-free-model")
        calls.clear()
        result = self.run_route(lambda agent, mid: calls.append(mid) or {"eligible": False, "reason": "opencode-shared-limit"},
                                extra=["--pool", "free", "--public-input"])
        self.assertEqual(calls, ["vendor/free-a", "vendor/free-b"])

    def test_public_only_explicit_requires_public_input(self):
        CATALOG.models["pool-a"]["publicOnly"] = True
        result = self.run_route(lambda *a: self.fail("must not probe private input"),
                                extra=["--pool", "free", "--model", "opencode/vendor/free-a"])
        self.assertEqual(result["reason"], "public-input-required")

    def test_gift_cycles_in_order_until_receipt_matches(self):
        calls = []
        def gift(agent, mid):
            calls.append(mid)
            return {"eligible": mid == "gift-b", "model": mid,
                    "reason": "model-queued" if mid == "gift-a" else None}
        result = self.run_route(lambda *a: {"eligible": False}, gift=gift)
        self.assertEqual(calls, ["gift-a", "gift-b"])
        self.assertEqual(result["provider"], "qoderclicn/gift-b")
        self.assertEqual(result["creditSource"], "gift")

    def test_gift_authorization_or_exhaustion_stops_remaining_models(self):
        for reason in ("qoder-gift-credits-exhausted", "gift-slot-not-authorized"):
            calls = []
            result = self.run_route(lambda *a: {"eligible": False},
                                    gift=lambda agent, mid: calls.append(mid) or {"eligible": False, "reason": reason})
            self.assertEqual(calls, ["gift-a"])

    def test_wrong_model_receipt_is_traced_and_not_selected(self):
        seen = {}
        def record(result, task, trace):
            seen.update(trace)
            return "synthetic"
        result = self.run_route(lambda *a: {"eligible": True, "model": "wrong/model"}, record=record,
                                extra=["--pool", "free"])
        self.assertEqual(result["reason"], "no-eligible-free-model")
        self.assertEqual(seen["candidates"][0].get("reason"), "receipt-model-mismatch", seen)

    def test_explicit_step_plan_requires_grant_and_review_is_blocked(self):
        result = self.run_route(lambda *a: {"eligible": False},
                                gift=lambda *a: {"eligible": False}, extra=["--model", STEP])
        self.assertEqual(result["reason"], "workspace-model-not-authorized")
        result = self.run_route(lambda *a: {"eligible": False},
                                gift=lambda *a: {"eligible": False},
                                extra=["--model", STEP, "--task", "review"])
        self.assertEqual(result["reason"], "step-plan-not-authorized-for-review")

    def test_auto_step_plan_waits_for_free_and_gift_and_free_only_never_uses_it(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "HOME": tmp, "XDG_STATE_HOME": str(Path(tmp) / "state"), "PASEO_AGENT_ID": "parent",
                "PASEO_HOME": str(Path(tmp) / ".paseo")}):
            target = Path(tmp) / "wb" / "project"
            target.mkdir(parents=True)
            agents = Path(tmp) / ".paseo" / "agents" / "workspace-slug"
            agents.mkdir(parents=True)
            (agents / "parent.json").write_text(json.dumps({
                "id": "parent", "workspaceId": "workspace-1", "cwd": str(target)}))
            import dispatch_grants
            self.assertEqual(dispatch_grants.main([
                "step-plan-grant", "--work-item", "TEST-1", "--cwd", str(target),
                "--scope", "synthetic source only", "--user-approved"]), 0)
            calls = []
            def free(agent, mid):
                calls.append("free:" + mid)
                return {"eligible": False, "reason": "model-queued"}
            def gift(agent, mid):
                calls.append("gift:" + mid)
                return {"eligible": False, "reason": "model-queued"}
            with patch.object(routing, "json_command", side_effect=self.inventory()):
                result = routing.route(["--cwd", str(target), "--task", "read",
                                        "--work-item", "TEST-1"], free, gift_probe=gift)
            self.assertEqual(calls, ["free:vendor/free-a", "free:vendor/free-b",
                                     "gift:gift-a", "gift:gift-b"])
            self.assertEqual(result["provider"], STEP)
            self.assertEqual(result["priority"], "step-plan")
            self.assertEqual(result["stepPlanWorkspaceId"], "workspace-1")
            calls.clear()
            with patch.object(routing, "json_command", side_effect=self.inventory()):
                result = routing.route(["--cwd", str(target), "--task", "read",
                                        "--work-item", "TEST-1", "--pool", "free"], free,
                                       gift_probe=lambda *a: self.fail("free-only must not probe gift"))
            self.assertEqual(result.get("reason"), "no-eligible-free-model", result)
            self.assertEqual(calls, ["free:vendor/free-a", "free:vendor/free-b"])
            with patch.object(routing, "codex_exhaustion", return_value={"reset_at": "future"}), \
                    patch.object(routing, "json_command", side_effect=self.inventory()):
                explicit = routing.route(["--cwd", str(target), "--task", "read",
                                          "--work-item", "TEST-1", "--model", STEP], free,
                                         gift_probe=gift)
            self.assertEqual(explicit["provider"], STEP)
            self.assertEqual(explicit["tier"], CATALOG.rank["step-router"])

    def test_step_plan_trace_uses_post_free_trigger(self):
        seen = {}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "HOME": tmp, "XDG_STATE_HOME": str(Path(tmp) / "state"),
                "PASEO_HOME": str(Path(tmp) / ".paseo")}):
            target = Path(tmp) / "wb" / "project"
            target.mkdir(parents=True)
            import dispatch_grants
            with patch("sys.stdout", new=__import__('io').StringIO()):
                self.assertEqual(dispatch_grants.main([
                    "step-plan-grant", "--work-item", "TEST-1", "--cwd", str(target),
                    "--scope", "synthetic source only", "--user-approved"]), 0)
            def record(result, task, trace):
                seen.update(trace)
                return "synthetic"
            with patch.object(routing, "json_command", side_effect=self.inventory()):
                result = routing.route(["--cwd", str(target), "--task", "read",
                                        "--work-item", "TEST-1"], lambda *a: {"eligible": False},
                                       gift_probe=lambda *a: {"eligible": False}, record=record)
            self.assertEqual(result["provider"], STEP)
            self.assertEqual(seen["grantTrigger"], "post-free")


    def test_opencode_reasons_are_safe_and_step_trigger_is_on_result(self):
        from opencode_probe import REASONS
        for reason in REASONS:
            self.assertEqual(routing.safe_reason(reason), reason)
        seen = {}
        def record(result, task, trace):
            seen['result'] = dict(result)
            return 'synthetic'
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'HOME': tmp, 'XDG_STATE_HOME': str(Path(tmp) / 'state'),
                'PASEO_HOME': str(Path(tmp) / '.paseo')}):
            target = Path(tmp) / 'wb' / 'project'
            target.mkdir(parents=True)
            import dispatch_grants
            with patch('sys.stdout', new=io.StringIO()):
                self.assertEqual(dispatch_grants.main([
                    'step-plan-grant', '--work-item', 'TEST-1', '--cwd', str(target),
                    '--scope', 'synthetic only', '--user-approved']), 0)
            with patch.object(routing, 'json_command', side_effect=self.inventory()):
                routing.route(['--cwd', str(target), '--task', 'read', '--work-item', 'TEST-1'],
                              lambda *a: {'eligible': False}, gift_probe=lambda *a: {'eligible': False},
                              record=record)
        self.assertEqual(seen['result']['grantTrigger'], 'post-free')

    def test_opencode_shared_group_skips_builtin_but_not_curated(self):
        CATALOG.free = ['pool-a', 'pool-b', 'pool-c']
        CATALOG.models['pool-a']['id'] = 'opencode/a'
        CATALOG.models['pool-b']['id'] = 'opencode/b'
        CATALOG.models['pool-c'] = {'provider': 'opencode', 'id': 'openrouter-verified/curated',
                                    'usage': 'free'}
        calls = []
        seen = {}
        def probe(agent, mid):
            calls.append(mid)
            return {'eligible': False, 'model': mid, 'reason': 'opencode-shared-limit'}
        def record(result, task, trace):
            seen.update(trace)
            return 'synthetic'
        result = self.run_route(probe, extra=['--pool', 'free'], record=record,
                                ids=['opencode/a', 'opencode/b', 'openrouter-verified/curated'])
        self.assertEqual(calls, ['opencode/a', 'openrouter-verified/curated'])
        skipped = next(row for row in seen['candidates'] if row.get('model') == 'opencode/opencode/b')
        self.assertEqual(skipped['skipped'], 'opencode-shared-limit')
        self.assertEqual(skipped['sharedGroup'], 'opencode/')
        self.assertEqual(result['reason'], 'no-eligible-free-model')

    def test_recent_probe_stats_count_only_actual_uncached_samples(self):
        import probe_stats
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'HOME': tmp, 'XDG_STATE_HOME': str(Path(tmp) / 'state')}):
            model = 'opencode/vendor/free-a'
            first = probe_stats.observe(model, {'eligible': True, 'model': model.split('/', 1)[1]}, 100)
            probe_stats.observe(model, {'eligible': True, 'model': model.split('/', 1)[1],
                                        'cached': True}, 999)
            probe_stats.observe(model, {'eligible': False, 'model': model.split('/', 1)[1],
                                        'reason': 'opencode-shared-limit'}, 999)
            last = probe_stats.observe(model, {'eligible': False, 'model': model.split('/', 1)[1],
                                               'reason': 'opencode-probe-timeout'}, 300)
            self.assertEqual(first['count'], 1)
            self.assertEqual(last['count'], 2)
            self.assertEqual(last['successes'], 1)
            self.assertEqual(last['successRate'], 0.5)
            self.assertEqual(last['avgDurationMs'], 200)
            self.assertEqual(last['lastDurationMs'], 300)
            files = list((Path(tmp) / 'state').rglob('*.json'))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)

    def test_route_trace_reuses_stats_without_counting_cache_twice(self):
        seen = []
        def record(result, task, trace):
            seen.append(deepcopy(trace))
            return 'synthetic'
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'HOME': tmp, 'XDG_STATE_HOME': str(Path(tmp) / 'state')}):
            receipt = {'eligible': False, 'model': 'vendor/free-a',
                       'reason': 'opencode-probe-timeout'}
            self.run_route(lambda *a: receipt, extra=['--pool', 'free'], record=record)
            self.run_route(lambda *a: dict(receipt, cached=True), extra=['--pool', 'free'], record=record)
        self.assertEqual(seen[0]['candidates'][0]['recentProbe']['count'], 1)
        self.assertEqual(seen[1]['candidates'][0]['recentProbe']['count'], 1)

    def test_unavailable_approved_step_falls_back_only_for_unpinned_task(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'HOME': tmp, 'XDG_STATE_HOME': str(Path(tmp) / 'state'),
                'PASEO_HOME': str(Path(tmp) / '.paseo')}):
            target = Path(tmp) / 'wb' / 'project'
            target.mkdir(parents=True)
            import dispatch_grants
            with patch('sys.stdout', new=io.StringIO()):
                self.assertEqual(dispatch_grants.main([
                    'step-plan-grant', '--work-item', 'TEST-1', '--cwd', str(target),
                    '--scope', 'synthetic only', '--user-approved']), 0)
            ids = [row['id'] for row in MODELS.values() if row['id'] != STEP.split('/', 1)[1]]
            with patch.object(routing, 'json_command', side_effect=self.inventory(ids=ids)):
                fallback = routing.route(['--cwd', str(target), '--task', 'read',
                                          '--work-item', 'TEST-1', '--parent-provider', 'pi'],
                                         lambda *a: {'eligible': False},
                                         gift_probe=lambda *a: {'eligible': False})
                self.assertEqual(fallback.get('provider'), 'codex/gpt-6-luna', fallback)
                with patch('sys.stdout', new=io.StringIO()):
                    self.assertEqual(dispatch_grants.main([
                        'grant', '--work-item', 'TEST-1', '--cwd', str(target),
                        '--wallet', 'pi/stepfun', '--scope', 'synthetic only', '--user-approved']), 0)
                strict = routing.route(['--cwd', str(target), '--task', 'read',
                                        '--work-item', 'TEST-1', '--model', STEP,
                                        '--parent-provider', 'pi'], lambda *a: {'eligible': False},
                                       gift_probe=lambda *a: {'eligible': False})
                self.assertEqual(strict['reason'], 'workspace-model-not-authorized')
                with patch.object(routing, 'codex_exhaustion', return_value={'reset_at': 'future'}):
                    explicit = routing.route(['--cwd', str(target), '--task', 'read',
                                              '--work-item', 'TEST-1', '--model', STEP,
                                              '--parent-provider', 'pi'], lambda *a: {'eligible': False},
                                             gift_probe=lambda *a: {'eligible': False})
                self.assertEqual(explicit['action'], 'unavailable')


    def test_explicit_step_uses_legacy_wallet_only_with_real_exhaustion(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'HOME': tmp, 'XDG_STATE_HOME': str(Path(tmp) / 'state'),
                'PASEO_HOME': str(Path(tmp) / '.paseo')}):
            target = Path(tmp) / 'wb' / 'projects'
            target.mkdir(parents=True)
            import dispatch_grants as grants
            record = grants.make_grant('DEMO-1', target, ['pi/stepfun'], 'fixture', None)
            grants.save_grant(record)
            argv = ['--cwd', str(target), '--task', 'routine', '--work-item', 'DEMO-1',
                    '--model', STEP, '--parent-provider', 'codex']
            probe = lambda *a: {'eligible': False, 'reason': 'account-cooling'}
            with patch.object(routing, 'gift_active', return_value=False), \
                    patch.object(routing, 'json_command', side_effect=self.inventory()), \
                    patch.object(routing, 'codex_exhaustion', return_value={'reset_at': 'later'}):
                exhausted = routing.route(argv, probe)
            self.assertEqual(exhausted.get('provider'), STEP, exhausted)
            self.assertEqual(exhausted['action'], 'create-child')
            with patch.object(routing, 'gift_active', return_value=False), \
                    patch.object(routing, 'json_command', side_effect=self.inventory()), \
                    patch.object(routing, 'codex_exhaustion', return_value=None):
                not_exhausted = routing.route(argv, probe)
            self.assertEqual(not_exhausted['reason'], 'workspace-model-not-authorized')
            with patch.object(routing, 'gift_active', return_value=False), \
                    patch.object(routing, 'json_command', side_effect=self.inventory()), \
                    patch.object(routing, 'codex_exhaustion', return_value={'reset_at': 'later'}):
                grants._record_path('DEMO-1', record['cwd']).unlink()
                no_evidence = routing.route(argv, probe)
            self.assertEqual(no_evidence['reason'], 'work-item-grant-required')

class ChildReceiptTests(unittest.TestCase):
    def test_child_receipt_records_mismatch_without_raw_fields(self):
        plan = {"decisionId": "d1", "provider": "pi/stepfun/step-router-v1", "settings": {}}
        row = {"Id": "child", "Status": "running", "Provider": "pi", "Model": "stepfun/step-5",
               "PendingPermissions": [], "ParentAgentId": "parent", "Prompt": "private",
               "Labels": {"rift.decision": "d1"}}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "HOME": tmp, "XDG_STATE_HOME": str(Path(tmp) / "state")}), \
                patch.object(routing, "json_command", return_value=row):
            result = routing.check_child(["--id", "child", "--parent", "parent",
                                          "--decision", self.write_plan(tmp, plan)])
            path, = (Path(tmp) / "state").rglob("*.jsonl")
            receipt = json.loads(path.read_text())
            self.assertNotIn("private", path.read_text())
        self.assertEqual(result["action"], "settings-mismatch")
        self.assertEqual(receipt["actualProvider"], "pi")
        self.assertEqual(receipt["actualModel"], "stepfun/step-5")
        self.assertFalse(receipt["matched"])

    def write_plan(self, tmp, plan):
        path = Path(tmp) / "plan.json"
        path.write_text(json.dumps(plan))
        return str(path)


if __name__ == "__main__":
    unittest.main()
