import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "scripts" / "install-launchagent.py"
LABEL = "io.rift.unattended.watch"
DOMAIN = f"gui/{os.getuid()}"
TARGET = f"{DOMAIN}/{LABEL}"
MUTATIONS = {"enable", "bootstrap", "disable", "bootout", "kickstart"}

FAKE_LAUNCHCTL = r"""
import json
import os
from pathlib import Path
import sys

command, *args = sys.argv[1:]
label = "io.rift.unattended.watch"
domain = f"gui/{os.getuid()}"
target = f"{domain}/{label}"
state_path = Path(os.environ["FAKE_STATE"])
state = json.loads(state_path.read_text())
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps([command, *args]) + "\n")

if command == "print-disabled" and args == [domain]:
    if state.get("no_domain"):
        print("Could not print domain: 125: Domain does not support specified action", file=sys.stderr)
        sys.exit(125)
    print("disabled services = {")
    if "disabled" in state:
        boolean = ["enabled", "disabled"] if not state.get("legacy") else ["false", "true"]
        print(f'    "{label}" => {boolean[state["disabled"]]}')
    if not state.get("partial_disabled_list"):
        print("}")
elif command == "print" and args == [target]:
    if state.get("unknown"):
        print("Could not print domain: 1: Operation not permitted", file=sys.stderr)
        sys.exit(1)
    if not state.get("loaded"):
        print(f"Bad request.\nCould not find service \"{label}\" in domain for user gui", file=sys.stderr)
        sys.exit(113)
    print(f"{target} = {{\n\tactive count = 0\n\tpath = {state['loaded']}")
    print("\tstate = not running\n\tlast exit code = 0\n}")
elif command == "enable" and args == [target]:
    state["disabled"] = False
elif command == "bootstrap" and args == [domain, str(Path.home() / "Library" / "LaunchAgents" / (label + ".plist"))]:
    if state.get("disabled") or state.get("loaded") or not Path(args[1]).is_file():
        sys.exit(5)
    if not state.get("skip_load"):
        state["loaded"] = args[1]
elif command == "disable" and args == [target]:
    if not state.get("skip_disable"):
        state["disabled"] = True
elif command == "bootout" and args == [target]:
    if not state.get("loaded"):
        sys.exit(113)
    state.pop("loaded")
else:
    sys.exit(f"Unexpected launchctl arguments: {command} {args!r}")
if command in {"enable", "bootstrap", "disable", "bootout"}:
    state_path.write_text(json.dumps(state))
"""


class LaunchAgentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "test home"
        self.volta = self.home / "volta tools"
        self.bin = self.home / ".local" / "bin"
        self.bin.mkdir(parents=True)
        (self.volta / "bin").mkdir(parents=True)
        for path in (self.bin / "paseo", self.volta / "bin" / "node"):
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)

        self.skill = self.root / 'skill & "watch"' / "scripts"
        self.skill.mkdir(parents=True)
        self.watch = self.skill / "watch.py"
        self.watch.write_text("# Example watch entry point\n")
        self.installer = self.skill / INSTALLER.name
        if INSTALLER.exists():
            shutil.copyfile(INSTALLER, self.installer)
        self.plist = self.home / "Library" / "LaunchAgents" / (LABEL + ".plist")
        self.fake = self.root / "fake launchctl"
        self.fake.write_text("#!/usr/bin/env python3\n" + FAKE_LAUNCHCTL)
        self.fake.chmod(0o755)
        self.python = self.root / "python tools" / "python3"
        self.python.parent.mkdir()
        self.python.symlink_to(sys.executable)
        self.log = self.root / "calls.jsonl"
        self.state = self.root / "launchctl state.json"
        self.state.write_text("{}")
        self.daemon_home = self.home / "paseo data"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.python.parent}:/usr/bin:/bin",
            "VOLTA_HOME": str(self.volta),
            "PASEO_HOME": str(self.daemon_home),
            "XDG_STATE_HOME": str(self.home / "app state"),
            "PASEO_AGENT_ID": "synthetic-agent",
            "FAKE_STATE": str(self.state),
            "FAKE_LOG": str(self.log),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run_installer(self, *args, expected=0):
        # The harness injects fake launchctl and a Darwin platform into the CLI entry point.
        runner = """
import importlib.util
import sys
from unittest.mock import patch

path, fake, python, *args = sys.argv[1:]
spec = importlib.util.spec_from_file_location("installer", path)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
with patch("platform.system", return_value="Darwin"), patch.object(sys, "executable", python):
    installer.LAUNCHCTL = fake
    raise SystemExit(installer.main(args))
"""
        result = subprocess.run(
            [sys.executable, "-c", runner, str(self.installer), str(self.fake), str(self.python), *args],
            env=self.env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, expected, result.stderr or result.stdout)
        return result

    def calls(self, *, changes_only=False):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return [call for call in calls if call[0] in MUTATIONS] if changes_only else calls

    def write_foreign_plist(self):
        self.plist.parent.mkdir(parents=True)
        self.plist.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": ["/bin/echo"]}))

    def test_default_dry_run_renders_paths_and_does_not_write_or_call_launchctl(self):
        result = self.run_installer()
        self.assertIn(str(self.plist), result.stdout)
        plan = plistlib.loads(result.stdout.split("\n", 1)[1].encode())
        self.assertEqual(plan["ProgramArguments"], [str(self.python), str(self.watch), "check", "--deliver"])
        self.assertEqual(plan["Label"], LABEL)
        self.assertEqual(plan["StartInterval"], 300)
        env = plan["EnvironmentVariables"]
        self.assertEqual(env["PASEO_HOME"], str(self.daemon_home))
        self.assertEqual(env["XDG_STATE_HOME"], self.env["XDG_STATE_HOME"])
        self.assertNotIn("PASEO_AGENT_ID", env)
        self.assertIn(str(self.bin), env["PATH"].split(":"))
        self.assertIn(str(self.home / ".volta" / "bin"), env["PATH"].split(":"))
        self.assertIn(str(self.volta / "bin"), env["PATH"].split(":"))
        self.assertEqual(env["VOLTA_HOME"], str(self.volta))
        self.assertFalse(self.plist.parent.exists())
        self.assertEqual(self.calls(), [])

    def test_install_and_check_readback_no_second_bootstrap(self):
        for command in ("--install", "--check", "--install"):
            with self.subTest(command=command):
                info = json.loads(self.run_installer(command).stdout)
                self.assertEqual(info["plist"], str(self.plist))
                self.assertTrue(info["loaded"])
                self.assertFalse(info["disabled"])
                self.assertEqual(info["launchd_state"], "not running")
                self.assertEqual(info["start_interval_seconds"], 300)
                self.assertEqual(info["last_exit_code"], 0)
                self.assertNotIn("next_run", info)
        self.assertEqual(self.calls(changes_only=True), [["bootstrap", DOMAIN, str(self.plist)]])

    def test_stop_disables_across_logins_then_reinstall_reenables(self):
        self.run_installer("--install")
        original = self.plist.read_bytes()
        for _ in range(2):
            result = json.loads(self.run_installer("--stop").stdout)
            self.assertFalse(result["loaded"])
            self.assertTrue(result["disabled"])
        self.assertEqual(self.plist.read_bytes(), original)
        check = json.loads(self.run_installer("--check", expected=1).stdout)
        self.assertTrue(check["disabled"])
        self.run_installer("--install")
        self.assertEqual(self.calls(changes_only=True), [
            ["bootstrap", DOMAIN, str(self.plist)],
            ["disable", TARGET], ["bootout", TARGET],
            ["enable", TARGET], ["bootstrap", DOMAIN, str(self.plist)],
        ])

    def test_rejects_unmanaged_plist_for_install_check_and_stop(self):
        self.write_foreign_plist()
        original = self.plist.read_bytes()
        for mode in ("--install", "--check", "--stop"):
            self.run_installer(mode, expected=1)
        self.assertEqual(self.plist.read_bytes(), original)
        self.assertEqual(self.calls(changes_only=True), [])

    def test_rejects_corrupt_plist_with_a_focused_error(self):
        self.plist.parent.mkdir(parents=True)
        self.plist.write_text('<?xml version="1.0"?><plist>')
        self.plist.chmod(0o600)
        result = self.run_installer("--install", expected=1)
        self.assertIn("Cannot read LaunchAgent plist", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.calls(changes_only=True), [])

    def test_rejects_same_label_loaded_from_another_path(self):
        self.run_installer("--install")
        self.state.write_text(json.dumps({"loaded": str(self.root / "different agent.plist")}))
        mutations = self.calls(changes_only=True)
        for mode in ("--install", "--check", "--stop"):
            self.run_installer(mode, expected=1)
        self.assertEqual(self.calls(changes_only=True), mutations)

    def test_refuses_symlink_at_plist_path(self):
        self.run_installer("--install")
        original = self.root / "original.plist"
        self.plist.rename(original)
        self.plist.symlink_to(original)
        before = self.calls(changes_only=True)
        for mode in ("--install", "--stop"):
            self.run_installer(mode, expected=1)
        self.assertTrue(self.plist.is_symlink())
        self.assertEqual(self.calls(changes_only=True), before)

    def test_unknown_job_or_absent_gui_session_is_not_a_missing_job(self):
        for state in ({"unknown": True}, {"no_domain": True}, {"partial_disabled_list": True}):
            self.state.write_text(json.dumps(state))
            with self.subTest(state=state):
                self.run_installer("--install", expected=1)
                self.assertFalse(self.plist.exists())
        self.assertEqual(self.calls(changes_only=True), [])

    def test_unconfirmed_launchctl_results_fail(self):
        self.state.write_text(json.dumps({"skip_load": True}))
        self.run_installer("--install", expected=1)
        self.state.write_text(json.dumps({"loaded": str(self.plist), "skip_disable": True}))
        self.run_installer("--stop", expected=1)
        self.assertNotIn(["bootout", TARGET], self.calls(changes_only=True))

    def test_legacy_disabled_boolean_is_read(self):
        self.state.write_text(json.dumps({"legacy": True, "disabled": True}))
        info = json.loads(self.run_installer("--install").stdout)
        self.assertTrue(info["loaded"])
        self.assertFalse(info["disabled"])
        self.assertIn(["enable", TARGET], self.calls(changes_only=True))


if __name__ == "__main__":
    unittest.main()
