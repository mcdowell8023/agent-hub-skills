"""Isolated, zero-cost OpenCode admission probes.

The caller must first match the requested model against the live provider
catalog. This module only probes the free models admitted by model-catalog.json;
it never falls back to another model or provider.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager

from billing import is_zero
from dispatch_catalog import CATALOG


PROBE_TIMEOUT = 45
ROUND_BUDGET_SECONDS = 45
BUILTIN_BUDGET_SECONDS = 30
CURATED_BUDGET_SECONDS = 15
CUSTOM_BUDGET_SECONDS = 45
SUCCESS_TTL = 300
FAILURE_TTL = 60
SHARED_TTL = 300
LOCK_TIMEOUT = 10
MAX_OUTPUT = 4 * 1024 * 1024
MAX_DURATIONS = 20
REASONS = frozenset({
    "verified-zero",
    "opencode-model-not-admitted",
    "opencode-auth-missing",
    "opencode-auth-failed",
    "opencode-binary-unavailable",
    "opencode-probe-failed",
    "opencode-probe-timeout",
    "opencode-probe-busy",
    "opencode-probe-budget-exhausted",
    "opencode-output-invalid",
    "opencode-provider-error",
    "opencode-model-unavailable",
    "opencode-shared-limit",
    "opencode-read-unverified",
    "opencode-answer-unverified",
    "opencode-billing-unverified",
    "opencode-state-unavailable",
})


def _result(model, eligible, reason, cooldown=0):
    if reason not in REASONS:
        raise AssertionError("unlisted OpenCode probe reason: " + reason)
    return {"eligible": eligible, "model": model, "reason": reason,
            "cached": False, "cacheRemaining": 0, "cooldownSeconds": cooldown}


def _admitted(model):
    return CATALOG.opencode(model)


def _binary():
    found = shutil.which("opencode")
    if found:
        return found
    home = Path(os.environ.get("HOME") or Path.home())
    fixed = home / ".opencode" / "bin" / "opencode"
    if fixed.is_file() and os.access(str(fixed), os.X_OK):
        return str(fixed)
    raise FileNotFoundError("opencode")


def _config(model, source):
    row = _admitted(model)
    if row is None:
        raise ValueError("model is not admitted by the catalog")
    prefix, _, relative = model.partition("/")
    builtin = prefix == "opencode"
    read_rules = {"*": "deny", "check.txt": "allow", "./check.txt": "allow",
                  str(source): "allow"}
    config = {
        "permission": {"*": "deny", "read": read_rules},
        "enabled_providers": [prefix],
        "share": "disabled",
        "mcp": {},
        "plugin": [],
        "instructions": [],
        "agent": {"opencode": {"mode": "primary", "tools": {"*": False, "read": True}}},
    }
    if not builtin:
        entry = {"name": row.get("name", relative)}
        if "limit" in row:
            entry["limit"] = dict(row["limit"])
        if prefix == "openrouter-verified":
            config["providers"] = {
                "openrouter-verified": {
                    "package": "@opencode/ai/providers/openai/chat",
                    "name": "OpenRouter Verified",
                    "env": ["OPENROUTER_API_KEY"],
                    "settings": {"baseURL": "https://openrouter.ai/api/v1"},
                    "body": {"provider": {"max_price": {"prompt": 0, "completion": 0, "request": 0}}},
                    "models": {relative: entry},
                }
            }
        else:
            template = CATALOG.opencode_providers.get(prefix)
            if template is None:
                raise ValueError("model is not admitted by the catalog")
            provider = {
                "name": template.get("name", prefix),
                "package": template["package"],
                "settings": dict(template["settings"]),
                "models": {relative: entry},
            }
            config["providers"] = {prefix: provider}
    return config


def _environment(model, home, work, config):
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true",
        "OPENCODE_CONFIG_CONTENT": json.dumps(config, separators=(",", ":")),
    }
    if model.startswith("openrouter-verified/"):
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            return None
        env["OPENROUTER_API_KEY"] = key
    return env


def _part(event):
    part = event.get("part")
    if isinstance(part, dict):
        return part
    properties = event.get("properties")
    if isinstance(properties, dict) and isinstance(properties.get("part"), dict):
        return properties["part"]
    return {}


def _same_source(value, source, cwd):
    if not isinstance(value, str) or not value:
        return False
    path = Path(value)
    if not path.is_absolute():
        path = cwd / path
    try:
        return path.resolve() == source.resolve()
    except OSError:
        return False


def _read_source(state):
    if not isinstance(state, dict) or not isinstance(state.get("input"), dict):
        return None
    values = state["input"]
    return values.get("path") or values.get("filePath")


def _contains_nonce(value, nonce):
    return isinstance(value, str) and re.search(
        r"(?<![A-Za-z0-9_])" + re.escape(nonce) + r"(?![A-Za-z0-9_])", value) is not None


def _diagnostic(events, stderr):
    chunks = [stderr or ""]
    for event in events:
        if event.get("type") == "error" or _part(event).get("type") == "error":
            chunks.append(json.dumps(event, ensure_ascii=False))
    return "\n".join(chunks)


def _error_reason(model, diagnostic):
    text = diagnostic.lower()
    if re.search(r"\b401\b|\b403\b|unauthori[sz]ed|forbidden|invalid.{0,20}(?:key|token)|authentication", text):
        return "opencode-auth-failed"
    if re.search(r"model.{0,30}(?:not found|unavailable|does not exist|unsupported)|no such model", text):
        return "opencode-model-unavailable"
    if model.startswith("opencode/") and re.search(r"free\s+usage\s+limit\s+reached", text):
        return "opencode-shared-limit"
    return "opencode-provider-error" if events_have_error(diagnostic) else "opencode-probe-failed"


def events_have_error(diagnostic):
    # Kept separate so raw provider text is never copied into a public result.
    return bool(re.search(r"apierror|provider.{0,20}error|model.{0,20}error", diagnostic, re.I))


def _verify(model, stdout, stderr, source, cwd, nonce):
    if len(stdout) > MAX_OUTPUT:
        return _result(model, False, "opencode-output-invalid", FAILURE_TTL)
    events = []
    try:
        for line in stdout.splitlines():
            if line.strip():
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError("event is not an object")
                events.append(event)
                if len(events) > 10000:
                    raise ValueError("too many events")
    except (ValueError, TypeError):
        return _result(model, False, "opencode-output-invalid", FAILURE_TTL)
    if not events:
        return _result(model, False, "opencode-output-invalid", FAILURE_TTL)
    if any(event.get("type") == "error" or _part(event).get("type") == "error" for event in events):
        reason = _error_reason(model, _diagnostic(events, stderr))
        return _result(model, False, reason, SHARED_TTL if reason == "opencode-shared-limit" else FAILURE_TTL)

    read_ok = False
    final_text = None
    costs = []
    for event in events:
        part = _part(event)
        kind = part.get("type")
        if event.get("type") == "tool_use" or kind == "tool":
            state = part.get("state")
            if (part.get("tool") == "read" and isinstance(state, dict)
                    and state.get("status") == "completed"
                    and _same_source(_read_source(state), source, cwd)
                    and _contains_nonce(state.get("output"), nonce)):
                read_ok = True
        if event.get("type") == "text" or kind == "text":
            text = part.get("text")
            if isinstance(text, str):
                final_text = text.strip()
        if event.get("type") in {"step_finish", "step-finish"} or kind == "step-finish":
            costs.append(part.get("cost") if "cost" in part else None)
    if not read_ok:
        return _result(model, False, "opencode-read-unverified", FAILURE_TTL)
    if final_text != nonce:
        return _result(model, False, "opencode-answer-unverified", FAILURE_TTL)
    if not costs or not all(is_zero(cost) for cost in costs):
        return _result(model, False, "opencode-billing-unverified", FAILURE_TTL)
    return _result(model, True, "verified-zero")


def _attempt(model, binary, timeout=PROBE_TIMEOUT):
    timeout = max(0.1, min(PROBE_TIMEOUT, float(timeout)))
    nonce = "RIFT_" + secrets.token_hex(5)
    with tempfile.TemporaryDirectory(prefix="rift-opencode-") as tmp:
        home = Path(tmp) / "home"
        work = home / "work"
        home.mkdir(mode=0o700)
        work.mkdir(mode=0o700)
        source = work / "check.txt"
        source.write_text(nonce + "\n", encoding="utf-8")
        source.chmod(0o400)
        config = _config(model, source)
        env = _environment(model, home, work, config)
        if env is None:
            return _result(model, False, "opencode-auth-missing", FAILURE_TTL), 0
        prompt = "Read check.txt with the read tool, then reply with the exact contents of that file."
        # Mac OpenCode v2.2.5 does not accept --archived. The temporary HOME is
        # discarded with the process, so no session data survives this probe.
        argv = [binary, "run", "--standalone", "--format", "json",
                "--model", model, "--agent", "opencode", "--", prompt]
        started = time.monotonic()
        try:
            proc = subprocess.run(argv, cwd=str(work), env=env, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return _result(model, False, "opencode-probe-timeout", SHARED_TTL), time.monotonic() - started
        except OSError:
            return _result(model, False, "opencode-probe-failed", FAILURE_TTL), time.monotonic() - started
        elapsed = time.monotonic() - started
        if proc.returncode:
            reason = _error_reason(model, (proc.stderr or "") + "\n" + (proc.stdout or ""))
            return _result(model, False, reason, SHARED_TTL if reason == "opencode-shared-limit" else FAILURE_TTL), elapsed
        return _verify(model, proc.stdout or "", proc.stderr or "", source, work, nonce), elapsed


def _state_root():
    base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    return base / "rift-dispatch" / "opencode-probes"


@contextmanager
def _lock(path, timeout=LOCK_TIMEOUT):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("a") as stream:
        deadline = time.monotonic() + max(0, timeout)
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("probe lock busy")
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def _read_json(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=str(path.parent), delete=False) as out:
            temporary = out.name
            json.dump(value, out, separators=(",", ":"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def _cache_path(root, model):
    digest = hashlib.sha256(json.dumps([CATALOG.fingerprint, model]).encode()).hexdigest()
    return root / (digest + ".json")


def _cached(path, model, now):
    entry = _read_json(path)
    if not entry or not isinstance(entry.get("result"), dict):
        return None
    result = entry["result"]
    if (result.get("eligible") is not True and result.get("eligible") is not False
            or result.get("model") != model or result.get("reason") not in REASONS):
        return None
    try:
        if entry["created"] <= now < entry["until"]:
            return dict(result, cached=True, cacheRemaining=max(0, int(entry["until"] - now)))
    except (KeyError, TypeError):
        pass
    return None


def _record_duration(root, model, elapsed):
    path = root / "durations.json"
    with _lock(root / "durations.lock", timeout=2):
        rows = _read_json(path)
        values = rows.get("recent", []) if rows else []
        values = [row for row in values if isinstance(row, dict) and set(row) == {"model", "seconds", "completed"}]
        values.append({"model": model, "seconds": round(max(0, elapsed), 3), "completed": int(time.time())})
        _write_json(path, {"recent": values[-MAX_DURATIONS:]})


def _shared_remaining(root, now):
    entry = _read_json(root / "shared-limit.json")
    try:
        until = float(entry["until"])
        return max(0, int(until - now)) if until > now else 0
    except (KeyError, TypeError, ValueError, OverflowError):
        return 0


def _group(model):
    prefix = model.split("/", 1)[0] if isinstance(model, str) and "/" in model else ""
    if prefix == "opencode":
        return "builtin"
    if prefix == "openrouter-verified":
        return "curated"
    return "custom"


def _new_budget(now):
    return {"windowStarted": now, "spent": {"builtin": 0.0, "curated": 0.0, "custom": 0.0},
            "reservations": {}}


def _budget_state(root, now):
    state = _read_json(root / "budget.json")
    try:
        started = float(state["windowStarted"])
        spent = state["spent"]
        reservations = state["reservations"]
        if (not isinstance(spent, dict) or not isinstance(reservations, dict)
                or any(not isinstance(spent.get(group), (int, float)) or isinstance(spent.get(group), bool)
                       or spent[group] < 0 for group in ("builtin", "curated", "custom"))
                or now < started or now - started >= ROUND_BUDGET_SECONDS):
            return _new_budget(now)
        return {"windowStarted": started,
                "spent": {group: float(spent[group]) for group in ("builtin", "curated", "custom")},
                "reservations": reservations}
    except (KeyError, TypeError, ValueError, OverflowError):
        return _new_budget(now)


def _reserve_budget(root, model):
    """Reserve the remaining shared round budget before any lock wait or I/O."""
    group = _group(model)
    cap = {"builtin": BUILTIN_BUDGET_SECONDS, "curated": CURATED_BUDGET_SECONDS,
           "custom": CUSTOM_BUDGET_SECONDS}[group]
    token = secrets.token_hex(8)
    with _lock(root / "budget.lock", timeout=2):
        now = time.time()
        state = _budget_state(root, now)
        total_remaining = max(0.0, ROUND_BUDGET_SECONDS - (now - state["windowStarted"]))
        reserved = sum(float(item.get("seconds", 0)) for item in state["reservations"].values()
                       if isinstance(item, dict) and item.get("group") == group)
        group_remaining = max(0.0, cap - state["spent"][group] - reserved)
        available = min(total_remaining, group_remaining)
        if available < 0.5:
            _write_json(root / "budget.json", state)
            return None, max(1, int(total_remaining))
        state["reservations"][token] = {"group": group, "seconds": available}
        _write_json(root / "budget.json", state)
        return {"token": token, "seconds": available, "started": time.monotonic()}, 0


def _settle_budget(root, reservation, elapsed):
    if not reservation:
        return
    with _lock(root / "budget.lock", timeout=2):
        state = _budget_state(root, time.time())
        item = state["reservations"].pop(reservation["token"], None)
        if isinstance(item, dict):
            group = item.get("group")
            if group in state["spent"]:
                state["spent"][group] += min(max(0.0, float(elapsed)), float(item.get("seconds", 0)))
        _write_json(root / "budget.json", state)


def _probe(model, binary, root, timeout):
    path = _cache_path(root, model)
    now = time.time()
    cached = _cached(path, model, now)
    if cached:
        return cached
    result, elapsed = _attempt(model, binary, timeout=timeout)
    done = time.time()
    if result["eligible"]:
        until = done + SUCCESS_TTL
        _record_duration(root, model, elapsed)
    else:
        until = done + result["cooldownSeconds"]
        if model.startswith("opencode/") and result["reason"] == "opencode-shared-limit":
            _write_json(root / "shared-limit.json", {"until": until})
    _write_json(path, {"created": now, "until": until, "result": result})
    return result


def _remaining(reservation):
    return max(0.0, reservation["seconds"] - (time.monotonic() - reservation["started"]))


def probe(model: str) -> dict:
    """Probe one admitted full model ID and return a safe dispatch receipt."""
    row = _admitted(model)
    if row is None:
        return _result(model if isinstance(model, str) else "", False,
                       "opencode-model-not-admitted", FAILURE_TTL)
    if model.startswith("openrouter-verified/") and not os.environ.get("OPENROUTER_API_KEY"):
        return _result(model, False, "opencode-auth-missing", FAILURE_TTL)
    try:
        binary = _binary()
    except OSError:
        return _result(model, False, "opencode-binary-unavailable", FAILURE_TTL)
    root = _state_root()
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        cached = _cached(_cache_path(root, model), model, time.time())
        if cached:
            return cached
        if model.startswith("opencode/"):
            remaining = _shared_remaining(root, time.time())
            if remaining:
                return dict(_result(model, False, "opencode-shared-limit", remaining),
                            cacheRemaining=remaining)
        reservation, wait = _reserve_budget(root, model)
        if reservation is None:
            return _result(model, False, "opencode-probe-budget-exhausted", wait)
        try:
            if model.startswith("opencode/"):
                with _lock(root / "builtin.lock", timeout=_remaining(reservation)):
                    remaining = _shared_remaining(root, time.time())
                    if remaining:
                        return dict(_result(model, False, "opencode-shared-limit", remaining),
                                    cacheRemaining=remaining)
                    cached = _cached(_cache_path(root, model), model, time.time())
                    if cached:
                        return cached
                    timeout = _remaining(reservation)
                    if timeout < 0.5:
                        return _result(model, False, "opencode-probe-budget-exhausted", 1)
                    return _probe(model, binary, root, timeout)
            lock = root / (hashlib.sha256(model.encode()).hexdigest() + ".lock")
            with _lock(lock, timeout=_remaining(reservation)):
                cached = _cached(_cache_path(root, model), model, time.time())
                if cached:
                    return cached
                timeout = _remaining(reservation)
                if timeout < 0.5:
                    return _result(model, False, "opencode-probe-budget-exhausted", 1)
                return _probe(model, binary, root, timeout)
        finally:
            _settle_budget(root, reservation, time.monotonic() - reservation["started"])
    except TimeoutError:
        return _result(model, False, "opencode-probe-busy", 30)
    except OSError:
        return _result(model, False, "opencode-state-unavailable", FAILURE_TTL)
