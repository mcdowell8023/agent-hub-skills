import fcntl
import importlib.util
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "watch.py"
WATCH_SPEC = importlib.util.spec_from_file_location("rift_watch", SCRIPT)
WATCH = importlib.util.module_from_spec(WATCH_SPEC)
WATCH_SPEC.loader.exec_module(WATCH)
AGENT = "84ad0321-1b8b-43eb-995c-6e08df4b4df7"
OTHER = "66091ccf-8030-488b-8a98-4f1814bea2a7"
HEARTBEAT = "0123abcd"
THREAD = "2ed832d0-7e07-45cf-a01b-a4b0ecd61e45"
GOAL = "9a8a1b62-d9e8-4d60-a9d2-5dc92b8b5124"


def at(minutes=0):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


class WatchTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.env = dict(os.environ)
        self.env.update(
            PATH=str(self.root),
            HOME=str(self.root),
            XDG_STATE_HOME=str(self.root / "state"),
            PASEO_HOME=str(self.root / ".paseo"),
            PASEO_AGENT_ID=AGENT,
            PASEO_HOST="remote-fixture.invalid",
            FIXTURES=str(self.root),
        )
        self.state = self.root / "state" / "rift-unattended" / "watch.json"
        self.schedule = self.root / ".paseo" / "schedules" / (HEARTBEAT + ".json")
        self.schedule.parent.mkdir(mode=0o700, parents=True)
        self.schedule.parent.parent.chmod(0o700)
        client_id = self.schedule.parent.parent / "cli-client-id"
        client_id.write_text("cid_fixture")
        client_id.chmod(0o600)
        self.schedule_data = dict(
            id=HEARTBEAT,
            target={"type": "agent", "agentId": AGENT},
            status="active",
            nextRunAt=at(15),
            expiresAt=None,
            maxRuns=None,
            runs=[],
            prompt="sensitive fixture prompt",
        )
        self.write_schedule()
        self.write_daemon()
        self.write_agent()
        fake = self.root / "paseo"
        fake.write_text(
            "#!" + sys.executable + "\n" +
            """
import json, os, sys
from pathlib import Path
root = Path(os.environ["FIXTURES"])
args = sys.argv[1:]
assert args[:2] == ["--home", str(root / ".paseo")], args
assert "PASEO_HOST" not in os.environ
assert "PASEO_AGENT_ID" not in os.environ
args = args[2:]
if args == ["daemon", "status", "--json"]:
    print((root / "daemon.json").read_text())
elif args[:2] == ["agent", "inspect"] and args[-1] == "--json":
    marker = root / "complete_before_send"
    if marker.exists():
        if marker.read_text():
            path = root / ".paseo" / "schedules" / "0123abcd.json"
            schedule = json.loads(path.read_text())
            schedule["status"] = "completed"
            path.write_text(json.dumps(schedule))
        else:
            marker.write_text("inspected")
    marker = root / "remove_before_send"
    if marker.exists():
        if marker.read_text():
            (root / "paseo").rename(root / "paseo_removed")
            marker.unlink()
        else:
            marker.write_text("inspected")
    print((root / (args[2] + ".json")).read_text())
elif args[:4] == ["send", "--no-wait", "--behavior", "steer"] and args[-1] == "--json":
    with (root / "sent").open("a") as stream:
        print(json.dumps(args[4:6]), file=stream)
    if (root / "send_failure").exists():
        sys.exit(1)
    print(json.dumps({"agentId": args[4], "status": "sent"}))
else:
    sys.exit(23)
"""
        )
        fake.chmod(0o700)

    def write_schedule(self, **changes):
        self.schedule_data.update(changes)
        self.schedule.write_text(json.dumps(self.schedule_data))
        self.schedule.chmod(0o600)

    def write_daemon(self, **changes):
        data = {"localDaemon": "running", "connectedDaemon": "reachable", "workerPid": 42}
        data.update(changes)
        (self.root / "daemon.json").write_text(json.dumps(data))

    def write_agent(self, agent=AGENT, **changes):
        data = {
            "Id": agent,
            "Status": "idle",
            "Archived": False,
            "ArchivedAt": None,
            "PendingPermissions": [],
        }
        data.update(changes)
        (self.root / (agent + ".json")).write_text(json.dumps(data))

    def command(self, *args, returns=0, agent=AGENT):
        env = self.env.copy()
        if agent is None:
            env.pop("PASEO_AGENT_ID", None)
        else:
            env["PASEO_AGENT_ID"] = agent
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args], env=env, capture_output=True,
            text=True, timeout=8, check=False,
        )
        self.assertEqual(result.returncode, returns, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def enroll(self):
        return self.command("enroll", "--heartbeat", HEARTBEAT)

    def age_registration(self):
        data = json.loads(self.state.read_text())
        data["agents"][AGENT]["enrolled_at"] = at(-130)
        self.state.write_text(json.dumps(data))

    def record(self, index, offset, status="succeeded"):
        return {
            "id": str(index),
            "startedAt": at(offset - 1),
            "endedAt": None if status == "running" else at(offset),
            "status": status,
            "output": "sensitive fixture evidence",
            "error": "Agent already has an active run" if status == "failed" else None,
        }

    def sent(self):
        path = self.root / "sent"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def check(self, *args, agent=None):
        return self.command("check", *args, agent=agent)["checks"][0]

    def check_at(self, clock, *, deliver=True):
        with (
            patch.dict(os.environ, self.env, clear=True),
            patch.object(WATCH, "now", return_value=clock),
            patch.object(WATCH, "lookup_plan_window", return_value=self.quota_window),
        ):
            command = SimpleNamespace(command="check", deliver=deliver)
            return WATCH.execute(command)["checks"][0]

    def native_goal(self, *, handle=THREAD, launch_env=None):
        goal_home = self.root / "codex data?"
        goal_home.mkdir(mode=0o700)
        snapshot_dir = self.schedule.parent.parent / "agents" / "fixture-workspace"
        snapshot_dir.mkdir(parents=True)
        self.snapshot = snapshot_dir / (AGENT + ".json")
        self.snapshot.write_text(json.dumps({
            "id": AGENT, "provider": "codex",
            "persistence": {"provider": "codex", "nativeHandle": handle},
            "runtimeInfo": {"provider": "codex", "sessionId": THREAD},
            "launchEnv": launch_env if launch_env is not None else {"CODEX_SQLITE_HOME": str(goal_home)},
        }))
        self.goal_db = goal_home / "goals_1.sqlite"
        db = sqlite3.connect(self.goal_db)
        self.addCleanup(db.close)
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("CREATE TABLE thread_goals (thread_id TEXT PRIMARY KEY, goal_id TEXT, status TEXT, "
                   "token_budget INTEGER, tokens_used INTEGER NOT NULL DEFAULT 0)")
        db.execute("INSERT INTO thread_goals (thread_id, goal_id, status) VALUES (?, ?, 'active')", (THREAD, GOAL))
        db.commit()
        self.quota_window = {"state": "unknown", "reset_at": None}
        return db

    def test_active_goal_reports_natural_expiry_once_even_after_normal_alert(self):
        self.native_goal()
        self.enroll()
        self.write_schedule(nextRunAt=None)
        self.assertEqual(self.check("--deliver")["delivery"], "sent")
        self.write_schedule(status="completed", expiresAt=at(-1))
        self.assertEqual(self.check()["reason"], "heartbeat_expired")
        self.assertEqual(self.check("--deliver")["delivery"], "sent")
        self.schedule.unlink()
        self.assertEqual(self.check("--deliver")["delivery"], "deduplicated")
        self.assertEqual(len(self.sent()), 2)
        self.assertIn("expired", self.sent()[-1][1])
        self.assertNotIn(GOAL, self.sent()[-1][1])

    def test_deleted_heartbeat_respects_wait_and_pending_permissions(self):
        self.native_goal()
        self.enroll()
        self.command("wait", "--until", at(20))
        self.schedule.unlink()
        self.assertEqual(self.check("--deliver")["status"], "waiting")
        state = json.loads(self.state.read_text())
        state["agents"][AGENT]["wait_until"] = at(-1)
        self.state.write_text(json.dumps(state))
        self.write_agent(PendingPermissions=[{"id": "fixture-permission"}])
        self.check("--deliver")
        self.assertEqual(self.sent(), [])
        self.write_agent()
        self.assertEqual(self.check("--deliver")["delivery"], "sent")
        self.assertEqual(self.check("--deliver")["delivery"], "deduplicated")
        self.command("leave")
        self.assertEqual(self.command("check", "--deliver", agent=None), {"checks": []})
        self.assertEqual(len(self.sent()), 1)

    def test_bound_goal_suppresses_normal_and_terminal_alerts_on_state_or_identity_change(self):
        db = self.native_goal()
        self.enroll()
        for status in ("paused", "blocked", "complete", "budget_limited", "budgetLimited", "unknown"):
            with self.subTest(status=status):
                db.execute("UPDATE thread_goals SET status = ?", (status,))
                db.commit()
                self.write_schedule(status="active", expiresAt=None, nextRunAt=None)
                self.check("--deliver")
                self.write_schedule(status="completed", expiresAt=at(-1))
                self.check("--deliver")
                self.assertEqual(self.sent(), [])
        db.execute("UPDATE thread_goals SET status = 'active', goal_id = ?", (OTHER,))
        db.commit()
        self.write_schedule(status="active", expiresAt=None, nextRunAt=None)
        self.check("--deliver")
        self.schedule.unlink()
        self.check("--deliver")
        self.assertEqual(self.sent(), [])

    def test_cross_session_handle_cannot_authorize_terminal_notification(self):
        db = self.native_goal(handle=OTHER)
        db.execute("INSERT INTO thread_goals (thread_id, goal_id, status) VALUES (?, ?, 'active')", (OTHER, AGENT))
        db.commit()
        self.enroll()
        self.schedule.unlink()
        self.assertEqual(self.check("--deliver")["delivery"], "local_only")
        self.assertEqual(self.sent(), [])

    def test_binding_survives_timer_without_enrollment_environment_and_detects_exhaustion(self):
        self.native_goal(launch_env={})
        self.env["CODEX_SQLITE_HOME"] = str(self.goal_db.parent)
        self.enroll()
        del self.env["CODEX_SQLITE_HOME"]
        self.write_schedule(status="completed", maxRuns=1, runs=[self.record(1, -1)], nextRunAt=None)
        self.assertEqual(self.check("--deliver")["reason"], "heartbeat_max_runs")
        self.assertEqual(len(self.sent()), 1)

    def test_sqlite_accepts_group_writable_home_only_for_a_private_primary_group(self):
        self.native_goal()
        home = self.goal_db.parent
        home.chmod(0o775)
        uid, gid = os.getuid(), home.stat().st_gid
        owner = SimpleNamespace(pw_name="fixture", pw_uid=uid, pw_gid=gid)
        group = SimpleNamespace(gr_name="fixture", gr_mem=[])
        with patch("pwd.getpwuid", return_value=owner), patch("grp.getgrgid", return_value=group):
            with patch("pwd.getpwall", return_value=[owner]):
                self.assertEqual(WATCH.read_goal(home, THREAD), (GOAL, "active"))
                group.gr_mem = ["another-user"]
                with self.assertRaises(ValueError):
                    WATCH.read_goal(home, THREAD)
            group.gr_mem = []
            other = SimpleNamespace(pw_name="another-user", pw_uid=uid + 1, pw_gid=gid)
            with patch("pwd.getpwall", return_value=[owner, other]):
                with self.assertRaises(ValueError):
                    WATCH.read_goal(home, THREAD)
            home.chmod(0o777)
            with patch("pwd.getpwall", return_value=[owner]):
                with self.assertRaises(ValueError):
                    WATCH.read_goal(home, THREAD)

    @unittest.skipUnless(platform.system() == "Darwin", "Darwin system path aliases")
    def test_native_binding_accepts_darwin_var_alias_but_rejects_nested_symlink(self):
        self.native_goal()
        home = self.goal_db.parent.resolve()
        alias = Path("/var") / home.relative_to("/private/var")
        self.assertEqual(WATCH.sqlite_home({"CODEX_SQLITE_HOME": str(alias)}), home)
        nested = alias.parent / "goal-link"
        nested.symlink_to(home, target_is_directory=True)
        with self.assertRaises(ValueError):
            WATCH.sqlite_home({"CODEX_SQLITE_HOME": str(nested)})

    def test_native_plan_quota_waits_persists_retries_and_clears_on_active(self):
        db = self.native_goal()
        db.execute("UPDATE thread_goals SET status='usage_limited'")
        db.commit()
        enrollment = self.command("enroll", "--heartbeat", HEARTBEAT, "--recover-plan-quota")
        self.assertEqual(enrollment["recover_plan_quota"], True)
        self.write_schedule(nextRunAt=at(210))
        clock = datetime.now(timezone.utc)
        state = self.state.read_bytes()
        self.assertEqual(self.check_at(clock, deliver=False)["reason"], "plan_quota")
        self.assertEqual(self.state.read_bytes(), state)
        result = self.check_at(clock)
        retry = WATCH.timestamp(result["quota_retry_at"])
        self.assertEqual(retry, clock + timedelta(hours=1))
        self.assertEqual(self.sent(), [])
        self.check_at(retry - timedelta(seconds=1))
        self.assertEqual(self.sent(), [])
        result = self.check_at(retry)
        self.assertEqual(result["quota_delivery"], "sent")
        self.assertEqual(self.sent(), [[AGENT, "/goal resume"]])
        self.check_at(retry)
        self.assertEqual(len(self.sent()), 1)
        self.check_at(retry + timedelta(hours=1))
        self.assertEqual(len(self.sent()), 2)
        db.execute("UPDATE thread_goals SET status='active'")
        db.commit()
        self.assertEqual(self.check_at(retry + timedelta(hours=1))["reason"], "heartbeat_ok")
        self.assertNotIn("quota_retry_at", self.check_at(retry + timedelta(hours=1), deliver=False))

    def test_plan_quota_heartbeat_error_uses_exact_code_and_reset(self):
        self.native_goal()
        self.command("enroll", "--heartbeat", HEARTBEAT, "--recover-plan-quota")
        clock = datetime.now(timezone.utc)
        attempt = self.record(1, 0, "failed")
        attempt["endedAt"] = clock.isoformat()
        for error in ("429 Too Many Requests", "Payment required", "Permission denied",
                      'user text contains {"error":{"type":"usage_limit_reached"}}'):
            with self.subTest(error=error):
                attempt["error"] = error
                self.write_schedule(runs=[attempt], nextRunAt=at(150))
                self.assertEqual(self.check_at(clock)["reason"], "heartbeat_ok")
        retry = clock + timedelta(minutes=17)
        detail = json.dumps({"error": {"type": "usage_limit_reached", "resets_at": retry.timestamp()}})
        attempt["error"] = f"unexpected status 429 Too Many Requests: {detail}, url: fixture"
        self.write_schedule(runs=[attempt])
        self.write_agent(Status="error")
        self.assertEqual(self.check_at(clock)["quota_retry_at"], retry.isoformat())
        self.assertEqual(self.check_at(retry)["quota_delivery"], "sent")
        self.assertIn("same task", self.sent()[0][1])
        self.assertNotIn("/goal resume", self.sent()[0][1])
        self.check_at(retry + timedelta(hours=1))
        self.assertEqual(len(self.sent()), 1)

    def test_native_quota_error_retries_uncertain_delivery_only_in_next_window(self):
        db = self.native_goal()
        db.execute("UPDATE thread_goals SET status='usage_limited'")
        db.commit()
        self.command("enroll", "--heartbeat", HEARTBEAT, "--recover-plan-quota")
        self.write_schedule(nextRunAt=at(210))
        clock = datetime.now(timezone.utc)
        retry = WATCH.timestamp(self.check_at(clock)["quota_retry_at"])
        self.write_agent(Status="error", PendingPermissions=["pending"])
        self.check_at(retry)
        self.write_agent(Status="error", Archived=True)
        self.check_at(retry)
        self.assertEqual(self.sent(), [])
        self.write_agent(Status="error")
        (self.root / "send_failure").touch()
        result = self.check_at(retry)
        self.assertEqual(result["quota_delivery"], "uncertain")
        next_window = WATCH.timestamp(result["quota_retry_at"])
        self.check_at(next_window - timedelta(seconds=1))
        self.assertEqual(self.sent(), [[AGENT, "/goal resume"]])
        (self.root / "send_failure").unlink()
        self.assertEqual(self.check_at(next_window)["quota_delivery"], "sent")
        self.assertEqual(self.sent(), [[AGENT, "/goal resume"]] * 2)

    def test_native_quota_error_does_not_override_billing_failure(self):
        db = self.native_goal()
        db.execute("UPDATE thread_goals SET status='usage_limited'")
        db.commit()
        self.command("enroll", "--heartbeat", HEARTBEAT, "--recover-plan-quota")
        self.write_schedule(nextRunAt=at(210))
        clock = datetime.now(timezone.utc)
        retry = WATCH.timestamp(self.check_at(clock)["quota_retry_at"])
        attempt = self.record(1, 0, "failed")
        attempt["error"] = 'unexpected status 402 Payment Required: {"error":{"code":"payment_required"}}'
        self.write_schedule(runs=[attempt])
        self.write_agent(Status="error")
        self.assertEqual(self.check_at(retry)["reason"], "native_goal_usage_limited")
        self.assertEqual(self.sent(), [])

    def test_active_quota_error_retries_exec_failure_but_not_uncertain_delivery(self):
        self.native_goal()
        self.command("enroll", "--heartbeat", HEARTBEAT, "--recover-plan-quota")
        clock = datetime.now(timezone.utc)
        attempt = self.record(1, 0, "failed")
        attempt.update(endedAt=clock.isoformat(), error="usage_limit_reached")
        self.write_schedule(runs=[attempt], nextRunAt=at(240))
        self.write_agent(Status="error")
        retry = WATCH.timestamp(self.check_at(clock)["quota_retry_at"])
        (self.root / "remove_before_send").touch()
        result = self.check_at(retry)
        self.assertEqual(result["quota_delivery"], "retry")
        self.assertEqual(self.sent(), [])
        (self.root / "paseo_removed").rename(self.root / "paseo")
        (self.root / "send_failure").touch()
        retry = WATCH.timestamp(result["quota_retry_at"])
        result = self.check_at(retry)
        self.assertEqual(result["quota_delivery"], "uncertain")
        self.check_at(WATCH.timestamp(result["quota_retry_at"]))
        self.assertEqual(len(self.sent()), 1)

    def test_plan_quota_rechecks_goal_heartbeat_and_agent_before_recovery(self):
        db = self.native_goal()
        self.command("enroll", "--heartbeat", HEARTBEAT, "--recover-plan-quota")
        self.write_schedule(nextRunAt=at(210))
        clock = datetime.now(timezone.utc)
        db.execute("UPDATE thread_goals SET status='usageLimited'")
        db.commit()
        retry = WATCH.timestamp(self.check_at(clock)["quota_retry_at"])
        for goal_state in ("budgetLimited", "budget_limited", "paused", "blocked", "complete"):
            with self.subTest(goal_state=goal_state):
                db.execute("UPDATE thread_goals SET status=?", (goal_state,))
                db.commit()
                self.check_at(retry)
                self.assertEqual(self.sent(), [])
        db.execute("UPDATE thread_goals SET status='usageLimited'")
        db.commit()
        for status in ("running", "paused", "closed"):
            self.write_agent(Status=status)
            self.check_at(retry)
        self.write_agent(PendingPermissions=["pending"])
        self.check_at(retry)
        self.assertEqual(self.sent(), [])
        self.write_agent()
        self.write_schedule(expiresAt=retry.isoformat())
        self.check_at(retry)
        self.assertEqual(self.sent(), [])
        self.write_schedule(expiresAt=None, maxRuns=1, runs=[self.record(1, 0)])
        self.check_at(retry)
        self.assertEqual(self.sent(), [])
        self.write_schedule(maxRuns=None, runs=[])
        db.execute("UPDATE thread_goals SET goal_id='replacement'")
        db.commit()
        self.check_at(retry)
        self.assertEqual(self.sent(), [])
        self.command("leave")
        self.assertEqual(self.command("check", "--deliver"), {"checks": []})

    def test_account_window_defers_recovery_and_checks_actual_token_budget(self):
        db = self.native_goal()
        self.command("enroll", "--heartbeat", HEARTBEAT, "--recover-plan-quota")
        self.write_schedule(nextRunAt=at(210))
        db.execute("UPDATE thread_goals SET status='usage_limited'")
        db.commit()
        clock = datetime.now(timezone.utc)
        reset = clock + timedelta(minutes=15)
        self.quota_window = {"state": "limited", "reset_at": reset.isoformat()}
        self.assertEqual(self.check_at(clock)["quota_retry_at"], reset.isoformat())
        later = reset + timedelta(minutes=20)
        self.quota_window = {"state": "hard_limit", "reset_at": later.isoformat()}
        self.assertEqual(self.check_at(reset)["quota_retry_at"], later.isoformat())
        self.assertEqual(self.sent(), [])
        self.quota_window = {"state": "unknown", "reset_at": None}
        result = self.check_at(later)
        self.assertEqual(result["quota_delivery"], "hard_limit")
        self.assertEqual(self.sent(), [])
        later = WATCH.timestamp(result["quota_retry_at"])
        self.quota_window = {"state": "available", "reset_at": None}
        db.execute("UPDATE thread_goals SET token_budget=123, tokens_used=123")
        db.commit()
        self.assertEqual(self.check_at(later)["reason"], "native_goal_budget_limited")
        self.assertEqual(self.sent(), [])

    def test_quota_claim_rolls_back_when_heartbeat_completes_before_send(self):
        db = self.native_goal()
        self.command("enroll", "--heartbeat", HEARTBEAT, "--recover-plan-quota")
        self.write_schedule(nextRunAt=at(210))
        db.execute("UPDATE thread_goals SET status='usage_limited'")
        db.commit()
        clock = datetime.now(timezone.utc)
        due = WATCH.timestamp(self.check_at(clock)["quota_retry_at"])
        (self.root / "complete_before_send").touch()
        self.assertEqual(self.check_at(due)["quota_delivery"], "changed_before_send")
        self.assertEqual(self.sent(), [])

    def test_plan_quota_does_not_recover_without_opt_in(self):
        db = self.native_goal()
        self.enroll()
        db.execute("UPDATE thread_goals SET status='usage_limited'")
        db.commit()
        self.assertNotIn("quota_retry_at", self.check_at(datetime.now(timezone.utc) + timedelta(hours=2)))
        self.assertEqual(self.sent(), [])

    def test_enroll_requires_exact_full_owner_and_regular_schedule(self):
        self.command("enroll", "--heartbeat", "../escape", returns=2)
        self.command("enroll", "--heartbeat", HEARTBEAT, returns=2, agent=AGENT[:8])
        self.command("enroll", "--heartbeat", HEARTBEAT, returns=2, agent=OTHER)
        self.write_schedule(target={"type": "new-agent", "agentId": AGENT})
        self.command("enroll", "--heartbeat", HEARTBEAT, returns=2)
        self.assertFalse(self.state.exists())
        self.write_schedule(target={"type": "agent", "agentId": AGENT})
        elsewhere = self.root / "other.json"
        self.schedule.rename(elsewhere)
        self.schedule.symlink_to(elsewhere)
        self.command("enroll", "--heartbeat", HEARTBEAT, returns=2)

    def test_paseo_group_writable_schedule_is_trusted_inside_private_home(self):
        self.schedule.parent.chmod(0o775)
        self.schedule.chmod(0o664)
        result = self.enroll()
        self.assertEqual(result["target"], {"type": "agent", "agentId": AGENT})
        self.assertEqual(result["nextRunAt"], self.schedule_data["nextRunAt"])
        self.assertIsNone(result["maxRuns"])
        self.assertIsNone(result["expiresAt"])
        self.schedule.parent.parent.chmod(0o755)
        self.assertEqual(self.check()["reason"], "heartbeat_unverified")

    def test_enroll_rejects_stale_and_terminal_schedules(self):
        for changes in (
            {"status": "paused"},
            {"status": "completed"},
            {"nextRunAt": None},
            {"nextRunAt": at(-1)},
            {"expiresAt": at(-1)},
            {"expiresAt": at(1)},
            {"maxRuns": 1, "runs": [self.record(1, -1)]},
        ):
            with self.subTest(changes=changes):
                original = self.schedule_data.copy()
                self.write_schedule(**changes)
                self.command("enroll", "--heartbeat", HEARTBEAT, returns=2)
                self.assertFalse(self.state.exists())
                self.schedule_data = original

    def test_heartbeats_lists_only_own_safe_fields_without_writing(self):
        cadence = {"type": "every", "everyMs": 1_800_000}
        expires = at(60)
        self.write_schedule(name="My heartbeat", cadence=cadence, maxRuns=3, expiresAt=expires)
        for heartbeat, target in (
            ("1234abcd", {"type": "agent", "agentId": OTHER}),
            ("5678abcd", {"type": "new-agent", "config": {}}),
        ):
            record = dict(self.schedule_data, id=heartbeat, target=target, name="Private name")
            path = self.schedule.with_name(heartbeat + ".json")
            path.write_text(json.dumps(record))
            path.chmod(0o600)
        self.assertEqual(self.command("heartbeats"), {"heartbeats": [{
            "id": HEARTBEAT, "name": "My heartbeat", "type": "agent", "cadence": cadence,
            "status": "active", "nextRunAt": self.schedule_data["nextRunAt"],
            "maxRuns": 3, "expiresAt": expires,
        }]})
        self.assertFalse(self.state.parent.exists())
        enrollment = self.enroll()
        self.assertEqual(enrollment["maxRuns"], 3)
        self.assertEqual(enrollment["expiresAt"], expires)

    def test_lifecycle_is_private_idempotent_and_does_not_touch_heartbeat(self):
        self.assertEqual(self.command("check", agent=None), {"checks": []})
        self.assertFalse(self.state.parent.exists())
        self.enroll()
        self.assertEqual(self.state.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        initial = self.state.read_bytes()
        self.enroll()
        self.assertEqual(self.state.read_bytes(), initial)
        original = self.schedule.read_bytes()
        self.command("leave")
        self.assertFalse(self.command("status")["enrolled"])
        self.assertEqual(self.schedule.read_bytes(), original)

    def test_progress_deduplicates_all_references_and_keeps_them_private(self):
        self.enroll()
        self.command("progress", "--evidence", "first confidential reference")
        self.command("progress", "--evidence", "second confidential reference")
        initial = self.state.read_bytes()
        self.command("progress", "--evidence", "first confidential reference")
        self.assertEqual(self.state.read_bytes(), initial)
        self.assertNotIn(b"confidential", initial)

    def test_read_only_poll_and_delivery_dedup_even_when_process_restarts(self):
        self.enroll()
        self.write_schedule(nextRunAt=at(-5))
        before = self.state.read_bytes()
        self.assertEqual(self.check()["reason"], "next_run_overdue")
        self.assertEqual(before, self.state.read_bytes())
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.check("--deliver")["delivery"], "sent")
        self.check("--deliver")
        self.assertEqual(len(self.sent()), 1)
        recipient, message = self.sent()[0]
        self.assertEqual(recipient, AGENT)
        self.assertNotIn("sensitive", message)
        self.assertEqual(self.command("status")["alerts"][-1]["event"], "sent")
        self.write_schedule(nextRunAt=at(15))
        self.check("--deliver")
        self.write_schedule(nextRunAt=at(-5))
        self.check("--deliver")
        self.assertEqual(len(self.sent()), 2)

    def test_paused_completed_and_max_runs_or_expiry_suppress_delivery(self):
        self.enroll()
        self.write_schedule(status="paused", nextRunAt=None)
        self.assertEqual(self.check("--deliver")["reason"], "heartbeat_paused")
        self.write_schedule(status="completed")
        self.assertEqual(self.check("--deliver")["reason"], "heartbeat_completed")
        self.write_schedule(status="active", expiresAt=at(-1))
        self.assertEqual(self.check("--deliver")["reason"], "heartbeat_expired")
        self.write_schedule(expiresAt=None, maxRuns=1, runs=[self.record(1, -1)])
        self.assertEqual(self.check("--deliver")["reason"], "heartbeat_max_runs")
        self.write_schedule(runs=[self.record(1, -1, "running")])
        self.assertEqual(self.check("--deliver")["reason"], "heartbeat_final_run")
        self.assertEqual(self.sent(), [])

    def test_bad_data_fails_closed_and_missing_is_visible(self):
        self.enroll()
        self.schedule.write_text("{")
        self.assertEqual(self.check("--deliver")["status"], "unknown")
        self.schedule.unlink()
        self.assertEqual(self.check("--deliver")["reason"], "heartbeat_missing")
        self.write_schedule(target={"type": "agent", "agentId": OTHER})
        self.assertEqual(self.check("--deliver")["status"], "unknown")
        self.assertEqual(self.sent(), [])
        self.state.write_text("null")
        self.assertEqual(self.command("check", returns=2)["status"], "unknown")

    def test_daemon_status_accepts_local_pid_and_minimal_inspect(self):
        self.enroll()
        self.write_daemon(workerPid=None, pid=42)
        agent_fixture = self.root / (AGENT + ".json")
        agent_fixture.write_text(json.dumps(
            {"Id": AGENT, "Status": "idle", "Archived": False, "PendingPermissions": []}
        ))
        self.write_schedule(nextRunAt=None)
        self.assertEqual(self.check("--deliver")["delivery"], "sent")

    def test_terminal_heartbeat_gets_a_persistent_passive_alert(self):
        self.enroll()
        self.write_schedule(status="completed", nextRunAt=None)
        self.assertEqual(self.check("--deliver")["delivery"], "local_only")
        initial = self.state.read_bytes()
        self.check("--deliver")
        self.assertEqual(self.state.read_bytes(), initial)
        self.assertEqual(self.command("status")["alerts"][-1]["reason"], "heartbeat_completed")
        self.assertEqual(self.sent(), [])

    def test_unavailable_daemon_and_non_idle_or_unverified_agent_never_wake(self):
        self.enroll()
        self.write_schedule(nextRunAt=at(-5))
        self.write_daemon(localDaemon="stopped", connectedDaemon="not_probed")
        self.assertEqual(self.check("--deliver")["daemon"], "stopped")
        self.write_daemon()
        for changes in (
            {"Status": "running"}, {"Status": "closed"}, {"Status": "paused"},
            {"Archived": True}, {"Id": OTHER}, {"PendingPermissions": [{"id": "p"}]},
        ):
            with self.subTest(changes=changes):
                self.write_agent(**changes)
                self.check("--deliver")
                self.assertEqual(self.sent(), [])

    def test_consecutive_distinct_failures_since_evidence(self):
        self.enroll()
        self.age_registration()
        recent = self.record(1, -20, "failed")
        self.write_schedule(runs=[recent])
        self.assertEqual(self.check("--deliver")["status"], "ok")
        self.assertEqual(self.check("--deliver")["status"], "ok")
        self.write_schedule(runs=[recent, self.record(2, -5, "failed")])
        self.assertEqual(self.check()["reason"], "heartbeat_failures")
        self.command("progress", "--evidence", "verified check")
        self.assertEqual(self.check("--deliver")["status"], "ok")
        self.assertEqual(self.sent(), [])

    def test_success_without_evidence_and_wait_expires(self):
        self.enroll()
        self.age_registration()
        self.write_schedule(runs=[self.record(1, -50), self.record(2, -15)])
        self.assertEqual(self.check()["reason"], "progress_stale")
        self.command("wait", "--until", at(20))
        self.assertEqual(self.check("--deliver")["status"], "waiting")
        state = json.loads(self.state.read_text())
        state["agents"][AGENT]["wait_until"] = at(-1)
        self.state.write_text(json.dumps(state))
        self.assertEqual(self.check("--deliver")["reason"], "progress_stale")
        self.assertEqual(len(self.sent()), 1)

    def test_missing_cli_client_id_prevents_implicit_paseo_write(self):
        self.enroll()
        self.write_schedule(nextRunAt=None)
        client_id = self.schedule.parent.parent / "cli-client-id"
        client_id.unlink()
        before = self.state.read_bytes()
        self.assertEqual(self.check()["daemon"], "unknown")
        self.assertFalse(client_id.exists())
        self.assertEqual(self.state.read_bytes(), before)
        self.check("--deliver")
        self.assertEqual(self.sent(), [])

    def test_completion_during_final_inspection_prevents_send(self):
        self.enroll()
        self.write_schedule(nextRunAt=None)
        (self.root / "complete_before_send").touch()
        self.assertEqual(self.check("--deliver")["delivery"], "changed_before_send")
        self.assertEqual(self.sent(), [])

    def test_read_only_snapshot_is_available_while_write_lock_is_held(self):
        self.enroll()
        self.write_schedule(nextRunAt=None)
        with (self.state.parent / "watch.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.check()["reason"], "next_run_missing")
            self.assertEqual(self.command("check", "--deliver", returns=2)["reason"], "registry_busy")
        self.assertEqual(self.sent(), [])

    def test_pre_exec_failure_has_one_delayed_retry(self):
        self.enroll()
        self.write_schedule(nextRunAt=None)
        marker = self.root / "remove_before_send"
        marker.touch()
        self.assertEqual(self.check("--deliver")["delivery"], "retry")
        (self.root / "paseo_removed").rename(self.root / "paseo")
        self.assertEqual(self.check("--deliver")["delivery"], "retry_deferred")

        state = json.loads(self.state.read_text())
        state["agents"][AGENT]["incident"]["at"] = at(-6)
        self.state.write_text(json.dumps(state))
        marker.touch()
        self.assertEqual(self.check("--deliver")["delivery"], "failed")
        (self.root / "paseo_removed").rename(self.root / "paseo")
        self.assertEqual(self.check("--deliver")["delivery"], "deduplicated")
        self.assertEqual(self.sent(), [])

    def test_send_nonzero_is_ambiguous_and_is_not_retried(self):
        self.enroll()
        self.write_schedule(nextRunAt=None)
        (self.root / "send_failure").touch()
        self.assertEqual(self.check("--deliver")["delivery"], "uncertain")
        self.check("--deliver")
        self.assertEqual(len(self.sent()), 1)


if __name__ == "__main__":
    unittest.main()
