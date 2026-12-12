"""Exercise the installed shell entry points without a provider account or network."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1]


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.skill = self.root / "rift-dispatch"
        shutil.copytree(SKILL, self.skill, ignore=shutil.ignore_patterns("__pycache__"))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.calls.touch()
        self.env = {
            "HOME": str(self.root), "PATH": f"{self.bin}:/usr/bin:/bin",
            "XDG_STATE_HOME": str(self.root), "TMPDIR": str(self.root), "CALLS": str(self.calls),
        }
        for name in ("paseo", "pi", "qoderclicn", "codebuddy", "codex", "rsw", "node"):
            cmd = self.bin / name
            cmd.write_text('#!/bin/sh\necho "${0##*/}" >> "$CALLS"\nexit 1\n')
            cmd.chmod(0o755)

    def cli(self, name, *args):
        exe = sys.executable if name.endswith(".py") else "bash"
        return subprocess.run([exe, str(self.skill / "scripts" / name), *args], cwd=self.root,
                              env=self.env, capture_output=True, text=True, timeout=12)

    def controller(self, code):
        (self.skill / "scripts" / "dispatch_control.py").write_text(code)

    def test_consistency_uses_current_controller_and_propagates_failure(self):
        self.controller('import sys\nprint(sys.argv[1:])\nsys.exit(9)\n')
        result = self.cli("consistency-check.py")
        self.assertEqual((result.returncode, result.stdout.strip()), (9, "['catalog-check']"))

    def test_historical_commands_name_the_snapshot_and_require_opt_in(self):
        for name in ("pipeline-test.py", "coverage-check.py"):
            with self.subTest(name=name):
                current = self.cli(name)
                self.assertNotEqual(current.returncode, 0)
                self.assertIn("--historical", current.stderr)
        for name in ("pipeline-test.py", "coverage-check.py", "consistency-check.py"):
            with self.subTest(name=name):
                replay = self.cli(name, "--historical")
                self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)
                self.assertIn("pre-personal-plans", replay.stdout)

    def test_general_and_codebuddy_aliases_enter_one_free_pool(self):
        self.controller("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        for name, options, expected in (
            ("probe-models.sh", [], []),
            ("probe-models.sh", ["--all"], []),
            ("probe-models.sh", ["--free"], []),
            ("probe-models.sh", ["qoderclicn/future-id"], ["--provider", "qoderclicn", "--model", "future-id"]),
            ("cb-probe.sh", [], ["--provider", "codebuddy"]),
            ("cb-probe.sh", ["--all"], ["--provider", "codebuddy"]),
            ("cb-probe.sh", ["future-release"], ["--provider", "codebuddy", "--model", "future-release"]),
        ):
            with self.subTest(name=name, options=options):
                result = self.cli(name, *options)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout), ["free-pool", *expected])
        self.assertEqual(self.calls.read_text(), "")

    def test_retired_and_ambiguous_targets_never_launch_providers(self):
        for name, args in (
            ("probe-models.sh", ["volcengine-retired/demo"]),
            ("cb-probe.sh", ["retired-a", "retired-b"]),
            ("probe-models.sh", ["--all", "retired/demo"]),
            ("probe-models.sh", ["--force", "codex/retired"]),
        ):
            with self.subTest(name=name, args=args):
                result = self.cli(name, *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls.read_text(), "")

    def test_codebuddy_alias_validates_actual_stdout_and_billing(self):
        catalog = self.skill / "model-catalog.json"
        data = json.loads(catalog.read_text())
        candidate = next(data["models"][key] for key in data["freePool"]
                         if data["models"][key]["provider"] == "codebuddy-code")
        candidate["id"] = "free-model-after-a-rename"
        catalog.write_text(json.dumps(data))
        self.env["FREE_ID"] = candidate["id"]
        (self.bin / "paseo").write_text("""#!/usr/bin/env python3
import json, os, sys
if sys.argv[1:3] != ['provider', 'models']:
    sys.exit(1)
mode = os.environ['MODE']
model = 'some-other-id' if mode == 'delisted' else os.environ['FREE_ID']
rate = '0.10x Credit' if mode == 'priced' else '0x Credit'
print(json.dumps([{'id': model, 'description': rate}]))
""")
        binary = self.bin / "codebuddy"
        binary.write_text("""#!/usr/bin/env python3
import json, os, sys
model = sys.argv[sys.argv.index('--model') + 1]
with open(os.environ['CALLS'], 'a') as out:
    print(model, file=out)
mode = os.environ['MODE']
answer = sys.argv[-1].split()[-1] if mode != 'wrong-answer' else 'echo'
event = {'type': 'result', 'subtype': 'success', 'responseModel': 'different' if mode == 'alias' else model, 'result': answer}
if mode != 'missing':
    event['rawUsage'] = {'credit': 1 if mode == 'billed' else 0}
print(json.dumps([event]), file=sys.stderr if mode == 'stderr' else sys.stdout)
""")
        for mode in ("ok", "missing", "billed", "wrong-answer", "alias", "stderr", "delisted", "priced"):
            with self.subTest(mode=mode):
                self.env["MODE"] = mode
                self.calls.write_text("")
                result = self.cli("cb-probe.sh")
                self.assertEqual(result.returncode == 0, mode == "ok", result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["eligible"], mode == "ok")
                calls = [name for name in self.calls.read_text().splitlines() if name != "rsw"]
                self.assertEqual(calls, [] if mode in ("delisted", "priced") else [candidate["id"]])

    def test_opencode_catalog_name_patterns_do_not_admit_models(self):
        # An old OpenCode caller must never be offered a model on a different host.
        for args in ([], ["--plain"]):
            with self.subTest(args=args):
                result = self.cli("opencode-free-models.sh", *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls.read_text(), "")
                if args:
                    self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
