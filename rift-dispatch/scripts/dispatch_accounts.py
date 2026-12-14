"""Handle provider error diagnostics once, outside the model loop."""
import argparse
import fcntl
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

from dispatch_catalog import CATALOG
from dispatch_control import codebuddy_recovery, recovery
import gift_credits
import quota_recovery


def rsw(*args):
    result = subprocess.run(["rsw", *args], capture_output=True, timeout=12)
    if result.returncode:
        raise ValueError("rsw declined the operation")
    return json.loads(result.stdout)


def stamp(agent, name):
    return hashlib.sha256((agent + "\0" + (name or "")).encode()).hexdigest()[:16]


def usable(slot):
    try:
        expiry = datetime.fromisoformat(slot["expires_at"].replace("Z", "+00:00"))
        return expiry > datetime.now(timezone.utc)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def active(run, agent):
    rows = run("status", agent, "--json")["agents"]
    return next(row for row in rows if row.get("id", agent) == agent and row.get("installed"))


def status_result(agent, row):
    """Redacted status for callers; no slot names, identities or raw fields."""
    effective = row.get("effective")
    identity = quota_recovery.identity_of(agent, row)
    return {"agent": agent,
            "stamp": identity if agent == "codebuddy" else stamp(agent, effective),
            "effective": bool(effective),
            "registered": len(row.get("slots") or []),
            "identity": identity}


def handle(agent, diagnostic, apply, run, observed=None):
    classify = codebuddy_recovery if agent == "codebuddy" else recovery
    action = classify(diagnostic)
    if action != "account-quota":
        return {"action": action}
    account = active(run, agent)
    current = account.get("effective")
    if not current:
        return {"action":"login-required"}
    launch_stamp = (quota_recovery.identity_of(agent, account)
                    if agent == "codebuddy" else stamp(agent, current))
    if apply and (not launch_stamp or observed != launch_stamp):
        return {"action": "stale-account"}
    slots = {s.get("name"): s for s in account["slots"] if isinstance(s, dict)}
    current_fp = gift_credits.identity_fingerprint(agent, slots.get(current))
    frozen = set()
    if agent == "codebuddy":
        # An unconfigured list or an unauthorized current identity never switches.
        frozen = quota_recovery.authorized_identities(agent)
        if not frozen or not current_fp or current_fp not in frozen:
            return {"action": "no-available-slot"}
    if apply:
        # The account behind the failed call is exhausted; cool it by identity.
        quota_recovery.observe(agent, account, diagnostic)
    gift_path = agent == "qoder-cn" and gift_credits.is_enabled()
    allowed = set(gift_credits.available_slots()) if gift_path else set()
    # The gift path may only continue on an account the user authorized and
    # that still has a balance. An unauthorized, unidentified or exhausted
    # slot is never used, so a slot rebound to another account is skipped.
    choices = []
    for name, slot in slots.items():
        if name == current:
            continue
        fingerprint = gift_credits.identity_fingerprint(agent, slot)
        if agent == "codebuddy" and fingerprint not in frozen:
            continue  # only deployment-frozen CodeBuddy accounts are candidates
        if current_fp and fingerprint == current_fp:
            continue  # another slot name for the same exhausted account
        if gift_path:
            if fingerprint not in allowed:
                continue
        elif not usable(slot):
            continue
        if quota_recovery.slot_cooling(agent, slot):
            continue
        choices.append(slot)
    if not choices:
        return {"action": "no-available-slot"}
    if not apply:
        return {"action": "can-switch", "alternates": len(choices)}
    chosen = max(choices, key=lambda s: s.get("last_used_at") or "")
    target = chosen["name"]
    selected_fp = gift_credits.identity_fingerprint(agent, chosen)
    run("use", agent, target, "--json")
    after = active(run, agent)
    if after.get("effective") != target:
        return {"action": "pending"}
    verified_fp = None
    if agent == "codebuddy":
        # A deferred use or a slot rebound to another account is not a switch.
        after_slots = {s.get("name"): s for s in after.get("slots") or [] if isinstance(s, dict)}
        verified_fp = gift_credits.identity_fingerprint(agent, after_slots.get(target))
        if not verified_fp or verified_fp != selected_fp or verified_fp not in frozen:
            return {"action": "pending"}
    result = {"action": "switched"}
    if agent == "codebuddy":
        result["verifiedIdentity"] = verified_fp
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    agents = [p["probe"]["agent"] for p in CATALOG.providers.values() if "probe" in p]
    ap.add_argument("--agent", required=True, choices=agents)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--stamp", help="Account stamp recorded before the failed call")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    try:
        if a.status:
            result = status_result(a.agent, active(rsw, a.agent))
        else:
            message = sys.stdin.read(65536)
            classify = codebuddy_recovery if a.agent == "codebuddy" else recovery
            if a.apply and not a.stamp and classify(message)=="account-quota":
                ap.error("--apply requires the account stamp from before the failed call")
            root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home()/".local/state"))) / "rift-dispatch"
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (root / (a.agent + ".lock")).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                result = handle(a.agent, message, a.apply, rsw, a.stamp)
    except (OSError, ValueError, StopIteration, KeyError, subprocess.TimeoutExpired):
        result = {"action": "rsw-unavailable"}
    print(json.dumps(result))
    return 1 if result.get("action") == "rsw-unavailable" else 0


if __name__ == "__main__":
    sys.exit(main())
