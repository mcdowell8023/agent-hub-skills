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
from dispatch_control import recovery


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


def handle(agent, diagnostic, apply, run, observed=None):
    action = recovery(diagnostic)
    if action != "account-quota":
        return {"action": action}
    account = active(run, agent)
    current = account.get("effective")
    if not current:
        return {"action":"login-required"}
    if apply and observed != stamp(agent, current):
        return {"action": "stale-account"}
    choices = [s for s in account["slots"] if s.get("name") != current and usable(s)]
    if not choices:
        return {"action": "no-available-slot"}
    if not apply:
        return {"action": "can-switch", "alternates": len(choices)}
    target = max(choices, key=lambda s: s.get("last_used_at") or "")["name"]
    run("use", agent, target, "--json")
    after = active(run, agent)
    return {"action": "switched" if after.get("effective") == target else "pending"}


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
            row = active(rsw, a.agent)
            result = {"agent":a.agent,"stamp":stamp(a.agent,row.get("effective")),
                      "effective":bool(row.get("effective")),"registered":len(row.get("slots", []))}
        else:
            message = sys.stdin.read(65536)
            if a.apply and not a.stamp and recovery(message)=="account-quota":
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
