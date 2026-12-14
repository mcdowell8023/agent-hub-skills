"""Account-level quota cooldown and frozen CodeBuddy authorization.

The stores hold one-way account fingerprints, a reason code and a cooldown
end, never account names or provider diagnostics. A server-named reset instant
sets the cooldown end; an account-level failure without one cools down briefly.
The cooldown follows the account, so a renamed slot for the same account stays
excluded while another account is not penalized.

CodeBuddy auto-switching is only allowed between account fingerprints frozen
before deployment. An unconfigured list, an unauthorized current identity or
an unauthorized candidate never switches. Qoder keeps its own gift credits
authorization and is not affected by this list.

File layout under XDG_STATE_HOME/rift-dispatch (all 0600, dirs 0700)

    codebuddy-auth.json   {"version":1,"fingerprints":["16-hex", ...]}
    quota/codebuddy.json  {"<16-hex>":{"until":<epoch>,"reason":"account-quota"}, ...}
"""
import argparse
import fcntl
import json
import math
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

import gift_credits

RESET = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+UTC\s*([+-]\d{1,2})", re.I)
RESET_KEYS = frozenset({"resetat", "reset_at", "reset", "resettime", "reset_time"})
SHORT = 60
MAX_SPAN = 7 * 86400
REASON = "account-quota"
AUTH_VERSION = 1


def root():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "rift-dispatch" / "quota"


def auth_path(agent):
    """Frozen authorization list of an rsw agent, beside the cooldown store."""
    return root().parent / (agent + "-auth.json")


def authorized_identities(agent):
    """Fingerprints frozen by explicit authorization; empty means switch nothing."""
    try:
        row = json.loads(auth_path(agent).read_text())
    except (OSError, ValueError):
        return set()
    if not isinstance(row, dict) or row.get("version") != AUTH_VERSION:
        return set()
    values = row.get("fingerprints")
    if not isinstance(values, list):
        return set()
    return {value for value in values
            if isinstance(value, str) and gift_credits.FINGERPRINT.fullmatch(value)}


def authorize(agent, fingerprints, replace=False):
    """Freeze an explicit list of account fingerprints for auto-switching."""
    values = set(fingerprints or [])
    if not values or any(not isinstance(value, str)
                         or not gift_credits.FINGERPRINT.fullmatch(value) for value in values):
        raise ValueError("A non-empty list of 16-hex account fingerprints is required.")
    previous = authorized_identities(agent)
    if previous and previous != values and not replace:
        raise ValueError("Authorization is already frozen; use --replace to re-freeze it.")
    directory = root().parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = auth_path(agent)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as out:
        json.dump({"version": AUTH_VERSION, "fingerprints": sorted(values)}, out)
    os.replace(out.name, path)
    return {"fingerprints": sorted(values)}


def discover_identities(agent, run=None):
    """Read one-way account fingerprints from rsw status; no names are returned."""
    if run is None:
        def run(*args):
            result = subprocess.run(["rsw", *args], capture_output=True, timeout=12)
            if result.returncode:
                raise ValueError("rsw declined the operation")
            return json.loads(result.stdout)
    rows = run("status", agent, "--json")["agents"]
    row = next(r for r in rows if r.get("id", agent) == agent and r.get("installed"))
    found = set()
    for slot in row.get("slots") or []:
        fingerprint = gift_credits.identity_fingerprint(agent, slot)
        if fingerprint:
            found.add(fingerprint)
    return sorted(found)


def _epoch(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            try:
                return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
            except ValueError:
                return None
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    if number > 1e11:
        number /= 1000  # epoch milliseconds
    return number


def _reset_value(obj):
    """Find a server reset instant in a structured ACP error."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(key, str) and key.lower() in RESET_KEYS:
                found = _epoch(value)
                if found:
                    return found
        for value in obj.values():
            found = _reset_value(value)
            if found:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _reset_value(value)
            if found:
                return found
    return None


def reset_instant(diagnostic):
    """Epoch of a server reset from structured data, ISO text, UTC text or epoch."""
    if not isinstance(diagnostic, str) or not diagnostic:
        return None
    try:
        found = _reset_value(json.loads(diagnostic))
    except (TypeError, ValueError):
        found = None
    if found:
        return found
    match = RESET.search(diagnostic)
    if not match:
        return None
    try:
        offset = int(match.group(2))
        zone = ("+" if offset >= 0 else "-") + f"{abs(offset):02d}:00"
        return datetime.fromisoformat(match.group(1) + zone).timestamp()
    except (TypeError, ValueError):
        return None


def identity_of(agent, row):
    """Fingerprint of the account behind the effective slot of a status row."""
    if not isinstance(row, dict):
        return None
    current = row.get("effective")
    slots = row.get("slots") if isinstance(row.get("slots"), list) else []
    slot = next((s for s in slots if isinstance(s, dict) and s.get("name") == current), None)
    if slot is None:
        return None
    return gift_credits.identity_fingerprint(agent, slot)


def observe_identity(agent, fingerprint, diagnostic, now=None):
    """Cool one account by fingerprint; an existing longer cooldown is kept."""
    if not isinstance(fingerprint, str) or not gift_credits.FINGERPRINT.fullmatch(fingerprint):
        return {"action": "unattributed"}
    clock = time.time() if now is None else now
    reset = reset_instant(diagnostic)
    if reset is None or reset <= clock:
        until = clock + SHORT
    else:
        until = min(reset, clock + MAX_SPAN)
    record = _store(agent, fingerprint, {"until": until, "reason": REASON}, clock)
    return {"action": "cooled", "until": record["until"]}


def observe(agent, row, diagnostic, now=None):
    """Cool the account behind the failed call; the caller classified the diagnostic."""
    fingerprint = identity_of(agent, row)
    if not fingerprint:
        return {"action": "unattributed"}
    return observe_identity(agent, fingerprint, diagnostic, now)


def identity_cooling(agent, fingerprint, now=None):
    """True while this account fingerprint is cooling down locally."""
    if not isinstance(fingerprint, str) or not gift_credits.FINGERPRINT.fullmatch(fingerprint):
        return False
    clock = time.time() if now is None else now
    try:
        store = json.loads((root() / (agent + ".json")).read_text())
    except (OSError, ValueError):
        return False
    entry = store.get(fingerprint) if isinstance(store, dict) else None
    return (isinstance(entry, dict) and isinstance(entry.get("until"), (int, float))
            and not isinstance(entry.get("until"), bool) and entry["until"] > clock)


def slot_cooling(agent, slot, now=None):
    """True while the account behind this slot is cooling down locally."""
    return identity_cooling(agent, gift_credits.identity_fingerprint(agent, slot), now)


def _store(agent, fingerprint, record, clock):
    directory = root()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / (agent + ".json")
    with (directory / (agent + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            store = json.loads(path.read_text())
            if not isinstance(store, dict):
                store = {}
        except (OSError, ValueError):
            store = {}
        store = {key: value for key, value in store.items()
                 if isinstance(value, dict) and isinstance(value.get("until"), (int, float))
                 and value["until"] > clock}
        previous = store.get(fingerprint)
        if (isinstance(previous, dict) and isinstance(previous.get("until"), (int, float))
                and previous["until"] > record["until"]):
            record = previous
        store[fingerprint] = record
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as out:
            json.dump(store, out)
        os.replace(out.name, path)
    return record


def main(argv=None):
    ap = argparse.ArgumentParser(description="CodeBuddy account fingerprints and quota cooldown.")
    sub = ap.add_subparsers(dest="action", required=True)
    shown = sub.add_parser("fingerprints", help="Print one-way account hashes from rsw status.")
    shown.add_argument("--agent", default="codebuddy", choices=("codebuddy",))
    frozen = sub.add_parser("authorize", help="Freeze the explicit account list used for auto-switch.")
    frozen.add_argument("--agent", default="codebuddy", choices=("codebuddy",))
    frozen.add_argument("--fingerprint", action="append", default=[],
                        help="16-hex account fingerprint; repeat for every account")
    frozen.add_argument("--replace", action="store_true",
                        help="Required when an authorization list already exists")
    args = ap.parse_args(argv)
    try:
        if args.action == "fingerprints":
            result = {"fingerprints": discover_identities(args.agent)}
        else:
            result = authorize(args.agent, args.fingerprint, args.replace)
    except (OSError, ValueError, subprocess.SubprocessError, TypeError, StopIteration, KeyError):
        print(json.dumps({"error": "Invalid fingerprint, state file or rsw status."}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
