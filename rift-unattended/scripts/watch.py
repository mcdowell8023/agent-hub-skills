#!/usr/bin/env python3
"""Monitor explicitly enrolled local Paseo agents and their own heartbeats."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import subprocess
import tempfile


AGENT_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
HEARTBEAT_ID = re.compile(r"[0-9a-f]{8}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")
STALE_AFTER = timedelta(minutes=90)
RETRY_AFTER = timedelta(minutes=5)
CLI_TIMEOUT = 8
MAX_TRIES = 2
AUDIT_LIMIT = 50
ALERTS = {
    "next_run_missing": "the heartbeat has no next run",
    "next_run_overdue": "the next heartbeat run is overdue",
    "heartbeat_failures": "at least two consecutive heartbeat runs failed",
    "progress_stale": "heartbeat runs succeeded but no new evidence was recorded for 90 minutes",
}
TERMINAL_ALERTS = {
    "heartbeat_missing": "the enrolled heartbeat is missing",
    "heartbeat_expired": "the enrolled heartbeat has expired",
    "heartbeat_max_runs": "the enrolled heartbeat has reached its run limit",
}
SQLITE_HOME_KEYS = ("CODEX_SQLITE_HOME", "CODEX_HOME", "HOME")


class WatchError(Exception):
    pass


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value):
        raise ValueError("invalid timestamp")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def optional_timestamp(value):
    return None if value is None else timestamp(value)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def verify_metadata(info, file_type, forbidden_bits):
    if not file_type(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & forbidden_bits:
        raise ValueError("untrusted file or directory")


def verify_directory(path, private=False):
    verify_metadata(path.lstat(), stat.S_ISDIR, 0o077 if private else 0o022)


@contextmanager
def open_owned(path, flags=os.O_RDONLY, forbidden_bits=0o077, dir_fd=None):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dir_fd)
    try:
        verify_metadata(os.fstat(fd), stat.S_ISREG, forbidden_bits)
        yield fd
    finally:
        os.close(fd)


def read_json(path, **options):
    with open_owned(path, **options) as fd, open(fd, encoding="utf-8", closefd=False) as stream:
        return json.load(stream)


class Registry:
    def __init__(self):
        state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        if not state_home.is_absolute():
            raise WatchError("state_home_not_absolute")
        self.directory = state_home / "rift-unattended"
        self.path = self.directory / "watch.json"

    def read(self):
        try:
            verify_directory(self.directory, private=True)
            data = read_json(self.path)
        except FileNotFoundError:
            return {"version": 1, "agents": {}}
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("agents"), dict):
            raise ValueError("invalid registry")
        for agent, entry in data["agents"].items():
            validate_entry(agent, entry)
        return data

    @contextmanager
    def locked(self, create=False):
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        verify_directory(self.directory, private=True)
        with open_owned(self.directory / "watch.lock", os.O_RDWR | os.O_CREAT) as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WatchError("registry_busy") from None
            yield self.read()

    def write(self, data):
        # Flush both the snapshot and its directory before allowing a send.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as stream:
            temp_path = Path(stream.name)
            try:
                json.dump(data, stream, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(temp_path, self.path)
                fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            finally:
                temp_path.unlink(missing_ok=True)


def validate_entry(agent, entry):
    if not matches(AGENT_ID, agent) or not isinstance(entry, dict):
        raise ValueError("invalid registration")
    if not Path(entry["home"]).is_absolute() or not matches(HEARTBEAT_ID, entry["heartbeat"]):
        raise ValueError("invalid registration")
    timestamp(entry["enrolled_at"])
    optional_timestamp(entry["progress_at"])
    optional_timestamp(entry["wait_until"])
    if not isinstance(entry["evidence"], list) or not isinstance(entry["alerts"], list):
        raise ValueError("invalid registration history")
    validate_incident(entry["incident"], ALERTS)
    validate_incident(entry.get("terminal_incident"), TERMINAL_ALERTS)
    binding = entry.get("native_goal")
    if binding is not None and (
        not matches(AGENT_ID, binding["thread"]) or not isinstance(binding["goal"], str)
        or not binding["goal"] or not Path(binding["sqlite_home"]).is_absolute()
        or not isinstance(binding["launch_env"], dict)
    ):
        raise ValueError("invalid native goal binding")


def validate_incident(incident, reasons):
    if incident is None:
        return
    if type(incident["tries"]) is not int or not 0 <= incident["tries"] <= MAX_TRIES:
        raise ValueError("invalid delivery attempts")
    if incident["state"] not in ("pending", "claimed", "retry", "sent", "queued", "uncertain", "failed"):
        raise ValueError("invalid delivery state")
    if incident["reason"] not in reasons:
        raise ValueError("invalid alert reason")
    timestamp(incident["at"])


def current_home():
    home = Path(os.environ.get("PASEO_HOME") or Path.home() / ".paseo")
    if not home.is_absolute():
        raise WatchError("paseo_home_not_absolute")
    return os.path.abspath(home)


@contextmanager
def open_paseo_directory(home, name):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    home_fd = os.open(home, flags)
    try:
        info = os.fstat(home_fd)
        verify_metadata(info, stat.S_ISDIR, 0o022)
        # Paseo can create group-writable schedules under a private home.
        forbidden_bits = 0o022 if info.st_mode & 0o077 else 0o002
        directory = os.open(name, flags, dir_fd=home_fd)
        try:
            verify_metadata(os.fstat(directory), stat.S_ISDIR, forbidden_bits)
            yield directory, forbidden_bits
        finally:
            os.close(directory)
    finally:
        os.close(home_fd)


def read_schedule(store, heartbeat):
    fd, forbidden_bits = store
    schedule = read_json(heartbeat + ".json", dir_fd=fd, forbidden_bits=forbidden_bits)
    if not isinstance(schedule, dict) or schedule.get("id") != heartbeat:
        raise ValueError("invalid heartbeat")
    if not isinstance(schedule.get("target"), dict):
        raise ValueError("invalid heartbeat target")
    return schedule


def targets_agent(schedule, agent):
    target = schedule["target"]
    return target.get("type") == "agent" and target.get("agentId") == agent


def owned_schedule(home, heartbeat, agent):
    with open_paseo_directory(home, "schedules") as store:
        schedule = read_schedule(store, heartbeat)
    if not targets_agent(schedule, agent):
        raise ValueError("heartbeat target mismatch")
    return schedule


def cadence_summary(cadence):
    if cadence["type"] == "every" and type(cadence["everyMs"]) is int and cadence["everyMs"] > 0:
        return {"type": "every", "everyMs": cadence["everyMs"]}
    if cadence["type"] == "cron" and isinstance(cadence["expression"], str):
        result = {"type": "cron", "expression": cadence["expression"]}
        if "timezone" in cadence:
            if not isinstance(cadence["timezone"], str):
                raise ValueError("invalid heartbeat timezone")
            result["timezone"] = cadence["timezone"]
        return result
    raise ValueError("invalid heartbeat cadence")


def list_heartbeats(home, agent):
    result = {"heartbeats": []}
    try:
        with open_paseo_directory(home, "schedules") as store:
            for filename in sorted(os.listdir(store[0])):
                if not filename.endswith(".json") or not matches(HEARTBEAT_ID, filename[:-5]):
                    continue
                try:
                    schedule = read_schedule(store, filename[:-5])
                    if not targets_agent(schedule, agent):
                        continue
                    if (schedule["name"] is not None and not isinstance(schedule["name"], str)
                            or schedule["status"] not in ("active", "paused", "completed")):
                        raise ValueError("invalid heartbeat summary")
                    optional_timestamp(schedule.get("nextRunAt"))
                    optional_timestamp(schedule["expiresAt"])
                    max_runs = schedule["maxRuns"]
                    if max_runs is not None and (type(max_runs) is not int or max_runs < 1):
                        raise ValueError("invalid run limit")
                    result["heartbeats"].append({
                        "id": schedule["id"], "name": schedule["name"], "type": "agent",
                        "cadence": cadence_summary(schedule["cadence"]), "status": schedule["status"],
                        "nextRunAt": schedule.get("nextRunAt"),
                        "maxRuns": max_runs, "expiresAt": schedule["expiresAt"],
                    })
                except (OSError, ValueError, TypeError, KeyError):
                    result.update(status="unknown", reason="heartbeat_listing_incomplete")
    except FileNotFoundError:
        return result
    except (OSError, ValueError):
        raise WatchError("heartbeat_store_unverified") from None
    return result


def agent_snapshot(home, agent):
    filename = agent + ".json"
    records = []

    def read_snapshot(directory):
        try:
            records.append(read_json(filename, dir_fd=directory, forbidden_bits=forbidden))
        except FileNotFoundError:
            pass

    with open_paseo_directory(home, "agents") as (parent, forbidden):
        read_snapshot(parent)
        for workspace in os.listdir(parent):
            info = os.stat(workspace, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode):
                continue
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
            directory = os.open(workspace, flags, dir_fd=parent)
            try:
                verify_metadata(os.fstat(directory), stat.S_ISDIR, forbidden)
                read_snapshot(directory)
            finally:
                os.close(directory)
    if len(records) != 1 or records[0]["id"] != agent:
        raise ValueError("unverified agent snapshot")
    return records[0]


def native_identity(home, agent):
    snapshot = agent_snapshot(home, agent)
    runtime, persistence = snapshot["runtimeInfo"], snapshot["persistence"]
    thread = runtime["sessionId"]
    if (snapshot.get("provider") != "codex" or runtime["provider"] != "codex"
            or persistence["provider"] != "codex" or not matches(AGENT_ID, thread)
            or persistence["nativeHandle"] != thread):
        raise ValueError("unverified Codex thread")
    launch_env = snapshot.get("launchEnv", {})
    if not isinstance(launch_env, dict):
        raise ValueError("invalid launch environment")
    overrides = {key: launch_env[key] for key in SQLITE_HOME_KEYS if key in launch_env}
    if any(not isinstance(value, str) for value in overrides.values()):
        raise ValueError("invalid home override")
    return thread, overrides


def sqlite_home(overrides):
    env = {key: os.environ.get(key) for key in SQLITE_HOME_KEYS}
    env.update(overrides)
    codex_home = env["CODEX_HOME"] or str(Path(env["HOME"] or Path.home()) / ".codex")
    home = Path(env["CODEX_SQLITE_HOME"] or codex_home)
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise ValueError("unverified SQLite home")
    return home


def verify_sqlite_home(home):
    info = home.lstat()
    verify_metadata(info, stat.S_ISDIR, 0o002)
    if not info.st_mode & 0o020:
        return
    uid = os.getuid()
    try:
        owner = pwd.getpwuid(uid)
        group = grp.getgrgid(info.st_gid)
    except KeyError:
        raise ValueError("unverified SQLite home group") from None
    if (owner.pw_gid != info.st_gid or group.gr_name != owner.pw_name
            or set(group.gr_mem) - {owner.pw_name}
            or any(member.pw_gid == info.st_gid and member.pw_uid != uid for member in pwd.getpwall())):
        raise ValueError("untrusted SQLite home group")


def read_goal(home, thread):
    verify_sqlite_home(home)
    database = home / "goals_1.sqlite"
    with open_owned(database, forbidden_bits=0o022) as fd:
        header = os.read(fd, 20)
    if not header.startswith(b"SQLite format 3\x00"):
        raise ValueError("invalid Codex goal store")
    # Read the live WAL. Require its sidecars so a probe cannot create them.
    if header[18:20] == b"\x02\x02":
        for suffix in ("-wal", "-shm"):
            verify_metadata(Path(str(database) + suffix).lstat(), stat.S_ISREG, 0o022)
    conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        conn.execute("PRAGMA query_only = ON")
        rows = conn.execute(
            "SELECT goal_id, status FROM thread_goals WHERE thread_id = ?", (thread,),
        ).fetchmany(2)
    finally:
        conn.close()
    if len(rows) != 1 or not isinstance(rows[0][0], str) or not rows[0][0]:
        raise ValueError("unverified native goal")
    return rows[0]


def bind_native_goal(home, agent):
    try:
        thread, overrides = native_identity(home, agent)
        database_home = sqlite_home(overrides)
        goal, _ = read_goal(database_home, thread)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return None
    return {"thread": thread, "goal": goal, "sqlite_home": str(database_home), "launch_env": overrides}


def native_goal_status(agent, entry):
    binding = entry.get("native_goal")
    if binding is None:
        return "unbound"
    try:
        thread, overrides = native_identity(entry["home"], agent)
        if thread != binding["thread"] or overrides != binding["launch_env"]:
            return "changed"
        goal, state = read_goal(Path(binding["sqlite_home"]), thread)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return "unknown"
    if goal != binding["goal"]:
        return "changed"
    return "active" if state == "active" else "inactive"


def heartbeat_condition(schedule, entry, clock):
    status = schedule["status"]
    if status == "paused":
        return "inactive", "heartbeat_paused"
    if status not in ("active", "completed"):
        raise ValueError("unrecognized heartbeat status")
    expires = optional_timestamp(schedule["expiresAt"])
    if expires is not None and expires <= clock:
        return "inactive", "heartbeat_expired"
    limit = schedule["maxRuns"]
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("invalid run limit")
    runs = schedule["runs"]
    if not isinstance(runs, list):
        raise ValueError("invalid heartbeat runs")

    distinct = {}
    for run in runs:
        run_id = run["id"]
        state = run["status"]
        started = timestamp(run["startedAt"])
        ended = optional_timestamp(run["endedAt"])
        if not isinstance(run_id, str) or not run_id or state not in ("running", "failed", "succeeded"):
            raise ValueError("invalid heartbeat run")
        if (ended is None) != (state == "running") or (ended is not None and ended < started):
            raise ValueError("invalid run times")
        record = state, started, ended
        if run_id in distinct and distinct[run_id] != record:
            raise ValueError("conflicting heartbeat runs")
        distinct[run_id] = record

    finished = [(ended, state) for state, _, ended in distinct.values() if ended is not None]
    if limit is not None:
        if len(finished) >= limit:
            return "inactive", "heartbeat_max_runs"
        if len(distinct) >= limit:
            return "inactive", "heartbeat_final_run"
    if status == "completed":
        return "inactive", "heartbeat_completed"
    next_run = optional_timestamp(schedule.get("nextRunAt"))
    if next_run is None:
        return "alert", "next_run_missing"
    if next_run <= clock:
        return "alert", "next_run_overdue"

    baseline = timestamp(entry["progress_at"] or entry["enrolled_at"])
    # The store appends runs in start order, including busy attempts.
    recent = [state for ended, state in finished if baseline < ended <= clock]
    if recent[-2:] == ["failed", "failed"]:
        return "alert", "heartbeat_failures"
    if clock - baseline >= STALE_AFTER and recent.count("succeeded") >= 2:
        return "alert", "progress_stale"
    return "ok", "heartbeat_ok"


def paseo(home, *args):
    env = os.environ.copy()
    for name in ("PASEO_HOST", "PASEO_AGENT_ID"):
        env.pop(name, None)
    result = subprocess.run(
        ["paseo", "--home", home, *args, "--json"],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=CLI_TIMEOUT, check=True,
    )
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError("invalid Paseo response")
    return data


def daemon_status(home):
    try:
        # Paseo creates a client ID on first connection. Only probe initialized homes.
        with open_owned(Path(home) / "cli-client-id") as fd:
            if not os.read(fd, 4096).strip():
                return "unknown"
        daemon = paseo(home, "daemon", "status")
        if daemon["localDaemon"] in ("stopped", "not_ready"):
            return daemon["localDaemon"]
        if daemon["localDaemon"] == "running":
            if daemon["connectedDaemon"] in ("not_probed", "unreachable", "auth_required", "auth_failed"):
                return daemon["connectedDaemon"]
            pid = daemon.get("workerPid") or daemon.get("pid")
            if daemon["connectedDaemon"] == "reachable" and type(pid) is int and pid > 0:
                return "running"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass
    return "unknown"


def agent_status(home, agent):
    try:
        item = paseo(home, "agent", "inspect", agent)
        if item["Id"] == agent and type(item["Archived"]) is bool and isinstance(item["PendingPermissions"], list):
            if item["Archived"] or item.get("ArchivedAt") is not None:
                return "archived"
            if item["PendingPermissions"]:
                return "permission_pending"
            if item["Status"] in ("idle", "running", "closed", "paused", "initializing", "error"):
                return item["Status"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass
    return "unknown"


def schedule_status(agent, entry):
    try:
        schedule = owned_schedule(entry["home"], entry["heartbeat"], agent)
        return heartbeat_condition(schedule, entry, now())
    except FileNotFoundError:
        return "alert", "heartbeat_missing"
    except (OSError, ValueError, TypeError, KeyError):
        return "unknown", "heartbeat_unverified"


def observe(agent, entry):
    home = entry["home"]
    state, reason = schedule_status(agent, entry)
    result = {"agent": agent, "heartbeat": entry["heartbeat"], "status": state, "reason": reason}
    terminal = reason in TERMINAL_ALERTS
    if state == "unknown" or (state == "inactive" and not terminal):
        return result
    wait_until = optional_timestamp(entry["wait_until"])
    if wait_until is not None and wait_until > now():
        return dict(result, status="waiting", reason="bounded_wait", wait_until=entry["wait_until"])
    goal = native_goal_status(agent, entry)
    result["native_goal"] = goal
    if terminal and goal != "active":
        return result
    if goal not in ("active", "unbound"):
        return dict(result, status="unknown" if goal == "unknown" else "inactive",
                    signal=reason, reason="native_goal_" + goal)
    result["daemon"] = daemon_status(home)
    if result["daemon"] != "running":
        return dict(result, status="unknown", signal=reason, reason="daemon_unverified")
    result["agent_status"] = agent_status(home, agent)
    if result["agent_status"] == "unknown":
        return dict(result, status="unknown", signal=reason, reason="agent_unverified")
    if result["agent_status"] in ("archived", "closed", "paused"):
        result.update(status="inactive", reason="agent_" + result["agent_status"])
    return result


def audit(entry, event, reason):
    entry["alerts"].append({"at": now().isoformat(), "event": event, "reason": reason})
    del entry["alerts"][:-AUDIT_LIMIT]


def send_alert(home, agent, reason):
    description = TERMINAL_ALERTS[reason] if reason in TERMINAL_ALERTS else ALERTS[reason]
    message = (
        "Rift unattended check: " + description +
        ". Verify current task and heartbeat status, then report findings. "
        "Report the last progress, blockers, and any action needed from the user. "
        "Report only. Do not restart work, extend or recreate the heartbeat, or delegate."
    )
    try:
        receipt = paseo(home, "send", "--no-wait", "--behavior", "steer", agent, message)
    except OSError as error:
        # Only retry known exec failures. A lost response or nonzero exit may follow delivery.
        if error.errno in (errno.ENOENT, errno.EACCES, errno.ENOEXEC):
            return "retry"
        return "uncertain"
    except (subprocess.SubprocessError, ValueError):
        return "uncertain"
    if receipt.get("agentId") == agent and receipt.get("status") in ("sent", "queued"):
        return receipt["status"]
    return "uncertain"


def deliver(registry, data, agent, entry, result):
    state, reason = result["status"], result["reason"]
    terminal = reason in TERMINAL_ALERTS
    if reason == "heartbeat_completed" or (terminal and result["native_goal"] != "active"):
        if entry.get("local_alert") != reason:
            entry["local_alert"] = reason
            audit(entry, "local_only", reason)
            registry.write(data)
        result["delivery"] = "local_only"
        return
    if state in ("ok", "alert") and not terminal and entry.get("local_alert") is not None:
        entry["local_alert"] = None
        registry.write(data)
    if (state == "ok" or (state == "inactive" and not reason.startswith("native_goal_"))) and not terminal:
        if entry["incident"] is None:
            return
        entry["incident"] = None
        registry.write(data)
        return
    if not terminal and state != "alert":
        return
    incident_key = "terminal_incident" if terminal else "incident"
    incident = entry.get(incident_key)
    if incident is None:
        incident = {"reason": reason, "state": "pending", "tries": 0, "at": now().isoformat()}
        entry[incident_key] = incident
        audit(entry, "detected", reason)
        registry.write(data)
    if result.get("agent_status") != "idle":
        return
    if incident["state"] == "retry" and now() - timestamp(incident["at"]) < RETRY_AFTER:
        result["delivery"] = "retry_deferred"
        return
    if incident["state"] not in ("pending", "retry"):
        result["delivery"] = "deduplicated"
        return

    incident.update(reason=reason, state="claimed", tries=incident["tries"] + 1, at=now().isoformat())
    audit(entry, "claimed", reason)
    registry.write(data)
    home = entry["home"]
    if (daemon_status(home) != "running" or agent_status(home, agent) != "idle"
            or native_goal_status(agent, entry) != result["native_goal"]
            or schedule_status(agent, entry) != (state, reason)):
        incident.update(state="pending", tries=incident["tries"] - 1)
        outcome = "changed_before_send"
    else:
        outcome = send_alert(home, agent, reason)
        if outcome == "retry" and incident["tries"] >= MAX_TRIES:
            outcome = "failed"
        incident.update(state=outcome, at=now().isoformat())
    audit(entry, outcome, reason)
    registry.write(data)
    result["delivery"] = outcome


def check_all(registry, data, should_deliver):
    results = []
    for agent, entry in data["agents"].items():
        result = observe(agent, entry)
        if should_deliver:
            deliver(registry, data, agent, entry, result)
        results.append(result)
    return {"checks": results}


def own_registration(data, agent, home):
    entry = data["agents"].get(agent)
    if entry is not None and entry["home"] != home:
        raise WatchError("registration_home_mismatch")
    return entry


def update(registry, data, args, agent, home):
    entry = own_registration(data, agent, home)
    if args.command == "enroll":
        if not matches(HEARTBEAT_ID, args.heartbeat):
            raise WatchError("invalid_heartbeat_id")
        if entry is not None and entry["heartbeat"] != args.heartbeat:
            raise WatchError("already_enrolled_with_another_heartbeat")
        clock = now()
        baseline = {"enrolled_at": clock.isoformat(), "progress_at": None}
        try:
            schedule = owned_schedule(home, args.heartbeat, agent)
            state, reason = heartbeat_condition(schedule, baseline, clock)
            if state == "ok":
                expires = optional_timestamp(schedule["expiresAt"])
                if expires is not None and timestamp(schedule["nextRunAt"]) >= expires:
                    raise WatchError("heartbeat_expires_before_next_run")
        except (OSError, ValueError, TypeError, KeyError):
            raise WatchError("heartbeat_unverified") from None
        if state != "ok":
            raise WatchError(reason)
        if entry is None:
            entry = data["agents"][agent] = dict(
                home=home, heartbeat=args.heartbeat, enrolled_at=clock.isoformat(),
                progress_at=None, wait_until=None, evidence=[], alerts=[], incident=None,
                native_goal=bind_native_goal(home, agent),
            )
            registry.write(data)
        elif entry.get("native_goal") is None:
            binding = bind_native_goal(home, agent)
            if binding is not None:
                entry["native_goal"] = binding
                registry.write(data)
        return {
            "enrolled": True, "heartbeat": args.heartbeat,
            "target": {"type": "agent", "agentId": agent}, "nextRunAt": schedule["nextRunAt"],
            "maxRuns": schedule["maxRuns"], "expiresAt": schedule["expiresAt"],
            "native_goal": "bound" if entry.get("native_goal") is not None else "unbound",
        }
    if args.command == "leave":
        if entry is not None:
            del data["agents"][agent]
            registry.write(data)
        return {"enrolled": False}
    if entry is None:
        raise WatchError("agent_not_enrolled")
    if args.command == "progress":
        reference = args.evidence.strip()
        if not reference:
            raise WatchError("empty_evidence")
        digest = hashlib.sha256(reference.encode("utf-8")).hexdigest()
        if digest in entry["evidence"]:
            return {"recorded": False, "reason": "duplicate_evidence"}
        entry["evidence"].append(digest)
        entry.update(progress_at=now().isoformat(), wait_until=None)
        registry.write(data)
        return {"recorded": True, "progress_at": entry["progress_at"]}

    try:
        deadline = timestamp(args.until)
    except ValueError:
        raise WatchError("invalid_wait_deadline") from None
    if deadline <= now():
        raise WatchError("wait_deadline_not_future")
    entry["wait_until"] = deadline.isoformat()
    registry.write(data)
    return {"wait_until": entry["wait_until"]}


def execute(args):
    if args.command == "check":
        registry = Registry()
        data = registry.read()
        if args.deliver and data["agents"]:
            with registry.locked() as data:
                return check_all(registry, data, True)
        return check_all(registry, data, False)

    agent = os.environ.get("PASEO_AGENT_ID")
    if not matches(AGENT_ID, agent):
        raise WatchError("full_paseo_agent_id_required")
    home = current_home()
    if args.command == "heartbeats":
        return list_heartbeats(home, agent)
    registry = Registry()
    if args.command in ("status", "leave"):
        entry = own_registration(registry.read(), agent, home)
        if entry is None:
            return {"enrolled": False}
        if args.command == "status":
            return dict(observe(agent, entry), enrolled=True, progress_at=entry["progress_at"],
                        wait_until=entry["wait_until"], alerts=entry["alerts"])

    with registry.locked(create=args.command == "enroll") as data:
        return update(registry, data, args, agent, home)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("enroll").add_argument("--heartbeat", required=True)
    commands.add_parser("progress").add_argument("--evidence", required=True)
    commands.add_parser("wait").add_argument("--until", required=True, help="future RFC3339 deadline")
    commands.add_parser("check").add_argument("--deliver", action="store_true")
    commands.add_parser("status")
    commands.add_parser("heartbeats", help="list verified local heartbeats owned by this agent")
    commands.add_parser("leave")
    try:
        output = execute(parser.parse_args())
    except WatchError as error:
        print(json.dumps({"status": "unknown", "reason": str(error)}))
        return 2
    except (OSError, ValueError, TypeError, KeyError):
        print(json.dumps({"status": "unknown", "reason": "registry_unavailable"}))
        return 2
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
