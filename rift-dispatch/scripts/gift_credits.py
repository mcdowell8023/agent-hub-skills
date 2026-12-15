"""Local lifecycle for the non-cash Qoder gift-credit path.

The state stores slot fingerprints only, never account names. Registration in
rsw is the authorization fact: every named slot registered when the user
enabled the path is frozen, and a stale expiry in the snapshot never removes
one. The balance is proven by a live probe, never by the snapshot.

Exhaustion is written only for an explicit, slot-attributable balance signal:
the gift or add-on balance of this account is gone. A usage report such as
"Plan Credits Used 0/0, Add-on Credits Used 1/600", a public or window limit, a
queue, a plain 429, a plan quota and an unclear top-up source are all ignored.
The slot fingerprint comes from the moment the call started, and only a reason
code is persisted. When every frozen slot is exhausted the path retires
permanently. Manual ``exhaust`` is the full explicit conclusion.
"""
import argparse
import fcntl
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import stat
import subprocess
import tempfile


VERSION = 2
AGENT = "qoder-cn"
STATE_NAME = "qoder-gift.json"
LOCK_NAME = "qoder-gift.lock"
FINGERPRINT = re.compile(r"^[0-9a-f]{16}$")
HEX16 = re.compile(r"\b[0-9a-f]{16}\b")
REASON_CODE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
GIFT_EXHAUSTED = "gift-balance-exhausted"

# Public, per-window or transient conditions never prove gift credits ran out.
# A bare HTTP 429 is not listed here: on its own it carries no gift or account
# evidence, so the positive checks below still ignore it, while an explicit
# account-attributed gift balance is allowed through when prefixed with 429.
# Shared, queued and time-windowed limits are excluded here and never pass.
TRANSIENT = re.compile(
    r"organization|workspace|service[- ]wide|per[- ]ip|concurren|"
    r"isqueued|resource_limit|retryafterseconds|rate[_ -]?limit|"
    r"window|shared|queue|per\s+(?:minute|second|hour|day)|"
    r"排队|队列|五小时|five[- ]hour|共享|今日|daily|today|"
    r"single[- ]slot|单槽|名额|并发|频率", re.I)
# A usage report is not an exhaustion: "Plan Credits Used 0/0, Add-on Credits Used 1/600".
# A used-of-total ratio always reads as a report, never as a balance that is gone.
USAGE_REPORT = re.compile(
    r"credits?\s+used|quota\s+used|used\s*[:：]?\s*\d+\s*/|已用\s*[\d/]|用量|usage\s*[:：]|"
    r"\d+\s*/\s*\d+", re.I)
# Plan credits belong to a subscription, not to a gift balance.
PLAN_CREDITS = re.compile(r"plan\s+credits?|套餐额度|套餐积分", re.I)
# A topped-up or paid balance has an unclear source, so it never proves a gift ran out.
RECHARGED = re.compile(r"recharge|top[- ]?up|充值|购买|purchas|付费|扣费|按量", re.I)
# The balance source must name the gift or add-on allowance explicitly.
GIFT_SOURCE = re.compile(r"赠额|赠送|附加|addon|add[- ]?on|gift", re.I)
# A per-account gift wording; a shared or window limit is excluded by TRANSIENT.
PER_ACCOUNT_GIFT = re.compile(
    r"gift\s+credits?|add[- ]?on\s+credits?|赠额|赠送额度|附加额度|赠送积分", re.I)
ACCOUNT_SCOPE = re.compile(r"账号|账户|帐户|个人|用户|余额|额度|balance|account|personal|your|quota", re.I)
# A complete zero value: a standalone 0, optionally with only zeros after the
# decimal point. "0" and "0.00" are zero; "0.5", "10.0" and "100" are not.
ZERO = r"(?<![\d.])0(?:\.0+)?(?!\.?\d)"
# Clause boundaries keep a separate claim from being attributed to the gift.
# A period before a digit is a decimal point, not a clause boundary.
CLAUSE_SPLIT = re.compile(r"[;；,，。!?！？\n]|\.(?!\d)")
# The balance itself is gone, not merely reported as used.
BALANCE_ZERO = re.compile(
    r"用尽|用完|耗尽|exhausted|depleted|insufficient|"
    r"余额\s*(?:为|是|:)?\s*" + ZERO +
    r"|remaining\s*(?:is|:|=)?\s*" + ZERO +
    r"|balance\s*(?:is|:|=)?\s*" + ZERO +
    r"|credits?\s*[:：]\s*" + ZERO +
    r"|" + ZERO + r"\s*(?:remaining|left)\b|"
    r"no\s+\w*\s*credits?\s+(?:remaining|left)", re.I)
# An explicit denial is the opposite of an exhaustion: "credits are not exhausted".
NEGATED = re.compile(
    r"not\s+(?:yet\s+|already\s+|been\s+)*(?:exhausted|depleted|used\s*up|run\s*out)|"
    r"still\s+available|"
    r"未耗尽|未用尽|未用完|没有耗尽|没有用尽|没有用完|仍有余额|还有余额|尚有余额", re.I)


def _now():
    return datetime.now(timezone.utc).isoformat()


class MissingEvidence(ValueError):
    """A fact the command needs was not available; the caller has to supply it."""


def default_state():
    return {"version": VERSION, "enabled": False, "retired": False,
            "source": None, "scope": None, "expires_at": None,
            "slots": [], "retired_at": None, "evidence": None, "reason": None,
            "unidentified": 0}


def state_dir():
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return root / "rift-dispatch" / "qoder-gift"


def slot_identity(slot):
    """The stable account identity behind a slot.

    The uid identifies the account, so it is preferred; the username is the
    weaker fallback. The rsw credential fingerprint and the generation counter
    are deliberately not used: they follow the credential, not the account, so
    a refreshed login would look like a different account.
    """
    if not isinstance(slot, dict):
        return None
    identity = slot.get("identity")
    if not isinstance(identity, dict):
        return None
    uid = identity.get("uid")
    if isinstance(uid, str) and uid.strip():
        return "uid:" + uid.strip()
    username = identity.get("username")
    if isinstance(username, str) and username.strip():
        return "user:" + username.strip()
    return None


def identity_fingerprint(agent, slot):
    """Redacted fingerprint of the account behind a slot.

    Only the one-way stamp is persisted, never the raw uid or username. The
    stamp follows the account: a refreshed credential keeps the same stamp, a
    slot rebound to another account gets a different one and therefore no
    inherited authorization. A slot without a stable identity has no stamp and
    is never authorized.
    """
    identity = slot_identity(slot)
    if not identity:
        return None
    return hashlib.sha256((agent + "\0" + identity).encode()).hexdigest()[:16]


def _default_run(*args):
    result = subprocess.run(["rsw", *args], capture_output=True, timeout=12)
    if result.returncode:
        raise ValueError("rsw declined the operation")
    return json.loads(result.stdout)


def _slot_rows(run):
    payload = run("status", AGENT, "--json")
    row = next(r for r in payload["agents"]
               if r.get("id", AGENT) == AGENT and r.get("installed"))
    return row


def _named(slot):
    """A slot counts only when it carries a name; the name itself is never stored."""
    if not isinstance(slot, dict):
        return None
    name = slot.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    return name


def _slot_records(run):
    """Registered slots of the Qoder agent with the fingerprint of their account."""
    try:
        row = _slot_rows(run)
    except (AttributeError, KeyError, OSError, StopIteration, TypeError, ValueError, subprocess.SubprocessError):
        return []
    entries = row.get("slots")
    entries = entries if isinstance(entries, list) else []
    by_name = {}
    for slot in entries:
        name = _named(slot)
        if name and name not in by_name:
            by_name[name] = slot
    records = []
    for name, slot in by_name.items():
        records.append({"name": name, "fingerprint": identity_fingerprint(AGENT, slot)})
    effective = row.get("effective")
    if isinstance(effective, str) and effective.strip() and effective not in by_name:
        # The effective slot is registered even when the snapshot carries no identity for it.
        records.append({"name": effective, "fingerprint": None})
    return records


def discover_slot_records(run=None):
    """Registered slots of the Qoder agent with the fingerprint of their account.

    A slot without a stable identity is reported with an empty fingerprint, so
    the caller can count it and leave it unauthorized.
    """
    return _slot_records(run or _default_run)


def discover_slots(run=None):
    """Fingerprints of the accounts behind the registered rsw Qoder slots.

    Registration is the authorization fact. The expiry in the rsw snapshot is
    not: gift slots report a stale or zero timestamp while the native CLI still
    serves them, so an expired snapshot never removes a registered slot. The
    fingerprint follows the account rather than the slot name, so a slot that
    was rebound to another account carries no inherited authorization.
    """
    records = discover_slot_records(run)
    return sorted({r["fingerprint"] for r in records if r["fingerprint"]})


def current_slot_fingerprint(run=None):
    """Fingerprint of the account behind the slot that is effective right now."""
    try:
        row = _slot_rows(run or _default_run)
    except (AttributeError, KeyError, OSError, StopIteration, TypeError, ValueError, subprocess.SubprocessError):
        return None
    entries = row.get("slots")
    entries = entries if isinstance(entries, list) else []
    effective = row.get("effective")
    slot = next((s for s in entries if _named(s) == effective), None)
    if slot is None:
        return None
    return identity_fingerprint(AGENT, slot)


def _read_unlocked(strict=False):
    path = state_dir() / STATE_NAME
    if not path.exists():
        return default_state()
    try:
        handle = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK))
    except OSError:
        if strict:
            raise
        return default_state()
    with handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 16384):
            if strict:
                raise ValueError("Gift state is not a private regular file.")
            return default_state()
        try:
            row = json.load(handle)
        except (ValueError, TypeError):
            return default_state()
    if not _valid(row):
        return _migrate(row)
    return row


def _migrate(row):
    """Read a state written by an earlier fingerprint scheme.

    The name-only fingerprints of version 1 cannot be compared with the account
    fingerprints any more, so the frozen list is dropped and the gift path has
    to be enabled again by the user. A retirement stays in force, because it is
    the safer conclusion.
    """
    if isinstance(row, dict) and row.get("version") == 1:
        migrated = default_state()
        migrated["retired"] = bool(row.get("retired"))
        migrated["retired_at"] = row.get("retired_at")
        migrated["evidence"] = row.get("evidence")
        migrated["reason"] = row.get("reason")
        return migrated
    return default_state()


def _valid(row):
    if not isinstance(row, dict) or row.get("version") != VERSION:
        return False
    if not isinstance(row.get("enabled"), bool) or not isinstance(row.get("retired"), bool):
        return False
    slots = row.get("slots")
    if not isinstance(slots, list):
        return False
    for slot in slots:
        if not isinstance(slot, dict) or not FINGERPRINT.fullmatch(str(slot.get("fingerprint", ""))):
            return False
        if not isinstance(slot.get("exhausted"), bool):
            return False
    return True


def _write_unlocked(row):
    directory = state_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / STATE_NAME
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False, encoding="utf-8") as out:
        try:
            json.dump(row, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
            os.chmod(out.name, 0o600)
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def _lock():
    directory = state_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return (directory / LOCK_NAME).open("a")


def _read():
    directory = state_dir()
    if not directory.exists():
        return default_state()
    with _lock() as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        return _read_unlocked()


def _mutate(change):
    """One exclusive lock per change; readers never see a partial write."""
    with _lock() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        row = _read_unlocked(strict=True)
        before = json.dumps(row, sort_keys=True)
        updated = change(row)
        if updated is not None:
            if json.dumps(updated, sort_keys=True) != before:
                _write_unlocked(updated)
            return updated
        return row


def _expiry(value):
    if value is None:
        return None
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None or instant <= datetime.now(timezone.utc):
        raise ValueError("Expiry must be a future timestamp with time zone.")
    return instant.astimezone(timezone.utc).isoformat()


def _text(value, field, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise ValueError("Invalid " + field + ".")
    return value.strip()


def _require_approval(value):
    if value is not True:
        raise ValueError("Explicit user authorization is required.")


def is_retired():
    return bool(_read().get("retired"))


def is_enabled():
    row = _read()
    if not row.get("enabled") or row.get("retired"):
        return False
    expiry = row.get("expires_at")
    if expiry:
        try:
            if datetime.fromisoformat(expiry.replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                return False
        except (AttributeError, TypeError, ValueError):
            return False
    return True


def status():
    row = _read()
    slots = row.get("slots") or []
    return {"enabled": bool(row.get("enabled")), "active": is_enabled(),
            "retired": bool(row.get("retired")), "expires_at": row.get("expires_at"),
            "source": row.get("source"), "frozenSlots": len(slots),
            "exhaustedSlots": sum(1 for s in slots if s.get("exhausted")),
            "unidentifiedSlots": row.get("unidentified", 0),
            "retiredAt": row.get("retired_at"), "reason": row.get("reason")}


def authorized_slots():
    """Fingerprints frozen when the user authorized the gift path."""
    row = _read()
    return [s["fingerprint"] for s in (row.get("slots") or [])
            if isinstance(s, dict) and isinstance(s.get("fingerprint"), str)]


def available_slots():
    """Authorized slots that are not exhausted yet; these stay usable candidates."""
    row = _read()
    return [s["fingerprint"] for s in (row.get("slots") or [])
            if isinstance(s, dict) and isinstance(s.get("fingerprint"), str) and not s.get("exhausted")]


def may_probe(fingerprint):
    """Only an enabled, unretired path may probe an authorized, unexhausted slot.

    An unauthorized slot and an already exhausted slot are never probed, so a
    live request never widens the existing authorization and never spends on a
    balance that is known to be gone.
    """
    if not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint):
        return False
    if not is_enabled():
        return False
    return fingerprint in available_slots()


def enable(scope, source, expires_at, user_approved=False, slots=None, current_slot_only=False):
    """Freeze the authorized slots present now. Re-enabling never adds slots.

    With ``current_slot_only`` only the account that is effective right now is
    frozen, and only when it carries a stable identity. Without that evidence
    the command reports the missing item instead of falling back to every
    registered slot.
    """
    _require_approval(user_approved)
    scope = _text(scope, "scope", 1024)
    source = _text(source, "source", 256)
    expiry = _expiry(expires_at)
    unidentified = 0
    if current_slot_only:
        if slots:
            raise ValueError("The current slot and an explicit slot list cannot be combined.")
        current = current_slot_fingerprint()
        if not current:
            raise MissingEvidence(
                "No current Qoder slot with a stable identity was found; "
                "run rsw status qoder-cn --json, register a slot, then retry.")
        slots = [current]
    elif slots is None:
        records = discover_slot_records()
        unidentified = sum(1 for record in records if not record["fingerprint"])
        slots = [record["fingerprint"] for record in records if record["fingerprint"]]
    if not isinstance(slots, (list, tuple)) or not slots:
        raise ValueError("No authorized Qoder slot is available to freeze.")
    frozen = []
    for item in slots:
        if isinstance(item, dict):
            item = item.get("fingerprint")
        if not isinstance(item, str) or not FINGERPRINT.fullmatch(item):
            raise ValueError("Invalid slot fingerprint.")
        frozen.append(item)
    frozen = sorted(set(frozen))

    def change(row):
        if row.get("retired"):
            raise ValueError("Gift credits are retired; enable is not available.")
        if row.get("enabled"):
            # An existing authorization is never widened by another enable.
            return None
        row["enabled"] = True
        row["scope"] = scope
        row["source"] = source
        row["expires_at"] = expiry
        row["unidentified"] = unidentified
        row["slots"] = [{"fingerprint": fp, "exhausted": False, "at": None,
                         "source": None, "reason": None}
                        for fp in frozen]
        return row

    return _mutate(change)


def exhaust(evidence, user_approved=False):
    """Full explicit conclusion: retire everything, even without slot signals."""
    _require_approval(user_approved)
    evidence = _text(evidence, "evidence", 1024)
    at = _now()

    def change(row):
        row["retired"] = True
        row["retired_at"] = at
        row["evidence"] = evidence
        row["reason"] = "manual-exhaust"
        row["enabled"] = False
        for slot in row.setdefault("slots", []):
            if isinstance(slot, dict) and not slot.get("exhausted"):
                slot.update(exhausted=True, at=at, source="manual-exhaust", reason="manual-exhaust")
        return row

    return _mutate(change)


def disable():
    """Pause the path without reversing a retirement or clearing slot marks."""
    def change(row):
        row["enabled"] = False
        return row
    return _mutate(change)


def mark_slot_exhausted(fingerprint, reason, source="probe"):
    """Idempotent per slot; retire only when every frozen slot is exhausted.

    Only a reason code is persisted. A raw provider diagnostic never reaches the
    state file, so the record cannot leak account or service detail.
    """
    if not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint):
        return {"action": "ignored"}
    if not isinstance(reason, str) or not REASON_CODE.fullmatch(reason):
        raise ValueError("Only a reason code can be persisted.")
    at = _now()
    observed = {"matched": False, "retired": False}

    def change(row):
        if row.get("retired") or not row.get("enabled"):
            return None
        slots = row.get("slots") or []
        match = next((s for s in slots if isinstance(s, dict)
                      and s.get("fingerprint") == fingerprint and not s.get("exhausted")), None)
        if match is None:
            return None
        observed["matched"] = True
        match.update(exhausted=True, at=at, source=source, reason=reason)
        if all(isinstance(s, dict) and s.get("exhausted") for s in slots):
            row["retired"] = True
            row["retired_at"] = at
            row["reason"] = reason
            row["enabled"] = False
        observed["retired"] = bool(row["retired"])
        return row

    _mutate(change)
    if not observed["matched"]:
        return {"action": "ignored"}
    return {"action": "slot-exhausted", "fingerprint": fingerprint, "retired": observed["retired"]}


def explicit_balance_exhaustion(diagnostic):
    """True only for an account-attributed gift balance that is actually gone.

    A usage report such as "Plan Credits Used 0/0, Add-on Credits Used 1/600"
    is not an exhaustion, a plain 429 or a queue is not an exhaustion, and a
    balance whose source is unclear (a top-up or a paid plan) never counts.
    """
    if not isinstance(diagnostic, str) or not diagnostic.strip():
        return False
    if TRANSIENT.search(diagnostic):
        return False
    if NEGATED.search(diagnostic):
        return False
    if USAGE_REPORT.search(diagnostic) or PLAN_CREDITS.search(diagnostic):
        return False
    if RECHARGED.search(diagnostic):
        return False
    if not GIFT_SOURCE.search(diagnostic):
        return False
    # Each clause must carry its own gift source and exhaustion. An exhaustion
    # word in another clause, such as "request quota exhausted", does not count.
    if not any(GIFT_SOURCE.search(part) and BALANCE_ZERO.search(part)
               for part in CLAUSE_SPLIT.split(diagnostic)):
        return False
    return bool(PER_ACCOUNT_GIFT.search(diagnostic) or ACCOUNT_SCOPE.search(diagnostic))


def observe(diagnostic, source="probe", stamp=None):
    """Persist an exhaustion only for an explicit, slot-attributable signal.

    The slot fingerprint must come from the moment the call started. A slot
    looked up afterwards would attribute the signal to whatever account is
    effective now, so no fallback is taken and an unattributable signal is
    dropped instead.
    """
    if not explicit_balance_exhaustion(diagnostic):
        return {"action": "ignored", "reason": "not-a-gift-balance-exhaustion"}
    if not isinstance(stamp, str) or not FINGERPRINT.fullmatch(stamp):
        return {"action": "unattributed"}
    return mark_slot_exhausted(stamp, GIFT_EXHAUSTED, source)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("status", help="Read back the local lifecycle state.")
    enable_cmd = sub.add_parser("enable", help="Freeze the authorized rsw Qoder slots present now.")
    enable_cmd.add_argument("--scope", required=True)
    enable_cmd.add_argument("--source", required=True)
    enable_cmd.add_argument("--expires-at")
    enable_cmd.add_argument("--user-approved", action="store_true")
    enable_cmd.add_argument("--current-slot-only", action="store_true",
                             help="Freeze only the account that is effective right now.")
    exhaust_cmd = sub.add_parser("exhaust", help="Explicit full conclusion: retire all slots.")
    exhaust_cmd.add_argument("--evidence", required=True)
    exhaust_cmd.add_argument("--user-approved", action="store_true")
    sub.add_parser("disable", help="Pause the path; does not reverse a retirement.")
    args = ap.parse_args(argv)
    try:
        if args.action == "status":
            result = status()
        elif args.action == "enable":
            enable(args.scope, args.source, args.expires_at, args.user_approved,
                   current_slot_only=args.current_slot_only)
            result = status()
        elif args.action == "exhaust":
            exhaust(args.evidence, args.user_approved)
            result = status()
        else:
            disable()
            result = status()
    except MissingEvidence as exc:
        # A missing fact is reported as such; the command never picks a default.
        print(json.dumps({"error": str(exc), "missing": True}, ensure_ascii=False))
        return 2
    except (OSError, ValueError, TypeError):
        print(json.dumps({"error": "Invalid lifecycle command or private storage."}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
