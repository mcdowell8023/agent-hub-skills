"""Offline process tests for queue-aware Qoder probes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dispatch_probes as probes


class QueueLogTests(unittest.TestCase):
    def test_only_exact_process_run_and_current_turn_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("run-p11", "run-p111", "latest"):
                folder = root / name
                folder.mkdir()
                (folder / "qodercli.log").write_text(
                    "2026-12-12T01:02:03+00:00 INFO operation=inference.queue.getStatus\n")
            self.assertTrue(probes.queued_since(root, {11}, 0))
            self.assertFalse(probes.queued_since(root, {1}, 0))
            self.assertFalse(probes.queued_since(root, {11}, time.time() + 99999999))

    def test_retry_after_is_read_only_from_the_matching_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "run-p11"
            folder.mkdir()
            (folder / "qodercli.log").write_text(
                "2026-12-12T01:02:03+00:00 INFO operation=inference.queue.getStatus retryAfterSeconds=75\n")
            self.assertEqual(probes.queued_retry_after(root, {11}, 0), 75)
            self.assertIsNone(probes.queued_retry_after(root, {1}, 0))


class AnswerQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cli = self.root / "fake-qoder"
        self.pid_file = self.root / "pid"
        self.cli.write_text(
            "#!/usr/bin/env python3\nimport os, pathlib, sys, time\n"
            "pathlib.Path(os.environ['PID_FILE']).write_text(str(os.getpid()))\n"
            + ("print('{\"isQueued\":true,\"retryAfterSeconds\":75}', flush=True)\n" if self.stream_queue else "")
            + "time.sleep(60)\n")
        self.cli.chmod(0o755)
        self.env = patch.dict(os.environ, {"HOME": str(self.root), "PID_FILE": str(self.pid_file)})
        self.env.start()
        self.addCleanup(self.env.stop)

    stream_queue = False

    def config(self):
        return {"adapter": "qoder-acp", "cli": str(self.cli)}

    def test_run_log_queue_exits_before_the_45_second_timeout(self):
        started = time.monotonic()
        errors = []
        def watch():
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if self.pid_file.exists():
                    folder = self.root / ".qoder-cn/logs/runs" / ("run-p" + self.pid_file.read_text())
                    folder.mkdir(parents=True, exist_ok=True)
                    stamp = datetime.now(timezone.utc).isoformat()
                    (folder / "qodercli.log").write_text(
                        stamp + " INFO operation=inference.queue.getStatus retryAfterSeconds=75\n")
                    return
                time.sleep(0.01)
            raise AssertionError("probe process did not start")
        import threading
        thread = threading.Thread(target=watch)
        thread.start()
        try:
            with self.assertRaises(probes.ProbeFailure) as caught:
                probes.answer(self.config(), "GLM-5.3-Flash", "RIFT_TEST")
        finally:
            thread.join()
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("isQueued", caught.exception.diagnostic)
        self.assertIn("retryAfterSeconds=75", caught.exception.diagnostic)

    def test_structured_stream_queue_is_also_an_early_exit(self):
        self.cli.write_text(
            "#!/usr/bin/env python3\nimport os, pathlib, time\n"
            "pathlib.Path(os.environ['PID_FILE']).write_text(str(os.getpid()))\n"
            "print('{\"isQueued\":true,\"retryAfterSeconds\":75}', flush=True)\n"
            "time.sleep(60)\n")
        started = time.monotonic()
        with self.assertRaises(probes.ProbeFailure) as caught:
            probes.answer(self.config(), "GLM-5.3-Flash", "RIFT_TEST")
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("retryAfterSeconds=75", caught.exception.diagnostic)

    def test_plain_timeout_is_not_reclassified_as_queue(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            probes.answer(self.config(), "GLM-5.3-Flash", "RIFT_TEST", timeout=0.2)


if __name__ == "__main__":
    unittest.main()
