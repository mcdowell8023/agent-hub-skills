"""Read the bound local Codex account's included quota through its app server."""

from datetime import datetime, timezone
import grp
import json
import os
from pathlib import Path
import pwd
import selectors
import signal
import subprocess
import sys
import tempfile
import time


RPC_TIMEOUT = 8
MAX_REPLY_BYTES = 512 * 1024
HOME_KEYS = ("HOME", "CODEX_HOME", "CODEX_SQLITE_HOME")
RUNTIME_KEYS = ("PATH", "VOLTA_HOME", "LANG", "LC_ALL", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
OFFICIAL_BACKEND = "https://chatgpt.com/backend-api"
HARD_LIMIT_TYPES = (
    "workspace_owner_credits_depleted",
    "workspace_member_credits_depleted",
    "workspace_owner_usage_limit_reached",
    "workspace_member_usage_limit_reached",
)
BILLING_ERROR_CODES = ("billing_hard_limit_reached", "payment_required", "subscription_past_due")


def owned_directory(value):
    if not isinstance(value, str) or not value:
        raise ValueError("missing Codex home")
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("relative Codex home")
    canonical = path.resolve(strict=True)
    if sys.platform == "darwin":
        # These system-owned aliases are also recognized by the goal binding.
        for alias in (Path("/var"), Path("/tmp")):
            if alias in path.parents and alias.is_symlink() and alias.lstat().st_uid == 0:
                path = Path("/private" + str(alias)) / path.relative_to(alias)
                break
    if path != canonical or not path.is_dir():
        raise ValueError("unverified Codex home")
    metadata = path.stat()
    uid = os.getuid()
    if metadata.st_uid != uid or metadata.st_mode & 0o002:
        raise ValueError("untrusted Codex home")
    if metadata.st_mode & 0o020:
        owner = pwd.getpwuid(uid)
        group = grp.getgrgid(metadata.st_gid)
        if (owner.pw_gid != metadata.st_gid or group.gr_name != owner.pw_name
                or set(group.gr_mem) - {owner.pw_name}
                or any(member.pw_gid == metadata.st_gid and member.pw_uid != uid for member in pwd.getpwall())):
            raise ValueError("untrusted Codex home group")
    return path


def launch_environment(binding):
    overrides = binding["launch_env"]
    if not isinstance(overrides, dict) or any(
        key not in HOME_KEYS or not isinstance(value, str) for key, value in overrides.items()
    ):
        raise ValueError("unverified launch environment")

    homes = {key: overrides.get(key, os.environ.get(key)) for key in HOME_KEYS}
    home = owned_directory(homes["HOME"] or str(Path.home()))
    auth_home = owned_directory(homes["CODEX_HOME"] or str(home / ".codex"))
    database_home = owned_directory(homes["CODEX_SQLITE_HOME"] or str(auth_home))
    if database_home != owned_directory(binding["sqlite_home"]):
        raise ValueError("Codex database differs from the binding")

    # Keep the timer's executable and local keyring context. In particular, do
    # not carry API keys, proxy URLs or alternate auth overrides into the probe.
    env = {key: os.environ[key] for key in RUNTIME_KEYS if key in os.environ}
    env.update(HOME=str(home), CODEX_HOME=str(auth_home))
    return env


def read_rate_limits(env):
    deadline = time.monotonic() + RPC_TIMEOUT
    sqlite_config = json.dumps(env["CODEX_SQLITE_HOME"], ensure_ascii=False)
    process = subprocess.Popen(
        ["codex", "app-server", "-c", f'chatgpt_base_url="{OFFICIAL_BACKEND}/"',
         "-c", f"sqlite_home={sqlite_config}"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        cwd=env["HOME"], env=env, bufsize=0, start_new_session=True,
    )
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            pending = bytearray()
            bytes_read = 0

            def send(method, request_id=None, params=None):
                request = {"method": method}
                if request_id is not None:
                    request["id"] = request_id
                if params is not None:
                    request["params"] = params
                process.stdin.write(json.dumps(request).encode("utf-8") + b"\n")

            def receive(request_id):
                nonlocal bytes_read
                while (remaining := deadline - time.monotonic()) > 0:
                    newline = pending.find(b"\n")
                    if newline >= 0:
                        message = json.loads(pending[:newline])
                        del pending[:newline + 1]
                        if isinstance(message, dict) and type(message.get("id")) is int:
                            if message["id"] == request_id:
                                return message
                        continue

                    if not selector.select(remaining):
                        break
                    chunk = os.read(process.stdout.fileno(), 8192)
                    bytes_read += len(chunk)
                    if not chunk or bytes_read > MAX_REPLY_BYTES:
                        raise ValueError("invalid app-server response stream")
                    pending.extend(chunk)
                raise TimeoutError("app-server reply timed out")

            send("initialize", 1, {"clientInfo": {"name": "rift-unattended", "version": "1"}})
            if "result" not in receive(1):
                return {}, {}
            send("initialized")
            send("account/read", 2, {"refreshToken": False})
            identity = receive(2).get("result")
            account = identity.get("account") if isinstance(identity, dict) else None
            if not isinstance(account, dict) or account.get("type") != "chatgpt":
                return {}, {}
            send("account/rateLimits/read", 3)
            return identity, receive(3)
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        finally:
            process.stdin.close()
            process.stdout.close()
            process.wait(timeout=1)


def codex_snapshot(result):
    buckets = result.get("rateLimitsByLimitId")
    if buckets is not None and not isinstance(buckets, dict):
        return None
    if buckets and "codex" in buckets:
        snapshot = buckets["codex"]
        if isinstance(snapshot, dict) and snapshot.get("limitId") in (None, "codex"):
            return snapshot
        return None

    legacy = result.get("rateLimits")
    if isinstance(legacy, dict) and (legacy.get("limitId") == "codex" or
                                     (not buckets and legacy.get("limitId") is None)):
        return legacy
    return None


def future_reset(seconds, now):
    if type(seconds) is int and seconds > now:
        try:
            return datetime.fromtimestamp(seconds, timezone.utc)
        except (OverflowError, OSError, ValueError):
            pass
    return None


def hard_billing_error(error):
    detail = error.get("data")
    if isinstance(detail, dict) and (
        detail.get("status") == 402 or detail.get("code") in BILLING_ERROR_CODES
    ):
        return True
    # Legacy app servers rendered the HTTP status in the internal error. Check
    # the official endpoint and status prefix without interpreting its body.
    message = error.get("message")
    return isinstance(message, str) and message.startswith(
        f"failed to fetch codex rate limits: GET {OFFICIAL_BACKEND}/wham/usage failed: 402 Payment Required;"
    )


def classify(identity, reply):
    error = reply.get("error")
    if isinstance(error, dict):
        return ("hard_limit" if hard_billing_error(error) else "unknown"), None

    result = reply.get("result")
    if not isinstance(result, dict):
        return "unknown", None
    routing = identity.get("workspaceRouting")
    bound_account = routing.get("chatgptAccountId") if isinstance(routing, dict) else None
    reported_account = result.get("accountId")
    if bound_account and reported_account and bound_account != reported_account:
        return "unknown", None
    snapshot = codex_snapshot(result)
    if snapshot is None:
        return "unknown", None

    reached = snapshot.get("rateLimitReachedType")
    if snapshot.get("spendControlReached") is True or reached in HARD_LIMIT_TYPES:
        return "hard_limit", None

    windows = [snapshot[key] for key in ("primary", "secondary") if snapshot.get(key) is not None]
    valid = [window for window in windows if isinstance(window, dict)
             and type(window.get("usedPercent")) is int and window["usedPercent"] >= 0]
    exhausted = [window for window in valid if window["usedPercent"] >= 100]
    if exhausted or reached == "rate_limit_reached":
        now = time.time()
        resets = [future_reset(window.get("resetsAt"), now) for window in exhausted]
        latest = max((reset for reset in resets if reset is not None), default=None)
        return "limited", latest

    if (reached is None and valid and len(valid) == len(windows)
            and result.get("ordinaryUsageAllowed") is True):
        return "available", None
    return "unknown", None


def lookup_plan_window(binding):
    """Return only the state and an RFC3339 UTC reset time for the bound account."""
    try:
        env = launch_environment(binding)
        # The app server opens its SQLite stores at startup, even for account RPCs.
        with tempfile.TemporaryDirectory(prefix="rift-plan-window-") as scratch:
            env["CODEX_SQLITE_HOME"] = scratch
            identity, reply = read_rate_limits(env)
        state, reset = classify(identity, reply)
    except (KeyError, OSError, RecursionError, subprocess.SubprocessError, TypeError, ValueError):
        state, reset = "unknown", None
    return {"state": state, "reset_at": reset.isoformat().replace("+00:00", "Z") if reset else None}
