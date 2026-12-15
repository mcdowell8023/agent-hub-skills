"""Private recent probe statistics; samples contain no diagnostics or account data."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time


WINDOW = 20
NO_PROBE_REASONS = frozenset({
    "receipt-missing", "receipt-model-mismatch", "opencode-shared-limit",
    "opencode-probe-busy", "opencode-auth-missing", "opencode-binary-unavailable",
    "opencode-state-unavailable", "opencode-model-not-admitted",
    "no-zero-rate-model", "unknown-free-model", "account-cooling",
    "gift-catalog-unavailable", "gift-model-not-offered", "gift-slot-not-authorized",
    "qoder-gift-not-authorized",
})


def _root():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "rift-dispatch" / "probe-stats"


def _path(provider, model):
    binding = json.dumps([provider, model], separators=(",", ":")).encode()
    return _root() / (hashlib.sha256(binding).hexdigest() + ".json")


def _read(path):
    try:
        row = json.loads(path.read_text())
        samples = row.get("samples") if isinstance(row, dict) else None
        if isinstance(samples, list):
            return [sample for sample in samples if isinstance(sample, dict)
                    and type(sample.get("ok")) is bool
                    and type(sample.get("ms")) is int and 0 <= sample["ms"] <= 3600000
                    and type(sample.get("at")) is int][-WINDOW:]
    except (OSError, ValueError, TypeError):
        pass
    return []


def _summary(samples):
    if not samples:
        return None
    count = len(samples)
    successes = sum(sample["ok"] for sample in samples)
    return {"window": WINDOW, "count": count, "successes": successes,
            "successRate": round(successes / count, 4),
            "avgDurationMs": round(sum(sample["ms"] for sample in samples) / count),
            "lastDurationMs": samples[-1]["ms"]}


def observe(provider, receipt, elapsed_ms):
    """Return the current whitelist summary and append at most one real sample."""
    if not isinstance(provider, str) or not isinstance(receipt, dict):
        return None
    model = receipt.get("model")
    if not isinstance(model, str) or not model or len(model) > 256:
        return None
    path = _path(provider, model)
    samples = _read(path)
    actual = (receipt.get("cached") is not True
              and receipt.get("eligible") in (True, False)
              and type(receipt.get("eligible")) is bool
              and receipt.get("reason") not in NO_PROBE_REASONS
              and receipt.get("probeAttempts") != 0
              and type(elapsed_ms) is int and 0 <= elapsed_ms <= 3600000)
    if not actual:
        return _summary(samples)
    root = _root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = root / "stats.lock"
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            samples = _read(path)
            samples.append({"ok": receipt["eligible"], "ms": elapsed_ms, "at": int(time.time())})
            samples = samples[-WINDOW:]
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as out:
                    temporary = out.name
                    json.dump({"samples": samples}, out, separators=(",", ":"))
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temporary, path)
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    return _summary(samples)
