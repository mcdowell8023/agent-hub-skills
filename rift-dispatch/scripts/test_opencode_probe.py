import ast
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import opencode_probe


BUILTIN = "opencode/hy4-flash-free"
AMD = "amd-token-factory/DeepSeek-V4.1-Flash"
LIGHTNING = "openrouter-verified/nvidia/nemotron-3.5-lightning:free"
SUPER_VL = "openrouter-verified/nvidia/nemotron-3.5-super-vl:free"
_DEFAULT_TEXT = object()


def receipt(nonce, path, costs=(0, 0), output=None, status="completed", error=None, text=_DEFAULT_TEXT):
    events = [{"type": "step_start", "part": {"type": "step-start"}}]
    if error:
        events.append({"type": "error", "error": error})
    events.append({
        "type": "tool_use",
        "part": {"type": "tool", "tool": "read",
                 "state": {"status": status, "input": {"path": Path(path).name},
                           "output": ("Read file check.txt, lines 1-1\n1: " + nonce) if output is None else output}},
    })
    if text is not None:
        value = nonce if text is _DEFAULT_TEXT else text
        events.append({"type": "text", "part": {"type": "text", "text": value}})
    events.extend({"type": "step_finish", "part": {"type": "step-finish", "cost": cost}}
                  for cost in costs)
    return "\n".join(json.dumps(event) for event in events) + "\n"


def alternate_receipt(nonce, path, costs=(0, 0)):
    rows = [json.loads(line) for line in receipt(nonce, path, costs).splitlines()]
    for row in rows:
        state = row["part"].get("state")
        if isinstance(state, dict) and isinstance(state.get("input"), dict):
            state["input"] = {"filePath": str(path)}
    return "\n".join(json.dumps({"type": "message.part.updated", "properties": {"part": row["part"]}})
                     for row in rows) + "\n"


class OpenCodeProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="rift-opencode-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state)}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def reset_state(self):
        shutil.rmtree(self.state, ignore_errors=True)

    def invoke(self, model=BUILTIN, output=None, rc=0, stderr="", side_effect=None):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if side_effect:
                return side_effect(argv, **kwargs)
            source = Path(kwargs["cwd"]) / "check.txt"
            nonce = source.read_text().strip()
            payload = receipt(nonce, source) if output is None else output(nonce, source)
            return subprocess.CompletedProcess(argv, rc, payload, stderr)

        with patch.object(opencode_probe, "_binary", return_value="opencode"), \
                patch.object(opencode_probe.subprocess, "run", side_effect=run):
            result = opencode_probe.probe(model)
        return result, calls

    def test_success_requires_read_exact_nonce_and_every_zero_cost_step(self):
        result, calls = self.invoke()
        self.assertEqual(result["eligible"], True)
        self.assertEqual(result["model"], BUILTIN)
        self.assertEqual(result["reason"], "verified-zero")
        self.assertIs(result["cached"], False)
        self.assertEqual(result["cooldownSeconds"], 0)
        argv, kwargs = calls[0]
        self.assertEqual(argv[:5], ["opencode", "run", "--standalone", "--format", "json"])
        self.assertNotIn("--archived", argv)
        self.assertEqual(argv[argv.index("--model") + 1], BUILTIN)
        self.assertEqual(argv[argv.index("--agent") + 1], "opencode")
        self.assertNotIn("--auto", argv)
        self.assertNotIn("--continue", argv)
        self.assertEqual(argv[-2], "--")
        self.assertNotRegex(argv[-1], r"RIFT_[0-9a-f]{10}")
        env = kwargs["env"]
        self.assertEqual(env["HOME"], str(Path(kwargs["cwd"]).parent))
        self.assertNotIn("OPENROUTER_API_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertIn("OPENCODE_CONFIG_CONTENT", env)
        self.assertAlmostEqual(kwargs["timeout"], min(opencode_probe.PROBE_TIMEOUT,
                                                     opencode_probe.BUILTIN_BUDGET_SECONDS), delta=0.1)
        self.assertFalse((Path(kwargs["cwd"]) / "check.txt").exists())

    def test_configuration_is_isolated_minimal_and_read_only(self):
        seen = {}

        def inspect(argv, **kwargs):
            config = json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
            seen.update(config=config, env=kwargs["env"], cwd=Path(kwargs["cwd"]))
            source = seen["cwd"] / "check.txt"
            nonce = source.read_text().strip()
            self.assertEqual(source.stat().st_mode & 0o222, 0)
            return subprocess.CompletedProcess(argv, 0, receipt(nonce, source), "")

        result, _ = self.invoke(side_effect=inspect)
        self.assertTrue(result["eligible"])
        config = seen["config"]
        self.assertEqual(config["mcp"], {})
        self.assertEqual(config["plugin"], [])
        self.assertEqual(config["instructions"], [])
        self.assertEqual(config["share"], "disabled")
        self.assertEqual(config["enabled_providers"], ["opencode"])
        self.assertEqual(config["permission"]["*"], "deny")
        self.assertEqual(config["permission"]["read"]["*"], "deny")
        self.assertEqual(config["permission"]["read"]["check.txt"], "allow")
        self.assertEqual(config["permission"]["read"]["./check.txt"], "allow")
        absolute = str(seen["cwd"] / "check.txt")
        self.assertEqual(config["permission"]["read"][absolute], "allow")
        self.assertEqual(config["agent"]["opencode"]["tools"], {"*": False, "read": True})
        self.assertNotIn("providers", config)
        self.assertNotIn("provider", config)
        self.assertEqual(seen["env"]["OPENCODE_DISABLE_AUTOUPDATE"], "true")
        self.assertEqual(seen["env"]["OPENCODE_DISABLE_DEFAULT_PLUGINS"], "true")

    def test_curated_configuration_has_only_the_selected_zero_price_model(self):
        seen = {}

        def inspect(argv, **kwargs):
            seen["config"] = json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
            seen["env"] = kwargs["env"]
            source = Path(kwargs["cwd"]) / "check.txt"
            nonce = source.read_text().strip()
            return subprocess.CompletedProcess(argv, 0, receipt(nonce, source), "")

        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-test-key",
                                     "OPENAI_API_KEY": "must-not-forward"}):
            result, _ = self.invoke(LIGHTNING, side_effect=inspect)
        self.assertTrue(result["eligible"])
        provider = seen["config"]["providers"]["openrouter-verified"]
        self.assertEqual(provider["package"], "@opencode/ai/providers/openai/chat")
        self.assertEqual(provider["env"], ["OPENROUTER_API_KEY"])
        self.assertEqual(provider["settings"]["baseURL"], "https://openrouter.ai/api/v1")
        self.assertEqual(provider["body"]["provider"]["max_price"],
                         {"prompt": 0, "completion": 0, "request": 0})
        self.assertEqual(set(provider["models"]), {"nvidia/nemotron-3.5-lightning:free"})
        self.assertEqual(provider["models"]["nvidia/nemotron-3.5-lightning:free"]["name"],
                         "Nemotron 3.5 Lightning Free")
        self.assertEqual(provider["models"]["nvidia/nemotron-3.5-lightning:free"]["limit"],
                         {"context": 1000000, "output": 65536})
        self.assertEqual(seen["config"]["enabled_providers"], ["openrouter-verified"])
        self.assertEqual(seen["config"]["share"], "disabled")
        self.assertEqual(seen["env"]["OPENROUTER_API_KEY"], "synthetic-test-key")
        self.assertNotIn("OPENAI_API_KEY", seen["env"])

    def test_new_curated_model_config_comes_only_from_catalog(self):
        from dispatch_catalog import CATALOG, Catalog
        data = copy.deepcopy(CATALOG.data)
        model_id = "openrouter-verified/acme/new-model:free"
        data["models"]["openrouter-acme"] = {
            "provider": "opencode", "id": model_id, "usage": "free", "publicOnly": True,
            "name": "Acme New Model Free", "limit": {"context": 12345, "output": 678},
        }
        data["freePool"].append("openrouter-acme")
        catalog = Catalog(data)
        with patch.object(opencode_probe, "CATALOG", catalog):
            self.assertEqual(opencode_probe._admitted(model_id)["name"], "Acme New Model Free")
            config = opencode_probe._config(model_id, Path("/tmp/check.txt"))
        provider = config["providers"]["openrouter-verified"]
        self.assertEqual(set(provider["models"]), {"acme/new-model:free"})
        self.assertEqual(provider["models"]["acme/new-model:free"], {
            "name": "Acme New Model Free", "limit": {"context": 12345, "output": 678}})

    def test_custom_provider_config_comes_from_catalog_without_openrouter_key(self):
        seen = {}

        def inspect(argv, **kwargs):
            seen["config"] = json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
            seen["env"] = kwargs["env"]
            source = Path(kwargs["cwd"]) / "check.txt"
            nonce = source.read_text().strip()
            return subprocess.CompletedProcess(argv, 0, receipt(nonce, source), "")

        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state)}, clear=True):
            result, _ = self.invoke(AMD, side_effect=inspect)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["model"], AMD)
        config = seen["config"]
        provider = config["providers"]["amd-token-factory"]
        self.assertEqual(provider["package"], "aisdk:@ai-sdk/openai-compatible")
        self.assertEqual(provider["settings"]["baseURL"], "http://127.0.0.1:8798/v1")
        self.assertEqual(provider["settings"]["apiKey"], "amd-shim-local")
        self.assertEqual(provider["models"], {"DeepSeek-V4.1-Flash": {
            "name": "DeepSeek V4.1 Flash", "limit": {"context": 128000, "output": 65536}}})
        self.assertEqual(config["enabled_providers"], ["amd-token-factory"])
        self.assertEqual(config["share"], "disabled")
        self.assertNotIn("OPENROUTER_API_KEY", seen["env"])
        self.assertEqual(opencode_probe._group(AMD), "custom")

    def test_attempt_timeout_is_bounded_by_remaining_round_budget(self):
        def run(argv, **kwargs):
            self.assertEqual(kwargs["timeout"], 7)
            source = Path(kwargs["cwd"]) / "check.txt"
            nonce = source.read_text().strip()
            return subprocess.CompletedProcess(argv, 0, receipt(nonce, source), "")
        with patch.object(opencode_probe.subprocess, "run", side_effect=run):
            result, _ = opencode_probe._attempt(BUILTIN, "opencode", timeout=7)
        self.assertTrue(result["eligible"])

    def test_round_budget_is_shared_and_reserves_curated_capacity(self):
        timeouts = []
        clock = [0.0]
        def attempt(model, binary, timeout=None):
            timeouts.append(timeout)
            if model == BUILTIN:
                clock[0] += 30
                return opencode_probe._result(model, False, "opencode-probe-failed", 60), 30
            return opencode_probe._result(model, True, "verified-zero"), 0
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-test-key"}), \
                patch.object(opencode_probe, "_binary", return_value="opencode"), \
                patch.object(opencode_probe.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(opencode_probe, "_attempt", side_effect=attempt):
            first = opencode_probe.probe(BUILTIN)
            blocked = opencode_probe.probe("opencode/deepseek-v4.1-flash-free")
            curated = opencode_probe.probe(LIGHTNING)
        self.assertFalse(first["eligible"])
        self.assertEqual(blocked["reason"], "opencode-probe-budget-exhausted")
        self.assertTrue(curated["eligible"])
        self.assertEqual(timeouts, [opencode_probe.BUILTIN_BUDGET_SECONDS,
                                    opencode_probe.CURATED_BUDGET_SECONDS])

    def test_budget_window_resets_for_the_next_round(self):
        clock = [0.0]
        def attempt(model, binary, timeout=None):
            elapsed = 15 if model.startswith("openrouter-verified/") else 30
            clock[0] += elapsed
            return opencode_probe._result(model, False, "opencode-probe-failed", 60), elapsed
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-test-key"}), \
                patch.object(opencode_probe, "_binary", return_value="opencode"), \
                patch.object(opencode_probe.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(opencode_probe, "_attempt", side_effect=attempt):
            opencode_probe.probe(LIGHTNING)
            opencode_probe.probe(BUILTIN)
            second = opencode_probe.probe(SUPER_VL)
        self.assertEqual(second["reason"], "opencode-probe-budget-exhausted")
        root = opencode_probe._state_root()
        path = root / "budget.json"
        budget = json.loads(path.read_text())
        budget["windowStarted"] = opencode_probe.time.time() - opencode_probe.PROBE_TIMEOUT - 1
        path.write_text(json.dumps(budget))
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-test-key"}), \
                patch.object(opencode_probe, "_binary", return_value="opencode"), \
                patch.object(opencode_probe.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(opencode_probe, "_attempt", side_effect=attempt):
            third = opencode_probe.probe(SUPER_VL)
        self.assertNotEqual(third["reason"], "opencode-probe-budget-exhausted")

    def test_curated_probe_requires_environment_authentication_without_reading_auth_files(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(opencode_probe.subprocess, "run") as run:
            result = opencode_probe.probe(SUPER_VL)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "opencode-auth-missing")
        run.assert_not_called()

    def test_arbitrary_paid_or_unknown_models_never_start(self):
        with patch.object(opencode_probe.subprocess, "run") as run:
            for model in ("opencode/step-5", "openrouter/anthropic/claude", "opencode/unknown",
                          "openrouter-verified/anthropic/claude", "not-a-model", ""):
                with self.subTest(model=model):
                    result = opencode_probe.probe(model)
                    self.assertFalse(result["eligible"])
                    self.assertEqual(result["reason"], "opencode-model-not-admitted")
        run.assert_not_called()

    def test_top_level_event_shape_and_alternate_message_part_shape(self):
        for alternate in (False, True):
            with self.subTest(alternate=alternate):
                def output(nonce, source):
                    return alternate_receipt(nonce, source) if alternate else receipt(nonce, source)
                result, _ = self.invoke(output=output)
                self.assertTrue(result["eligible"])

    def test_final_text_must_exactly_match_the_nonce(self):
        for text in (None, "", "prefix", "RIFT_deadbeef00"):
            with self.subTest(text=text):
                self.reset_state()
                result, _ = self.invoke(output=lambda n, p: receipt(n, p, text=text))
                self.assertFalse(result["eligible"])
                self.assertEqual(result["reason"], "opencode-answer-unverified")

    def test_read_must_complete_for_the_exact_synthetic_file(self):
        cases = {
            "wrong-file": lambda n, p: receipt(n, p.parent / "other.txt"),
            "failed-read": lambda n, p: receipt(n, p, status="error"),
            "running-read": lambda n, p: receipt(n, p, status="running"),
            "missing-output": lambda n, p: receipt(n, p, output=""),
            "near-match": lambda n, p: receipt(n, p, output=n + "X"),
            "wrong-answer": lambda n, p: receipt(n, p, output="RIFT_deadbeef00"),
        }
        for name, output in cases.items():
            with self.subTest(name=name):
                self.reset_state()
                result, _ = self.invoke(output=output)
                self.assertFalse(result["eligible"])
                self.assertEqual(result["reason"], "opencode-read-unverified")

    def test_assistant_echo_is_not_a_read_receipt(self):
        def output(nonce, source):
            rows = receipt(nonce, source).splitlines()
            return rows[0] + "\n" + json.dumps({"type": "text", "part": {"type": "text", "text": nonce}}) + "\n" + "\n".join(rows[2:])
        result, _ = self.invoke(output=output)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "opencode-read-unverified")

    def test_all_step_finish_events_must_explicitly_cost_zero(self):
        cases = {
            "no-step": lambda n, p: receipt(n, p, costs=()),
            "missing-cost": lambda n, p: json.dumps({"type": "step_finish", "part": {"type": "step-finish", "reason": "stop"}}) + "\n" + receipt(n, p),
            "nonzero": lambda n, p: receipt(n, p, costs=(0, 0.01)),
            "boolean": lambda n, p: receipt(n, p, costs=(False,)),
            "null": lambda n, p: receipt(n, p, costs=(None,)),
            "tiny-positive": lambda n, p: receipt(n, p, costs=("0." + "0" * 350 + "1",)),
        }
        for name, output in cases.items():
            with self.subTest(name=name):
                self.reset_state()
                result, _ = self.invoke(output=output)
                self.assertFalse(result["eligible"])
                self.assertEqual(result["reason"], "opencode-billing-unverified")

    def test_error_event_rejects_an_otherwise_valid_receipt(self):
        def output(nonce, source):
            return receipt(nonce, source, error={"name": "APIError", "data": {"message": "failed"}})
        result, _ = self.invoke(output=output)
        self.assertFalse(result["eligible"])

    def test_malformed_output_and_process_failure_are_safely_classified(self):
        result, _ = self.invoke(output=lambda n, p: "not-json\n")
        self.assertEqual(result["reason"], "opencode-output-invalid")
        self.reset_state()
        secret = "synthetic-private-token"
        result, _ = self.invoke(output=lambda n, p: "", rc=1, stderr=secret)
        self.assertEqual(result["reason"], "opencode-probe-failed")
        self.assertNotIn(secret, json.dumps(result))

    def test_timeout_has_bounded_cooldown_and_no_raw_diagnostic(self):
        def timeout(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output="synthetic-secret")
        result, _ = self.invoke(side_effect=timeout)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "opencode-probe-timeout")
        self.assertEqual(result["cooldownSeconds"], 300)
        self.assertNotIn("synthetic-secret", json.dumps(result))

    def test_success_is_short_cached_under_a_lock(self):
        first, first_calls = self.invoke()
        second, second_calls = self.invoke()
        self.assertTrue(first["eligible"])
        self.assertTrue(second["eligible"])
        self.assertIs(second["cached"], True)
        self.assertGreater(second["cacheRemaining"], 0)
        self.assertEqual(len(first_calls) + len(second_calls), 1)
        self.assertTrue(list(self.state.rglob("*.lock")))

    def test_failure_is_cached_without_retrying_on_every_route(self):
        output = lambda n, p: receipt(n, p, costs=(1,))
        first, first_calls = self.invoke(output=output)
        second, second_calls = self.invoke(output=output)
        self.assertFalse(first["eligible"])
        self.assertIs(second["cached"], True)
        self.assertGreater(second["cacheRemaining"], 0)
        self.assertEqual(len(first_calls) + len(second_calls), 1)

    def test_builtin_shared_limit_cools_all_builtin_models_but_not_curated(self):
        quota = lambda n, p: receipt(n, p, error={
            "name": "APIError", "data": {"statusCode": 429, "message": "Free usage limit reached"}})
        first, _ = self.invoke(output=quota)
        self.assertEqual(first["reason"], "opencode-shared-limit")
        second, calls = self.invoke("opencode/deepseek-v4.1-flash-free")
        self.assertEqual(second["reason"], "opencode-shared-limit")
        self.assertEqual(calls, [])
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic-test-key"}):
            curated, calls = self.invoke(LIGHTNING)
        self.assertTrue(curated["eligible"])
        self.assertEqual(len(calls), 1)

    def test_ordinary_429_is_model_local_not_shared_exhaustion(self):
        limited = lambda n, p: receipt(n, p, error={
            "name": "APIError", "data": {"statusCode": 429, "message": "Too many requests"}})
        first, _ = self.invoke(output=limited)
        self.assertNotEqual(first["reason"], "opencode-shared-limit")
        second, calls = self.invoke("opencode/deepseek-v4.1-flash-free")
        self.assertTrue(second["eligible"])
        self.assertEqual(len(calls), 1)

    def test_recent_success_durations_are_bounded_and_contain_no_prompt_data(self):
        self.invoke()
        files = list(self.state.rglob("durations.json"))
        self.assertEqual(len(files), 1)
        rows = json.loads(files[0].read_text())["recent"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["model"], BUILTIN)
        self.assertGreaterEqual(rows[0]["seconds"], 0)
        self.assertEqual(set(rows[0]), {"model", "seconds", "completed"})
        raw = files[0].read_text()
        self.assertNotIn("RIFT_", raw)
        self.assertNotIn("check.txt", raw)

    def test_binary_resolution_accepts_mac_fixed_path_without_path_entry(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home}, clear=True), \
                patch.object(opencode_probe.shutil, "which", return_value=None):
            binary = Path(home) / ".opencode/bin/opencode"
            binary.parent.mkdir(parents=True)
            binary.write_text("#!/bin/sh\n")
            binary.chmod(0o700)
            self.assertEqual(opencode_probe._binary(), str(binary))

    def test_source_is_python39_syntax_compatible(self):
        source = Path(opencode_probe.__file__).read_text()
        ast.parse(source, feature_version=(3, 9))


if __name__ == "__main__":
    unittest.main()
