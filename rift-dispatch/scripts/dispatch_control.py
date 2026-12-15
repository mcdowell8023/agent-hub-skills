"""Shared dispatch decisions for visible Paseo agents and free-pool admission."""
import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import subprocess
import sys
from uuid import UUID, uuid4
import time
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from billing import is_zero as zero
from dispatch_catalog import catalog_check
import gift_credits
import quota_recovery

try:
    import opencode_probe
except ImportError:
    opencode_probe = None

if __name__ == "__main__" and sys.argv[1:2] == ["catalog-check"]:
    sys.exit(catalog_check(sys.argv[2:]))

from dispatch_catalog import CATALOG
from dispatch_probes import answer, qoder_models, paseo_models, ProbeFailure

RATE = re.compile(
    r"(?<![\w.+-])(?:(\d+(?:\.\d+)?)\s*[x×]|[x×]\s*(\d+(?:\.\d+)?))\s*credits?\b", re.I
)


def options(relation, task, thinking):
    settings = {"thinkingOptionId": thinking or CATALOG.tasks[task]["thinking"]}
    return {"notifyOnFinish": relation == "child", "settings": settings, "previewOnly": True}


def follow_existing(root, caller, target, remote, delegate=False):
    if not delegate or remote or not caller or caller == target:
        return False
    try:
        if str(UUID(target)) != target or str(UUID(caller)) != caller:
            return False
        files = list((root/"agents").glob("*/" + target + ".json"))
        if len(files) != 1:
            return False
        obj = json.loads(files[0].read_bytes())
        if obj.get("id") != target or obj.get("labels", {}).get("paseo.parent-agent-id") != caller:
            return False
        active = root/"finish-subscriptions.json"
        watches = json.loads(active.read_bytes()) if active.exists() else []
        return not any({row.get("callerAgentId"),row.get("childAgentId")} == {caller,target} for row in watches)
    except (ValueError, OSError, TypeError, AttributeError):
        return False


def free_models(rows):
    result = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("modelId") or not row.get("name"):
            continue
        rates = [suffix or prefix for suffix, prefix in RATE.findall(row.get("description") or "")]
        if len(rates) == 1 and zero(rates[0]):
            result.append(row)
    return result


def receipt_identity(events, adapter, names):
    models = []
    for event in events:
        if not isinstance(event, dict):
            continue
        if isinstance(event.get("modelUsage"), dict):
            models.extend(event["modelUsage"])
        if adapter == "codebuddy":
            # providerData.model and requestModelId can echo an obsolete requested alias.
            message = event.get("message")
            if event.get("type") == "assistant" and isinstance(message, dict) and "model" in message:
                models.append(message["model"])
            for obj in (event, message, event.get("providerData")):
                if not isinstance(obj, dict):
                    continue
                if "responseModel" in obj:
                    models.append(obj["responseModel"])
                usage = obj.get("rawUsage")
                quota = usage.get("quota") if isinstance(usage, dict) else None
                if isinstance(quota, dict) and "model" in quota:
                    models.append(quota["model"])
    if not models:
        return "not-disclosed"
    return "match" if all(isinstance(mid, str) and mid in names for mid in models) else "mismatch"


def gift_keys(provider=None, requested=None):
    family = CATALOG.family(provider)
    if provider and not family:
        return []
    keys = []
    for key in CATALOG.gift:
        row = CATALOG.models[key]
        if family and row["provider"] != family:
            continue
        if requested and key not in (CATALOG.find(requested), CATALOG.find(requested, row["provider"])):
            continue
        keys.append(key)
    return keys


def gift_receipt(data, adapter, nonce, names):
    """Verify a non-cash gift turn. Positive credits are allowed; cash is not.

    The credit total has to be disclosed, finite and not negative: an undisclosed
    total proves nothing about a non-cash balance, and a negative or infinite
    total is not a balance at all. A positive total is the normal case for a
    gift allowance. Cash spending above zero is never a gift.
    """
    events = data if isinstance(data, list) else [data]
    identity = receipt_identity(events, adapter, names)
    if isinstance(data, list):
        data = next((e for e in reversed(events) if isinstance(e, dict) and e.get("type") == "result"), {})
    if (not isinstance(data, dict) or data.get("is_error") or data.get("subtype") not in (None, "success")
            or str(data.get("result") or "").strip() != nonce or identity != "match"):
        return False, identity
    if adapter != "qoder-acp":
        return False, identity
    if "total_cost_usd" in data and not zero(data["total_cost_usd"]):
        return False, identity
    credits = data.get("total_credits")
    value = None
    if isinstance(credits, bool):
        value = None
    elif isinstance(credits, (int, float)):
        value = float(credits)
    elif isinstance(credits, str):
        try:
            value = float(credits.strip())
        except ValueError:
            value = None
    if value is None or not math.isfinite(value) or value < 0:
        return False, identity
    return True, identity


def gift_probe_result(data, adapter, nonce, names):
    return gift_receipt(data, adapter, nonce, names)[0]


def receipt(data, adapter, nonce, names):
    events = data if isinstance(data, list) else [data]
    identity = receipt_identity(events, adapter, names)
    if isinstance(data, list):
        data = next((e for e in reversed(events) if isinstance(e, dict) and e.get("type") == "result"), {})
    if (not isinstance(data, dict) or data.get("is_error") or data.get("subtype") not in (None, "success")
            or str(data.get("result") or "").strip() != nonce or identity == "mismatch"
            or ("total_cost_usd" in data and not zero(data["total_cost_usd"]))):
        return False, identity
    if adapter == "qoder-acp":
        return identity == "match" and zero(data.get("total_credits")), identity
    if adapter != "codebuddy":
        return False, identity
    credits = []
    for event in events:
        if not isinstance(event, dict):
            continue
        for obj in (event, event.get("message"), event.get("providerData")):
            usage = obj.get("rawUsage") if isinstance(obj, dict) else None
            if isinstance(usage, dict) and "credit" in usage:
                credits.append(usage["credit"])
    return bool(credits) and all(zero(v) for v in credits), identity


def probe_result(data, adapter, nonce, names):
    return receipt(data, adapter, nonce, names)[0]


QUEUE_OR_WAIT = re.compile(r"RESOURCE_LIMIT|isQueued[\"']?\s*[:=]\s*true|retryAfterSeconds", re.I)
SHARED_LIMIT = re.compile(
    r"retry[-_ ]after|organization|workspace|service[- ]wide|per[- ]ip|concurren|shared|rate[_ -]?limit|"
    r"并发|组织|全局|服务限流|公共|共享", re.I)
AUTH_FAILURE = re.compile(
    r"\b401\b|\b403\b|unauthori[sz]ed|invalid\s+token|authentication|forbidden|鉴权|未授权|登录失效", re.I)
NEGATED_QUOTA = re.compile(
    r"\bnot\b|未|没(?:有)?|never|no\s+longer|isn't|aren't|doesn't|didn't|without", re.I)
ACP_CODE_6004 = re.compile(r"[\"']code[\"']\s*:\s*[\"']?6004[\"']?(?!\d)", re.I)
ACP_QUOTA_CATEGORY = re.compile(r"category[\"']?\s*[:=]\s*[\"']?quota\b", re.I)
FAKE_429_FIELD = re.compile(r"[\"']requestId[\"']\s*[:=]\s*[\"']?\d+[\"']?", re.I)
USER_EXHAUSTION = re.compile(
    r"(?:您|你|your|account|user|个人|账号|账户)[^。;\n]{0,20}"
    r"(?:使用量|用量|quota|额度)[^。;\n]{0,20}"
    r"(?:超出|超过|耗尽|用尽|exceed|exhaust)", re.I)
CODEBUDDY_USER_LIMIT = USER_EXHAUSTION


def recovery(message):
    if QUEUE_OR_WAIT.search(message):
        return "backoff"
    if not re.search(r"\b429\b|rate[_ -]?limit|quota[_ -]?(?:exceeded|exhausted)|额度耗尽", message, re.I):
        return "diagnose"
    if SHARED_LIMIT.search(message):
        return "backoff"
    if re.search(r"(?:account|user|个人|账号).{0,24}(?:quota|额度).{0,16}(?:exceed|exhaust|limit|用尽|耗尽)", message, re.I):
        return "account-quota"
    return "backoff"


def codebuddy_recovery(message):
    """Classify a CodeBuddy diagnostic; only explicit user-quota evidence switches.

    A real 429 with the user's own usage exhausted, or a structured 429 with a
    code field of 6004 and a quota category, may switch. Authentication
    failures, negations, shared or rate-limited windows, queues, retry-after
    hints, plain 429s, a bare 6004 and an unattributed quota never switch.
    Other providers keep using recovery().
    """
    message = FAKE_429_FIELD.sub(" ", message)
    if (AUTH_FAILURE.search(message) or QUEUE_OR_WAIT.search(message)
            or SHARED_LIMIT.search(message) or NEGATED_QUOTA.search(message)):
        return "backoff"
    real_429 = bool(re.search(r"\b429\b", message))
    if real_429 and ACP_CODE_6004.search(message) and ACP_QUOTA_CATEGORY.search(message):
        return "account-quota"
    if real_429 and CODEBUDDY_USER_LIMIT.search(message):
        return "account-quota"
    # The generic classifier still accepts a bare "quota limit"; require real exhaustion.
    fallback = recovery(message)
    if fallback == "account-quota" and not USER_EXHAUSTION.search(message):
        return "backoff"
    return fallback


QUEUE_MARK = re.compile(r"isQueued[\"']?\s*[:=]\s*true|RESOURCE_LIMIT", re.I)
SHARED_WINDOW = re.compile(r"organization|workspace|service[- ]wide|per[- ]ip|concurren", re.I)
RETRY_AFTER = re.compile(r"retryAfterSeconds[\"']?\s*[:=]\s*(\d+)", re.I)


def retry_after_seconds(diagnostic):
    """Server-requested wait in seconds, when the diagnostic names one."""
    match = RETRY_AFTER.search(diagnostic)
    return int(match.group(1)) if match else None


def probe_reason(diagnostic):
    """Classify a probe failure into a safe reason code.

    An explicit queue on this model is not a plain rate limit and not an
    account exhaustion: it gets its own code so the cache can cool down longer.
    A false isQueued flag is not a queue.
    """
    if QUEUE_MARK.search(diagnostic) and not SHARED_WINDOW.search(diagnostic):
        return "model-queued"
    return recovery(diagnostic)


def probe_clock(now):
    """A scalar clock repeats for entry and completion; a callable advances."""
    if now is None:
        return time.time()
    return now() if callable(now) else now


def failure_cooldown(result, short):
    """Queued or timed-out probes cool down for at least 300s; others briefly.

    A server-requested wait (retryAfterSeconds) wins over the base spans.
    """
    if result.get("eligible"):
        return 0
    span = 300 if result.get("reason") in ("model-queued", "probe-timeout") else short
    retry = result.get("retry_after")
    if isinstance(retry, (int, float)) and not isinstance(retry, bool) and retry > 0:
        span = max(span, int(retry))
    return span


def server_reset(result, done):
    """When the provider names a later reset instant, honor it up to a week."""
    value = result.get("provider_reset")
    try:
        date, offset = value.split(" UTC")
        zone = ("+" if int(offset) >= 0 else "-") + f"{abs(int(offset)):02d}:00"
        return min(datetime.fromisoformat(date + zone).timestamp(), done + 7 * 86400)
    except (ValueError, TypeError, AttributeError):
        return None


def free_keys(provider=None, requested=None):
    family = CATALOG.family(provider)
    if provider and not family:
        return []
    keys = []
    for key in CATALOG.free:
        row = CATALOG.models[key]
        if family and row["provider"] != family:
            continue
        if requested and key not in (CATALOG.find(requested), CATALOG.find(requested, row["provider"])):
            continue
        keys.append(key)
    return keys


def current_candidate(key, listings):
    row = CATALOG.models[key]
    probe = CATALOG.providers[row["provider"]]["probe"]
    if probe["adapter"] == "opencode":
        if opencode_probe is None:
            raise ValueError("OpenCode probe module is unavailable")
        # The probe owns the live-directory lookup. An already fetched directory
        # can still reject an exact-ID mismatch before any request is sent.
        rows = listings.get(probe["cli"]) if listings is not None else None
        if rows is not None:
            exact = [m for m in rows if isinstance(m, dict) and m.get("id") == row["id"]]
            if len(exact) != 1:
                return None
        return CATALOG.hosts(row["provider"])[0]
    if probe["adapter"] == "codebuddy":
        # Some clients only expose the requested ID. Verify the exact ID and the advertised rate
        # before probing; if a receipt exposes a served model, it must also match.
        for host in CATALOG.hosts(row["provider"]):
            if host not in listings:
                try:
                    listings[host] = paseo_models(host)
                except (OSError, ValueError, subprocess.SubprocessError):
                    listings[host] = []
            rows = [m for m in listings[host] if isinstance(m, dict) and m.get("id") == row["id"]]
            if rows:
                rates = [{"modelId": row["id"], "name": row["id"], "description": m.get("description")} for m in rows]
                return host if len(rows) == 1 and free_models(rates) else None
        return False
    if probe["cli"] not in listings:
        listings[probe["cli"]] = qoder_models(probe["cli"])
    # Reject ambiguous CLI names as well as duplicate IDs with conflicting rates.
    rows = [m for m in listings[probe["cli"]] if isinstance(m, dict)
            and (m.get("modelId") == row["id"] or m.get("name") == row["cliName"])]
    if (len(rows) == 1 and rows[0].get("modelId") == row["id"]
            and rows[0].get("name") == row["cliName"] and free_models(rows)):
        return CATALOG.hosts(row["provider"])[0]
    return None


def run_probe(key):
    row = CATALOG.models[key]
    probe = CATALOG.providers[row["provider"]]["probe"]
    nonce = "RIFT_" + secrets.token_hex(5)
    cli_name = row.get("cliName", row["id"])
    data = answer(probe, cli_name, nonce)
    ok, identity = receipt(data, probe["adapter"], nonce, {row["id"], cli_name})
    return {"eligible": ok, "model": row["id"], "modelIdentity": identity, "reason": "verified-zero" if ok else "answer-model-or-billing-unverified"}


def pool(provider, requested=None):
    """Legacy single-pass entry point; CodeBuddy keeps its native run_probe path."""
    listings = {}
    for key in free_keys(provider, requested):
        row = CATALOG.models[key]
        probe = CATALOG.providers[row["provider"]]["probe"]
        if probe["adapter"] == "opencode":
            # The legacy entry point performs the Paseo directory check once;
            # the OpenCode probe itself only validates its isolated live config.
            host = CATALOG.hosts(row["provider"])[0]
            if host not in listings:
                listings[host] = paseo_models(host)
            if len([m for m in listings[host] if isinstance(m, dict) and m.get("id") == row["id"]]) != 1:
                continue
            attempt = verified_candidate(probe["agent"], row["id"], listings)
        else:
            if not current_candidate(key, listings):
                continue
            attempt = run_probe(key)
        return attempt
    return {"eligible": False, "reason": "no-zero-rate-model"}


def gift_rate_offered(row):
    """The live gift directory must advertise exactly the non-cash 0.10x rate."""
    rates = [suffix or prefix for suffix, prefix in RATE.findall(row.get("description") or "")]
    if len(rates) != 1:
        return False
    return rates[0] == "0.10"


def gift_listing(key, listings=None):
    """Confirm the live CLI really offers the catalogued gift model.

    The catalogued key names both the model id and the CLI name, for example
    gfmodel and GLM-5.3-Flash. A live catalog that offers another model, or the
    same model under another name, is not the gift candidate and is not probed.
    """
    row = CATALOG.models[key]
    probe = CATALOG.providers[row["provider"]]["probe"]
    cli = probe["cli"]
    if listings is None:
        listings = {}
    if cli not in listings:
        listings[cli] = qoder_models(cli)
    rows = [m for m in listings[cli] if isinstance(m, dict)
            and (m.get("modelId") == row["id"] or m.get("name") == row["cliName"])]
    return (len(rows) == 1 and rows[0].get("modelId") == row["id"]
            and rows[0].get("name") == row["cliName"]
            and gift_rate_offered(rows[0]))


def gift_run_probe(key, stamp=None, timeout=45):
    """Probe one gift model on the slot that is effective when the call starts."""
    row = CATALOG.models[key]
    probe = CATALOG.providers[row["provider"]]["probe"]
    nonce = "RIFT_" + secrets.token_hex(5)
    cli_name = row.get("cliName", row["id"])
    launch = stamp if isinstance(stamp, str) and gift_credits.FINGERPRINT.fullmatch(stamp) \
        else gift_credits.current_slot_fingerprint()
    # An unauthorized or already exhausted slot is never probed.
    if not gift_credits.may_probe(launch):
        return {"eligible": False, "reason": "gift-slot-not-authorized", "creditSource": "gift"}
    try:
        data = answer(probe, cli_name, nonce) if timeout == 45 else answer(probe, cli_name, nonce, timeout=timeout)
    except ProbeFailure as exc:
        gift_credits.observe(exc.diagnostic, "probe", launch)
        attempt = {"eligible": False, "reason": probe_reason(exc.diagnostic), "creditSource": "gift"}
        retry = retry_after_seconds(exc.diagnostic)
        if retry:
            attempt["retry_after"] = retry
        reset = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC[+-]\d{1,2})", exc.diagnostic)
        if reset:
            attempt["provider_reset"] = reset[1]
        return attempt
    except (TimeoutError, subprocess.TimeoutExpired):
        return {"eligible": False, "reason": "probe-timeout", "creditSource": "gift"}
    except (OSError, ValueError) as exc:
        return {"eligible": False, "reason": type(exc).__name__, "creditSource": "gift"}
    ok, identity = gift_receipt(data, probe["adapter"], nonce, {row["id"], cli_name})
    return {"eligible": ok, "model": row["id"], "modelIdentity": identity,
            "reason": "verified-non-cash-gift" if ok else "gift-receipt-unverified",
            "creditSource": "gift"}


def gift_cached(root, key, stamp, check, now=None):
    """Reuse a gift receipt for a short while, keyed by the launch slot and model.

    A new launch slot or a different model never reuses an older receipt. A
    retirement outranks the cache: once every authorized slot is spent the path
    stops even if a usable receipt is still on disk. The TTL counts from the
    moment the probe completed: a queued or timed-out probe keeps the slot out
    of rotation for at least 300 seconds, other failures only briefly, and a
    server-named reset instant wins over both.
    """
    if gift_credits.is_retired():
        return {"eligible": False, "reason": "qoder-gift-credits-exhausted", "creditSource": "gift"}
    if not stamp:
        return check()
    digest = hashlib.sha256(json.dumps([CATALOG.fingerprint, key, stamp]).encode()).hexdigest()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = root / (digest + ".json")
    with (root / (digest + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        clock = probe_clock(now)
        try:
            entry = json.loads(path.read_text())
            if entry["created"] <= clock < entry["until"] and not gift_credits.is_retired():
                return dict(entry["result"], cached=True,
                            cacheRemaining=max(0, int(entry["until"] - clock)))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        result = check()
        done = probe_clock(now)
        if result.get("eligible"):
            until = done + 120
        else:
            span = failure_cooldown(result, 30)
            until = done + span
            result = dict(result, cooldownSeconds=span)
        extension = server_reset(result, done)
        if extension:
            until = max(until, extension)
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as out:
            json.dump({"created": clock, "until": until, "result": result}, out)
        os.replace(out.name, path)
        return result


class GiftAdmissionContext:
    """One route's shared CLI directory and monotonic wait budget."""

    def __init__(self, deadline=None):
        self.deadline = time.monotonic() + 90 if deadline is None else deadline
        self.listings = {}


_DEFAULT_GIFT_CONTEXT = None


def gift_context(context=None):
    """Backward-compatible shared context for route loops using the old signature.

    A completed/expired window starts a fresh one. The route may pass an explicit
    context to isolate concurrent batches.
    """
    global _DEFAULT_GIFT_CONTEXT
    if context is not None:
        return context
    if _DEFAULT_GIFT_CONTEXT is None or time.monotonic() >= _DEFAULT_GIFT_CONTEXT.deadline:
        _DEFAULT_GIFT_CONTEXT = GiftAdmissionContext()
    return _DEFAULT_GIFT_CONTEXT


def gift_pool(provider, requested=None, deadline=None):
    """Compatibility loop over verified_gift, sharing one directory and budget."""
    context = GiftAdmissionContext(deadline=deadline)
    last = {"eligible": False, "reason": "no-gift-model", "creditSource": "gift"}
    for key in gift_keys(provider, requested):
        row = CATALOG.models[key]
        last = verified_gift(CATALOG.providers[row["provider"]]["probe"]["agent"], row["id"], context,
                             use_cache=False)
        if last.get("eligible") or last.get("reason") in {
                "qoder-gift-credits-exhausted", "gift-slot-not-authorized"}:
            return last
    return last


def account_action(agent, args, diagnostic=""):
    helper = Path(__file__).with_name("dispatch_accounts.py")
    try:
        proc = subprocess.run([sys.executable, str(helper), "--agent", agent, *args],
                              input=diagnostic, capture_output=True, text=True, timeout=25)
        return json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def cached_check(root, agent, model, stamp, check, now=None):
    """Reuse a free-pool probe receipt under an exclusive lock.

    Concurrent callers on the same account, model and stamp probe once: the
    lock serializes them and latecomers read the fresh entry. The TTL counts
    from the moment the probe completed; a queued or timed-out result cools
    down for at least 300 seconds, other failures briefly, and a server-named
    reset instant wins over both.
    """
    if not stamp:
        return check()
    key = hashlib.sha256(json.dumps([CATALOG.fingerprint, agent, model, stamp]).encode()).hexdigest()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = root / (key + ".json")
    with (root / (key + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        clock = probe_clock(now)
        try:
            entry = json.loads(path.read_text())
            if entry["created"] <= clock < entry["until"]:
                return dict(entry["result"], cached=True,
                            cacheRemaining=max(0, int(entry["until"] - clock)))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        result = check()
        done = probe_clock(now)
        if result.get("eligible"):
            until = done + 300
        else:
            span = failure_cooldown(result, 60)
            until = done + span
            result = dict(result, cooldownSeconds=span)
        extension = server_reset(result, done)
        if extension:
            until = max(until, extension)
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as out:
            json.dump({"created":clock,"until":until,"result":result},out)
        os.replace(out.name,path)
        return result


def check_candidate(key, agent, account, allow_switch=True):
    try:
        return run_probe(key)
    except ProbeFailure as exc:
        reason = probe_reason(exc.diagnostic)
        probe = CATALOG.providers[CATALOG.models[key]["provider"]]["probe"]
        if probe["adapter"] == "codebuddy" and reason != "model-queued":
            reason = codebuddy_recovery(exc.diagnostic)
        attempt = {"eligible": False, "reason": reason}
        retry = retry_after_seconds(exc.diagnostic)
        if retry:
            attempt["retry_after"] = retry
        if attempt["reason"] == "account-quota":
            if not allow_switch:
                # A second failure in one route cools the new account but never switches again.
                quota_recovery.observe_identity(agent, account.get("identity"), exc.diagnostic)
            elif account.get("effective"):
                effect = account_action(agent, ["--apply", "--stamp", account["stamp"]], exc.diagnostic)
                attempt["account_action"] = effect.get("action", "unavailable")
                if effect.get("verifiedIdentity"):
                    attempt["_verifiedIdentity"] = effect["verifiedIdentity"]
        reset = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC[+-]\d{1,2})", exc.diagnostic)
        if reset:
            attempt["provider_reset"] = reset[1]
        return attempt
    except (TimeoutError, subprocess.TimeoutExpired):
        return {"eligible": False, "reason": "probe-timeout"}
    except (OSError, ValueError) as exc:
        return {"eligible": False, "reason": type(exc).__name__}


SAFE_TRACE_FIELDS = frozenset({"status", "probes", "modelIdentity", "creditSource", "grantTrigger",
                                "priority", "tier", "provider", "elapsedMs"})
SAFE_CANDIDATE_FIELDS = frozenset({
    "stage", "model", "thinking", "thinkingSource", "eligible", "cached", "reason",
    "skipped", "account_action", "accountAction", "probeAttempts", "cooldownSeconds", "cacheRemaining",
    "elapsedMs", "recent", "recentProbe",
})
SAFE_RECENT_FIELDS = frozenset({
    "window", "count", "successes", "successRate", "avgDurationMs", "lastDurationMs",
})
SAFE_GRANT_TRIGGERS = frozenset({"post-free", "codex-exhausted"})


def safe_candidate(item):
    row = {key: item[key] for key in SAFE_CANDIDATE_FIELDS if key in item}
    for field in ("recent", "recentProbe"):
        recent = item.get(field)
        if isinstance(recent, dict):
            row[field] = {key: recent[key] for key in SAFE_RECENT_FIELDS if key in recent}
    return row


def safe_trace(trace):
    if not isinstance(trace, dict):
        return {}
    row = {key: trace[key] for key in SAFE_TRACE_FIELDS if key in trace}
    candidates = trace.get("candidates")
    if isinstance(candidates, list):
        row["candidates"] = [safe_candidate(item) for item in candidates[:32] if isinstance(item, dict)]
    return row


def record_decision(result, task, trace):
    now = datetime.now(timezone.utc)
    identifier = str(uuid4())
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    directory = state / "rift-dispatch" / "decisions" / now.strftime("%Y-%m")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    evidence = safe_trace(trace)
    row = {"decisionId": identifier, "at": now.isoformat(), "catalogVersion": CATALOG.data["version"],
           "catalogFingerprint": CATALOG.fingerprint, "task": task, "scope": result.get("scope", "no-wallet"),
           "action": result["action"], "channel": result["action"],
           "provider": result.get("provider"), "settings": result.get("settings") or {},
           "tier": result.get("tier"), "free": evidence,
           "selected": result["action"] in {"native-subagent", "create-child", "run-script"}}
    if result.get("priority") in {"step-plan", "personal-plan"}:
        row["priority"] = result["priority"]
    if result.get("grantTrigger") in SAFE_GRANT_TRIGGERS and evidence.get("candidates"):
        row["grantTrigger"] = result["grantTrigger"]
    if result.get("labels"):
        row["labels"] = result["labels"]
    if result.get("fallbackReason"):
        row["fallbackReason"] = result["fallbackReason"]
    if result.get("creditSource"):
        row["creditSource"] = result["creditSource"]
    if result.get("workItem"):
        row["workItem"] = result["workItem"]
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as out:
        json.dump(row, out)
    os.replace(out.name, directory / (identifier + ".json"))
    return identifier


def main():
    if sys.argv[1:2] == ["budget"]:
        from dispatch_grants import main as budget
        return budget(sys.argv[2:])
    if sys.argv[1:2] == ["qoder-gift"]:
        return gift_credits.main(sys.argv[2:])
    if sys.argv[1:2] == ["catalog-check"]:
        return catalog_check(sys.argv[2:])
    listings = {}
    def verify(agent, model):
        return verified_candidate(agent, model, listings)
    def gift_verify(agent, model):
        return verified_gift(agent, model)
    if sys.argv[1:2] in (["route"], ["check-child"]):
        from workflow_route import route, check_child
        try:
            result = route(sys.argv[2:], verify, record_decision, gift_verify) if sys.argv[1] == "route" else check_child(sys.argv[2:])
        except (subprocess.SubprocessError, OSError, KeyError, ValueError, TypeError) as exc:
            result = {"action":"unavailable","reason":type(exc).__name__}
        print(json.dumps(result))
        return 0 if result["action"] in ("create-child","native-subagent","run-script","idle","running","finished") else 2
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--relation", required=True, choices=("child", "peer", "report"))
    plan.add_argument("--task", required=True, choices=CATALOG.tasks)
    plan.add_argument("--thinking", choices=("low", "medium", "high", "xhigh", "max"))
    free = sub.add_parser("free-pool")
    free.add_argument("--provider")
    free.add_argument("--model")
    sub.add_parser("classify-error", help="Read a provider diagnostic from stdin")
    existing = sub.add_parser("existing", help="Prepare completion subscriptions for a follow-up")
    existing.add_argument("--target", required=True)
    existing.add_argument("--remote", action="store_true")
    existing.add_argument("--delegate", action="store_true",
                          help="Explicit parent-to-child delegation intent; without it no subject is subscribed")
    args = parser.parse_args()
    if args.action == "plan":
        result = options(args.relation, args.task, args.thinking)
    elif args.action == "classify-error":
        result = {"action": recovery(sys.stdin.read(65536))}
    elif args.action == "existing":
        root = Path(os.environ.get("PASEO_HOME", str(Path.home()/".paseo")))
        result = {"agentId":args.target,"notifyOnFinish":follow_existing(
            root, os.getenv("PASEO_AGENT_ID"), args.target, args.remote, args.delegate)}
    else:
        checks = {}
        result = {"eligible": False, "reason": "no-eligible-candidate"}
        held = set()
        for key in free_keys(args.provider, args.model):
            row = CATALOG.models[key]
            provider = row["provider"]
            if provider in held:
                continue
            agent = CATALOG.providers[provider]["probe"]["agent"]
            attempt = verify(agent, row["id"])
            checks[CATALOG.spec(key)] = attempt
            result = dict(attempt, provider=attempt.get("provider", CATALOG.hosts(provider)[0]))
            if attempt["eligible"]:
                break
            if attempt.get("reason") in {"backoff", "account-quota"}:
                held.add(provider)
        result["checks"] = checks
    print(json.dumps(result))
    return 2 if result.get("eligible") is False else 0


def verified_gift(agent, model, context=None, use_cache=True):
    """Admit the gift model only with a live receipt from an authorized slot.

    The live catalog decides whether the model is offered at all, so no other
    model is probed in its place, and exactly one request is sent to the CLI.
    """
    keys = gift_keys(agent, model)
    if len(keys) != 1:
        return {"eligible": False, "reason": "unknown-gift-model", "creditSource": "gift"}
    key = keys[0]
    if gift_credits.is_retired():
        return {"eligible": False, "reason": "qoder-gift-credits-exhausted", "creditSource": "gift"}
    stamp = gift_credits.current_slot_fingerprint()
    if not gift_credits.may_probe(stamp):
        return {"eligible": False, "reason": "gift-slot-not-authorized", "creditSource": "gift"}
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "rift-dispatch" / "gifts"
    context = gift_context(context)

    def check():
        left = context.deadline - time.monotonic()
        if left <= 0:
            return {"eligible": False, "reason": "gift-probe-budget-exhausted", "creditSource": "gift"}
        try:
            offered = gift_listing(key, context.listings)
        except (OSError, ValueError, TimeoutError, subprocess.SubprocessError):
            return {"eligible": False, "reason": "gift-catalog-unavailable", "creditSource": "gift"}
        if not offered:
            return {"eligible": False, "reason": "gift-model-not-offered", "creditSource": "gift"}
        result = gift_run_probe(key, stamp, timeout=min(45, left))
        result["provider"] = CATALOG.hosts(CATALOG.models[key]["provider"])[0]
        return result

    return gift_cached(root, key, stamp, check) if use_cache else check()


def verified_candidate(agent, model, listings=None):
    keys = free_keys(agent, model)
    if len(keys) != 1:
        return {"eligible": False, "reason": "unknown-free-model"}
    key = keys[0]
    row = CATALOG.models[key]
    probe = CATALOG.providers[row["provider"]]["probe"]
    if probe["adapter"] == "opencode":
        try:
            host = current_candidate(key, listings if listings is not None else {})
            if not host:
                return {"eligible": False, "reason": "no-zero-rate-model"}
            if opencode_probe is None:
                raise ValueError("OpenCode probe module is unavailable")
            result = opencode_probe.probe(row["id"])
            if not isinstance(result, dict):
                return {"eligible": False, "reason": "answer-model-or-billing-unverified", "provider": host}
            if result.get("eligible") is True and result.get("model") != row["id"]:
                return {"eligible": False, "reason": "answer-model-or-billing-unverified", "provider": host}
            return dict(result, provider=host, probeAttempts=0 if result.get("cached") else 1)
        except ProbeFailure as exc:
            return {"eligible": False, "reason": probe_reason(exc.diagnostic), "provider": host}
        except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired) as exc:
            return {"eligible": False, "reason": type(exc).__name__, "provider": host}
    try:
        host = current_candidate(key, listings if listings is not None else {})
        if not host:
            return {"eligible": False, "reason": "no-zero-rate-model"}
    except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired) as exc:
        return {"eligible": False, "reason": type(exc).__name__}
    account = account_action(agent, ["--status"])
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home()/".local/state"))/"rift-dispatch"/"probes"
    identity = account.get("identity") if agent == "codebuddy" and account.get("effective") else None
    if identity and quota_recovery.identity_cooling(agent, identity):
        # A locally cooling account is not probed and cannot reuse an older receipt.
        return {"eligible": False, "reason": "account-cooling",
                "probeAttempts": 0, "provider": host}
    def cache_tag(row):
        if not row.get("effective"):
            return None
        # CodeBuddy follows the account, so a rebound slot cannot inherit a receipt.
        return row.get("identity") if agent == "codebuddy" else row.get("stamp")
    tag = cache_tag(account)
    result = cached_check(root, agent, key, tag, lambda: check_candidate(key, agent, account))
    attempts = 0 if result.get("cached") else 1
    if result.get("account_action") == "switched":
        # Only an identity verified at switch time may earn a fresh probe.
        verified = result.pop("_verifiedIdentity", None)
        fresh = account_action(agent, ["--status"])
        new_tag = cache_tag(fresh)
        ready = bool(new_tag and new_tag != tag)
        if ready and agent == "codebuddy":
            ready = bool(verified and fresh.get("identity") == verified
                         and verified in quota_recovery.authorized_identities(agent))
        if ready:
            follow = cached_check(root, agent, key, new_tag,
                                  lambda: check_candidate(key, agent, fresh, allow_switch=False))
            if not follow.get("cached"):
                attempts += 1
            switched = result["account_action"]
            result = follow
            result["account_action"] = switched
        else:
            result["account_action"] = "pending"
    result.pop("_verifiedIdentity", None)
    result["probeAttempts"] = attempts
    return dict(result, provider=host)


if __name__ == "__main__":
    sys.exit(main())
