import copy
import functools
import json
import os
from contextlib import redirect_stdout
from io import StringIO
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dispatch_control as ctl
import workflow_route as routing
from _legacy_fixture import legacy_fixture


def with_legacy(fn):
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with legacy_fixture():
            return fn(self, *args, **kwargs)
    return wrapper

WB = {"rule": "wb-free-pool-only", "allow": {"upstreams": ["codex", "claude"], "freePool": True},
      "fallback": {"upstream": "codex"}}
FREE = "hy4flash-free"


def inventory(policy, hosts):
    def command(args):
        if "--cwd" in args:
            return policy
        if "ls" in args:
            return [{"provider": host, "status": "available", "modes": "Default, Plan"}
                    for host in hosts]
        return [{"id": model, "description": "0x Credit"} for model in hosts.get(args[-2], [])]
    return command


class PolicyCatalogTests(unittest.TestCase):
    def test_explicit_paid_tier_and_paid_flag_try_free_first_in_both_scopes(self):
        for policy, extra in [(WB, ["--model", "codex/gpt-6.1-terra"]),
                              ({"rule": None}, ["--tier", "2", "--model", "codebuddy-code/glm-5.3-flash"])]:
            with self.subTest(policy=policy), patch.object(routing, "json_command", side_effect=inventory(
                    policy, {"codebuddy-local": [FREE]})):
                out = routing.route(["--cwd", "/tmp/dummy", "--task", "read", "--pool", "paid", *extra],
                                    lambda agent, mid: {"eligible": True, "model": mid})
                self.assertEqual((out["provider"], out["tier"]), ("codebuddy-local/" + FREE, 0))

    @with_legacy
    def test_strict_free_fails_then_gift_path_selects_gfmodel(self):
        calls = []
        def free(agent, mid):
            calls.append(("free", mid))
            return {"eligible": False}
        def gift(agent, mid):
            calls.append(("gift", mid))
            return {"eligible": True, "model": mid}
        with patch.object(routing, "json_command", side_effect=inventory(
                WB, {"qoderclicn": ["gfmodel"]})), \
                patch.object(routing, "gift_active", return_value=True), \
                patch.object(routing, "gift_retired", return_value=False):
            result = routing.route(["--cwd", "/tmp/example", "--task", "read"], free, gift_probe=gift)
            self.assertEqual((result["provider"], result["creditSource"]),
                             ("qoderclicn/gfmodel", "gift"))
            self.assertEqual(calls, [("gift", "gfmodel")])

    @with_legacy
    def test_gift_retirement_blocks_explicit_and_stops_probes(self):
        with patch.object(routing, "json_command", side_effect=inventory(
                WB, {"qoderclicn": ["gfmodel"]})), \
                patch.object(routing, "gift_retired", return_value=True):
            for model in ("qoder-glm", "qoderclicn/gfmodel"):
                result = routing.route(["--cwd", "/tmp/example", "--task", "read", "--model", model],
                                       lambda *a: self.fail("free probe after retirement"),
                                       gift_probe=lambda *a: self.fail("gift probe after retirement"))
                self.assertEqual(result["reason"], "qoder-gift-credits-exhausted")

    def test_strict_pool_ignores_gift_models(self):
        rows = [{"modelId": "unapproved", "name": "Unapproved", "description": "0x Credit"}]
        with patch.object(ctl, "qoder_models", return_value=rows), patch.object(ctl, "answer") as answer:
            for requested in [None, "unapproved"]:
                self.assertFalse(ctl.pool("qoder-cn", requested)["eligible"])
            answer.assert_not_called()

    @with_legacy
    def test_gift_probe_requires_identity_but_accepts_positive_credits(self):
        live = [{"modelId": "gfmodel", "name": "GLM-5.3-Flash", "description": "0.10x Credit"}]
        for actual, allowed in [(None, False), ("unknown", False), ("GLM-5.3-Flash", True)]:
            def reply(provider, cli, nonce):
                return {"result": nonce, "total_credits": 7, "modelUsage": {actual: {}} if actual else {}}
            with self.subTest(actual=actual), patch.object(ctl, "qoder_models", return_value=live), \
                    patch.object(ctl.gift_credits, "may_probe", return_value=True), \
                    patch.object(ctl.gift_credits, "current_slot_fingerprint", return_value="a" * 16), \
                    patch.object(ctl, "answer", side_effect=reply):
                self.assertEqual(ctl.gift_pool("qoderclicn", "GLM-5.3-Flash")["eligible"], allowed)

    def test_exhausted_alias_no_grant_never_checks_native(self):
        with patch.object(routing, "json_command", side_effect=inventory(WB, {})), \
                patch.object(routing, "codex_exhaustion", return_value={"reset_at": "later"}), \
                patch.object(routing, "permitted_wallets", return_value=None), \
                patch.object(routing, "native_codex_models", side_effect=AssertionError("spent Codex")):
            result = routing.route(["--cwd", "~/wb", "--task", "development", "--parent-provider", "codex",
                                    "--model", "codex-compact-400k/gpt-6.2-sol"], lambda *args: self.fail())
            self.assertEqual(result["reason"], "requested-model-quota-exhausted")

    def test_bound_grant_only_after_exhaustion_and_free_failure(self):
        hosts = {"codebuddy-code": ["hy4flash"], "minimax-code": ["m:minimax:MiniMax-M3.1-Flash:v:thinking"]}
        with patch.object(routing, "json_command", side_effect=inventory(WB, hosts)), \
                patch.object(routing, "codex_exhaustion", return_value={"reset_at": "later"}), \
                patch.object(routing, "permitted_wallets", return_value={"codebuddy-code"}) as grant, \
                patch.object(routing, "grant_details", return_value={"wallets": ["codebuddy-code"], "scope": "spec"}):
            args = ["--cwd", "~/wb/projects/w", "--task", "development", "--work-item", "T-1"]
            result = routing.route(args, lambda *args: self.fail())
            self.assertEqual((result["scope"], result["provider"]), ("workspace", "codebuddy-code/hy4flash"))
            grant.assert_called_once_with("T-1", "~/wb/projects/w")
            self.assertEqual(routing.route(args + ["--pool", "free"], lambda *a: self.fail())["action"], "unavailable")
            grant.assert_called_once()

    def test_catalog_detects_duplicate_keys_refs_modes_and_scope(self):
        from dispatch_catalog import Catalog, CATALOG, load_catalog
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "bad.json")
            path.write_text('{"models":{},"models":{}}')
            with self.assertRaises(ValueError):
                load_catalog(path)
        for field in ["unknown", "duplicate", "cross-scope", "adapter", "required", "ambiguous"]:
            with self.subTest(field=field):
                data = copy.deepcopy(CATALOG.data)
                key = data["freePool"][0]
                free = data["models"][key]
                if field == "unknown":
                    data["freePool"].append("missing")
                elif field == "duplicate":
                    data["models"]["another-free"] = dict(free)
                elif field == "cross-scope":
                    data["tasks"]["fix"]["workspaceModel"] = key
                elif field == "adapter":
                    data["providers"][free["provider"]]["probe"]["adapter"] = "unimplemented"
                elif field == "required":
                    del free["id"]
                else:
                    data["providers"]["pi"]["aliases"].append("codex")
                with self.assertRaises(ValueError):
                    Catalog(data)

    def test_one_model_id_edit_changes_free_and_fingerprint(self):
        from dispatch_catalog import Catalog, CATALOG
        data = copy.deepcopy(CATALOG.data)
        key = data["freePool"][0]
        data["models"][key]["id"] = "new-provider-id"
        changed = Catalog(data)
        self.assertFalse(changed.spec(key).endswith(FREE))
        self.assertNotEqual(changed.fingerprint, CATALOG.fingerprint)
        self.assertEqual(changed.find(changed.spec(key)), key)

    def test_session_default_is_a_cli_model_on_same_provider(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        data["providers"]["qoder-test"] = {
            "billing": "gift", "hosts": [], "aliases": [], "modes": [],
            "probe": {"agent": "qoder-cn", "cli": "qoderclicn", "adapter": "qoder-acp"},
            "sessionDefault": "qoder-test-model",
        }
        data["models"]["qoder-test-model"] = {
            "provider": "qoder-test", "id": "gfmodel", "usage": "gift",
            "creditSource": "gift", "cliName": "GLM-5.3-Flash",
        }
        self.assertEqual(Catalog(data).models["qoder-test-model"]["provider"], "qoder-test")
        for ref in ("missing", CATALOG.free[0]):
            bad = copy.deepcopy(data)
            bad["providers"]["qoder-test"]["sessionDefault"] = ref
            with self.assertRaises(ValueError):
                Catalog(bad)

    def test_formal_cli_records_a_private_auditable_decision(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                patch.object(routing, "json_command", side_effect=inventory(WB, {"codebuddy-code": [FREE]})), \
                patch.object(ctl, "verified_candidate", return_value={"eligible": True, "model": FREE}), \
                patch.object(sys, "argv", ["control", "route", "--cwd", "/tmp/sensitive-dir", "--task", "read"]):
            buf = StringIO()
            with redirect_stdout(buf):
                self.assertEqual(ctl.main(), 0)
            result = json.loads(buf.getvalue())
            files = list(Path(tmp).rglob(result["decisionId"] + ".json"))
            self.assertEqual(len(files), 1)
            row = json.loads(files[0].read_text())
            self.assertEqual((row["provider"], row["free"]["status"]), ("codebuddy-code/" + FREE, "selected"))
            self.assertNotIn("sensitive-dir", json.dumps(row))
            self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)

    @with_legacy
    def test_gift_decision_is_recorded_on_the_real_entry_point(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_STATE_HOME": tmp}), \
                patch.object(routing, "json_command", side_effect=inventory(
                    WB, {"qoderclicn": ["gfmodel"]})), \
                patch.object(routing, "gift_active", return_value=True), \
                patch.object(routing, "gift_retired", return_value=False), \
                patch.object(ctl, "verified_gift", return_value={"eligible": True, "model": "gfmodel",
                                                                "modelIdentity": "match"}), \
                patch.object(sys, "argv", ["control", "route", "--cwd", "/tmp/sensitive-dir", "--task", "read"]):
            buf = StringIO()
            with redirect_stdout(buf):
                self.assertEqual(ctl.main(), 0)
            result = json.loads(buf.getvalue())
            files = list(Path(tmp).rglob(result["decisionId"] + ".json"))
            self.assertEqual(len(files), 1)
            row = json.loads(files[0].read_text())
            self.assertEqual(row["creditSource"], "gift")
            self.assertEqual(row["free"]["status"], "gift-selected")
            self.assertEqual(row["provider"], "qoderclicn/gfmodel")
            self.assertNotIn("sensitive-dir", json.dumps(row))
            self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)

    def test_promotion_is_a_single_free_pool_reference(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        for spec in ("codebuddy-code/hy4flash", "qoderclicn/gfmodel"):
            key = CATALOG.find(spec)
            data["freePool"].insert(0, key)
            with self.assertRaises(ValueError):
                Catalog(data)
            data["freePool"].pop(0)
        self.assertEqual(CATALOG.free[0], "buddy-free")
        self.assertGreater(len(CATALOG.free), 1)

    def test_rate_parser_rejects_ambiguous_malformed_and_conflicting_prices(self):
        for text in ["1e0x Credit", "-0x Credit", "0x Credit / 1x Credit"]:
            rows = [{"modelId": FREE, "name": FREE, "description": text}]
            self.assertEqual(ctl.free_models(rows), [], text)

    def test_raw_usage_and_assistant_model_mismatch(self):
        with patch.object(ctl, "paseo_models", return_value=[{"id": FREE, "description": "0x Credit"}]):
            for actual, expected in [(None, True), (FREE, True), ("renamed-by-provider", False)]:
                def answer(probe, model, nonce):
                    message = {"rawUsage": {"credit": 0}}
                    if actual:
                        message["model"] = actual
                    return [{"type": "assistant", "message": message},
                            {"type": "result", "result": nonce, "subtype": "success"}]
                with patch.object(ctl, "answer", side_effect=answer):
                    receipt = ctl.pool("codebuddy-code", FREE)
                    self.assertEqual(receipt["eligible"], expected)
                    self.assertEqual(receipt["modelIdentity"], "not-disclosed" if actual is None
                                     else "match" if expected else "mismatch")

    def test_wb_grant_can_use_higher_available_tier_only_without_pin(self):
        hosts = {"codebuddy-code": ["glm-5.3-flash"]}
        with patch.object(routing, "json_command", side_effect=inventory(WB, hosts)), \
                patch.object(routing, "codex_exhaustion", return_value={"reset_at": "later"}), \
                patch.object(routing, "grant_details", return_value={"wallets": ["codebuddy-code"], "scope": "spec"}), \
                patch.object(routing, "permitted_wallets", return_value={"codebuddy-code"}):
            args = ["--cwd", "~/wb", "--task", "development", "--parent-provider", "pi", "--work-item", "T-1"]
            result = routing.route(args, lambda *a: self.fail())
            self.assertEqual((result.get("provider"), result.get("tier")), ("codebuddy-code/glm-5.3-flash", 2))
            self.assertEqual(result["fallbackReason"], "no-compatible-authorized-model-in-requested-tier")
            self.assertEqual(routing.route(args + ["--tier", "1"], lambda *a: self.fail())["action"], "unavailable")

    def test_switching_one_provider_host_uses_new_host_even_while_old_host_is_online(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        data["providers"]["codebuddy-code"]["primaryHost"] = "buddy-replacement"
        config = Catalog(data)
        calls = []
        def hosted(host):
            calls.append(host)
            return [{"id": FREE, "description": "0x Credit"}]
        with patch.object(routing, "CATALOG", config), patch.object(ctl, "CATALOG", config), \
                patch.object(ctl, "paseo_models", side_effect=hosted), \
                patch.object(routing, "json_command", side_effect=inventory(
                    WB, {"codebuddy-code": [FREE], "buddy-replacement": [FREE]})):
            out = routing.route(["--cwd", "/tmp/test", "--task", "read"],
                                lambda a, m: {"eligible": True, "model": m})
            self.assertEqual(out["provider"], "buddy-replacement/" + FREE)
            self.assertTrue(ctl.current_candidate(config.free[0], {}))
            self.assertEqual(calls, ["buddy-replacement"])
            self.assertEqual(config.find("buddy-replacement/" + FREE), config.free[0])

    def test_zero_is_exact_even_when_binary_float_would_underflow(self):
        rates = [{"modelId": FREE, "name": FREE, "description": "0." + "0" * 350 + "1x Credit"}]
        self.assertEqual(ctl.free_models(rates), [])
        self.assertFalse(ctl.probe_result({"total_credits": "1e-5000", "modelUsage": {"m": {}},
                                         "result": "RIFT_OK"}, "qoder-acp", "RIFT_OK", {"m"}))

    def test_catalog_list_includes_resolved_hosts_keys_and_order_without_network(self):
        with patch.object(sys, "argv", ["dispatch_control", "catalog-check", "--list"]), \
                patch.object(ctl.subprocess, "run", side_effect=AssertionError("catalog touches network")):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(ctl.main(), 0)
        listing = json.loads(output.getvalue())
        self.assertEqual(listing["models"][listing["freePool"][0]]["id"], FREE)
        self.assertIn("hosts", listing["models"][listing["freePool"][0]])
        self.assertIn("1", listing["personalTiers"])

    def test_personal_plan_uses_registered_endpoint_in_temporary_pi_config(self):
        hosts = {"pi": ["stepfun/step-5"]}
        args = ["--cwd", "/tmp/example", "--task", "complex", "--parent-provider", "pi"]
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PI_CODING_AGENT_DIR": tmp}), \
                patch.object(routing, "json_command", side_effect=inventory({"rule": None}, hosts)):
            for url, action in [("https://api.stepfun.com/step_plan", "create-child"),
                                ("https://arbitrary.example/step_plan", "unavailable"),
                                ("http://api.stepfun.com/step_plan", "unavailable"),
                                ("https://api.stepfun.com/step_plan/../payg", "unavailable")]:
                with self.subTest(url=url):
                    Path(tmp, "models.json").write_text(json.dumps({"providers": {"stepfun": {"baseUrl": url}}}))
                    self.assertEqual(routing.route(args, lambda *a: self.fail())["action"], action)

    def test_conflicting_dollar_charge_rejects_zero_credits(self):
        data = {"result": "ok", "modelUsage": {"m": {}}, "total_credits": 0, "total_cost_usd": 5}
        self.assertFalse(ctl.probe_result(data, "qoder-acp", "ok", {"m"}))

    def test_explicit_codex_exhaustion_cannot_spend_even_an_approved_different_wallet(self):
        hosts = {"codebuddy-code": ["hy4flash"]}
        with patch.object(routing, "json_command", side_effect=inventory(WB, hosts)), \
                patch.object(routing, "codex_exhaustion", return_value={"reset_at": "later"}), \
                patch.object(routing, "permitted_wallets", side_effect=AssertionError("pinned Codex wallet")), \
                patch.object(routing, "grant_details", side_effect=AssertionError("pinned Codex wallet")):
            for model in ["codex/gpt-6.2-sol", "codex-compact-400k/gpt-6.2-sol", "codex-deep"]:
                args = ["--cwd", "~/wb", "--task", "development", "--parent-provider", "codex",
                        "--work-item", "T-1", "--model", model]
                out = routing.route(args, lambda *a: self.fail())
                self.assertEqual(out["reason"], "requested-model-quota-exhausted")

    def test_opencode_free_order_task_policy_and_public_only_metadata(self):
        from dispatch_catalog import CATALOG
        expected = [
            "buddy-free",
            "opencode-muse-ember",
            "opencode-subq-savant",
            "opencode-flint",
            "opencode-tidepool",
            "opencode-hy4",
            "opencode-iceman",
            "opencode-deepseek",
            "opencode-super-vl",
            "opencode-mimo",
            "opencode-lightning",
            "opencode-big-pickle",
            "openrouter-lightning",
            "openrouter-super-vl",
            "amd-deepseek",
            "amd-glm",
        ]
        self.assertEqual(CATALOG.free, expected)
        provider = CATALOG.providers["opencode"]
        self.assertEqual(provider["billing"], "free")
        self.assertEqual(provider["probe"], {"agent": "opencode", "cli": "opencode", "adapter": "opencode"})
        for key in expected[1:]:
            row = CATALOG.models[key]
            self.assertEqual(row["provider"], "opencode")
            self.assertEqual(row["usage"], "free")
            self.assertEqual(CATALOG.spec(key), "opencode/" + row["id"])
            self.assertEqual(CATALOG.find(row["id"]), key)
            self.assertEqual(CATALOG.find(CATALOG.spec(key)), key)
            self.assertNotIn("/", key)
        self.assertEqual(CATALOG.models["amd-deepseek"]["id"], "amd-token-factory/DeepSeek-V4.1-Flash")
        self.assertEqual(CATALOG.models["amd-glm"]["id"], "amd-token-factory/GLM-5.3-Flash")
        self.assertIs(CATALOG.models["amd-deepseek"]["publicOnly"], True)
        self.assertIs(CATALOG.models["amd-glm"]["publicOnly"], True)
        self.assertEqual(CATALOG.opencode_providers["amd-token-factory"]["settings"]["baseURL"],
                         "http://127.0.0.1:8798/v1")
        self.assertEqual(CATALOG.models["buddy-free"]["freeUntil"], "2027-01-31")
        for key in ("opencode-hy4", "opencode-deepseek"):
            self.assertFalse(CATALOG.models[key].get("publicOnly", False))
        for key in expected[1:]:
            if key not in ("opencode-hy4", "opencode-deepseek"):
                self.assertIs(CATALOG.models[key].get("publicOnly"), True, key)
        lightning = CATALOG.models["opencode-lightning"]
        super_vl = CATALOG.models["opencode-super-vl"]
        self.assertIn("development", lightning["exceptTasks"])
        self.assertNotIn("development", super_vl["exceptTasks"])
        self.assertIn("complex", super_vl["exceptTasks"])
        self.assertEqual(CATALOG.spec("opencode-hy4"), "opencode/opencode/hy4-flash-free")
        self.assertEqual(CATALOG.spec("openrouter-lightning"),
                         "opencode/openrouter-verified/nvidia/nemotron-3.5-lightning:free")

    def test_custom_opencode_provider_models_require_declared_prefix_and_metadata(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        data["models"]["amd-deepseek"]["id"] = "undeclared-provider/DeepSeek-V4.1-Flash"
        with self.assertRaises(ValueError):
            Catalog(data)
        for bad in ("not-a-url", "", "ftp://example.test/v1"):
            with self.subTest(baseURL=bad):
                data = copy.deepcopy(CATALOG.data)
                data["opencodeProviders"]["amd-token-factory"]["settings"]["baseURL"] = bad
                with self.assertRaises(ValueError):
                    Catalog(data)
        for name in ("opencode", "openrouter-verified", "Bad_Name"):
            with self.subTest(provider=name):
                data = copy.deepcopy(CATALOG.data)
                data["opencodeProviders"][name] = copy.deepcopy(data["opencodeProviders"]["amd-token-factory"])
                with self.assertRaises(ValueError):
                    Catalog(data)
        data = copy.deepcopy(CATALOG.data)
        data["opencodeProviders"]["amd-token-factory"]["settings"] = {"baseURL": "http://127.0.0.1:8798/v1"}
        with self.assertRaises(ValueError):
            Catalog(data)

    def test_opencode_ids_use_strict_free_shapes_and_free_membership(self):
        from dispatch_catalog import CATALOG, Catalog
        invalid = [
            "opencode/../evil-free",
            "opencode/auto:free",
            "opencode/hy4-flash",
            "opencode/foo-free/extra",
            "opencode/FOO-free",
            "openrouter-verified/nvidia/foo",
            "openrouter-verified/nvidia/foo:free?x=1",
            "openrouter-verified/nvidia/foo/bar:free",
            "openrouter-verified//foo:free",
        ]
        for model_id in invalid:
            with self.subTest(model_id=model_id):
                data = copy.deepcopy(CATALOG.data)
                data["models"]["opencode-hy4"]["id"] = model_id
                with self.assertRaises(ValueError):
                    Catalog(data)
        data = copy.deepcopy(CATALOG.data)
        data["models"]["opencode-outside"] = {
            "provider": "opencode", "id": "opencode/outside-free", "usage": "free",
            "publicOnly": True,
        }
        with self.assertRaises(ValueError):
            Catalog(data)

    def test_new_opencode_models_fail_closed_on_public_policy(self):
        from dispatch_catalog import CATALOG, Catalog
        base = {"provider": "opencode", "id": "opencode/new-model-free", "usage": "free"}
        data = copy.deepcopy(CATALOG.data)
        data["models"]["opencode-new"] = dict(base)
        data["freePool"].append("opencode-new")
        with self.assertRaises(ValueError):
            Catalog(data)
        data["models"]["opencode-new"]["publicOnly"] = False
        with self.assertRaises(ValueError):
            Catalog(data)
        data["models"]["opencode-new"]["publicOnly"] = True
        self.assertIn("opencode-new", Catalog(data).free)

    def test_new_curated_free_model_only_needs_a_catalog_entry(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        data["models"]["openrouter-acme"] = {
            "provider": "opencode",
            "id": "openrouter-verified/acme/new-model:free",
            "usage": "free",
            "publicOnly": True,
            "name": "Acme New Model Free",
            "limit": {"context": 12345, "output": 678},
        }
        data["freePool"].append("openrouter-acme")
        catalog = Catalog(data)
        self.assertEqual(catalog.find("openrouter-verified/acme/new-model:free"), "openrouter-acme")
        self.assertEqual(catalog.spec("openrouter-acme"),
                         "opencode/openrouter-verified/acme/new-model:free")
        self.assertIsNone(catalog.find("new-model:free"))
        self.assertIsNone(catalog.find("acme/new-model:free"))

    def test_qoder_gift_provider_is_retired(self):
        from dispatch_catalog import CATALOG
        self.assertEqual(CATALOG.gift, [])
        self.assertNotIn("qoderclicn", CATALOG.providers)
        self.assertFalse([key for key in CATALOG.models if key.startswith("qoder-")])

    def test_plan_candidates_are_explicit_ordered_and_do_not_change_defaults(self):
        from dispatch_catalog import CATALOG
        expected = ["step-fast", "step-deep", "minimax-fast",
                    "minimax-deepseek", "minimax-m4"]
        self.assertEqual(CATALOG.plan_keys, expected)
        self.assertIsNone(CATALOG.legacy_plan_key)
        self.assertEqual(CATALOG.models["minimax-deepseek"]["id"],
                         "m:minimax:DeepSeek-Flash:v:thinking")
        self.assertEqual(CATALOG.models["minimax-m4"]["id"],
                         "m:minimax:MiniMax-M4:v:thinking")
        self.assertEqual(CATALOG.rank["minimax-deepseek"], 1)
        self.assertEqual(CATALOG.rank["minimax-m4"], 3)
        self.assertNotIn("minimax-deepseek", CATALOG.data["personalTiers"]["1"])
        self.assertNotIn("minimax-m4", CATALOG.data["personalTiers"]["3"])
        self.assertEqual(CATALOG.data["personalTiers"], {
            "1": ["minimax-fast", "step-fast", "buddy-fast"],
            "2": ["buddy-glm", "buddy-deepseek"],
            "3": ["step-deep"],
        })
        self.assertEqual(CATALOG.providers["pi"]["planEndpoint"], {
            "upstream": "stepfun", "baseUrls": ["https://api.stepfun.com/step_plan"]})

    def test_plan_keys_reject_unranked_ineligible_duplicate_and_wildcard_entries(self):
        from dispatch_catalog import CATALOG, Catalog
        cases = {
            "unknown": ("append", "missing"),
            "duplicate": ("append", "step-fast"),
            "wildcard": ("append", "step-*"),
            "free": ("append", "buddy-free"),
            "upstream": ("append", "codex-read"),
            "paid-api": ("append", "buddy-fast"),
            "paid-api-optional": ("append", "minimax-deepseek"),
            "unranked": ("append", "new-plan-model"),
            "wrong-rank": ("rank", "step-fast"),
        }
        for label, (action, key) in cases.items():
            with self.subTest(label=label):
                data = copy.deepcopy(CATALOG.data)
                if action == "append":
                    data["plan_keys"].append(key)
                elif action == "rank":
                    data["personalOptional"][key] = 4
                else:
                    data["models"][key] = {"provider": "pi", "id": "stepfun/new-model",
                                           "usage": "personal"}
                with self.assertRaises(ValueError):
                    Catalog(data)

    def test_legacy_plan_key_cannot_point_at_a_different_candidate(self):
        from dispatch_catalog import CATALOG, Catalog
        for key in ("step-fast", "step-*", "missing"):
            with self.subTest(key=key):
                data = copy.deepcopy(CATALOG.data)
                data["legacy_plan_key"] = key
                with self.assertRaises(ValueError):
                    Catalog(data)

    def test_retired_legacy_router_is_removed_without_fallback(self):
        from dispatch_catalog import CATALOG, Catalog
        catalog = Catalog(copy.deepcopy(CATALOG.data))
        self.assertIsNone(catalog.legacy_plan_key)
        self.assertNotIn("step-router", catalog.plan_keys)
        self.assertNotIn("step-router", catalog.models)
        self.assertNotIn("step-router", catalog.data["personalOptional"])
        self.assertIsNone(catalog.find("step-router"))
        self.assertEqual(catalog.plan_keys, ["step-fast", "step-deep", "minimax-fast",
                                             "minimax-deepseek", "minimax-m4"])

    def test_null_legacy_key_never_selects_another_variable_model(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        data["legacy_plan_key"] = None
        data["models"]["router-next"] = {"provider": "pi", "id": "stepfun/router-next",
                                         "usage": "personal", "variableModel": True}
        data["personalOptional"]["router-next"] = 2
        data["plan_keys"].append("router-next")
        catalog = Catalog(data)
        self.assertIsNone(catalog.legacy_plan_key)
        self.assertIn("router-next", catalog.plan_keys)

    def test_new_subscription_model_replays_with_catalog_changes_only(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        data["models"]["new-plan-model"] = {
            "provider": "pi", "id": "stepfun/new-model", "usage": "personal"}
        data["personalOptional"]["new-plan-model"] = 2
        data["plan_keys"].append("new-plan-model")
        catalog = Catalog(data)
        self.assertEqual(catalog.plan_keys[-1], "new-plan-model")
        self.assertEqual(catalog.spec("new-plan-model"), "pi/stepfun/new-model")
        self.assertNotIn("new-plan-model", catalog.data["personalTiers"]["2"])
        self.assertIsNone(catalog.legacy_plan_key)

    def test_native_plan_prefix_and_additional_variable_models(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        data["models"]["router-next"] = {"provider": "pi", "id": "stepfun/router-next",
                                         "usage": "personal", "variableModel": True}
        data["personalOptional"]["router-next"] = 2
        data["plan_keys"].append("router-next")
        catalog = Catalog(data)
        self.assertIsNone(catalog.legacy_plan_key)
        self.assertIn("router-next", catalog.plan_keys)
        for value in ("minimax/wrong-prefix", "m:minimax-other:wrong"):
            with self.subTest(value=value):
                invalid = copy.deepcopy(data)
                invalid["models"]["minimax-fast"]["id"] = value
                with self.assertRaises(ValueError):
                    Catalog(invalid)
        invalid = copy.deepcopy(data)
        invalid["providers"]["minimax-code"]["planNative"] = "yes"
        with self.assertRaises(ValueError):
            Catalog(invalid)

    def test_catalog_list_exposes_plan_candidates_without_network(self):
        with patch.object(sys, "argv", ["dispatch_control", "catalog-check", "--list"]), \
                patch.object(ctl.subprocess, "run", side_effect=AssertionError("catalog touches network")):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(ctl.main(), 0)
        listing = json.loads(output.getvalue())
        self.assertEqual(listing["plan_keys"], ["step-fast", "step-deep",
                                                "minimax-fast", "minimax-deepseek", "minimax-m4"])
        self.assertIsNone(listing["legacy_plan_key"])

    def test_catalog_rejects_invalid_opencode_metadata(self):
        from dispatch_catalog import CATALOG, Catalog
        for field, value in (("publicOnly", "yes"), ("id", "hy4-flash-free"),
                             ("exceptTasks", ["unknown-task"])):
            with self.subTest(field=field):
                data = copy.deepcopy(CATALOG.data)
                data["models"]["opencode-hy4"][field] = value
                with self.assertRaises(ValueError):
                    Catalog(data)
