"""Process-scoped Qoder queue evidence shared by probes and ACP wrappers."""
from datetime import datetime
from pathlib import Path
import re
import subprocess
import time


QUEUE_OPERATION = re.compile(r"(?:^|\s)operation=inference\.queue\.getStatus(?:\s|$)")
RETRY_AFTER = re.compile(
    r"[\"']?retry(?:AfterSeconds|_after_seconds|[-_]after)[\"']?\s*[:=]\s*(\d+)", re.I)


def process_family(parent):
    """Only descendants of our own child, never an unrelated same-named CLI."""
    family = {parent}
    try:
        listing = subprocess.check_output(["ps", "-Ao", "pid=,ppid="], text=True, timeout=2)
        rows = [tuple(map(int, row.split())) for row in listing.splitlines() if row.strip()]
        for _ in range(8):
            family.update(pid for pid, ppid in rows if ppid in family)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return family


def _queue_lines(root, pids, start):
    latest = time.time() + 1
    for pid in pids:
        for log in Path(root).glob("*-p" + str(pid) + "/qodercli.log"):
            try:
                with log.open("rb") as stream:
                    stream.seek(max(0, log.stat().st_size - 65536))
                    for line in stream:
                        if b"operation=inference.queue.getStatus" not in line:
                            continue
                        try:
                            stamp = datetime.fromisoformat(line.partition(b" ")[0].decode())
                            if stamp.tzinfo is None:
                                stamp = stamp.astimezone()
                            moment = stamp.timestamp()
                        except (ValueError, OSError):
                            continue
                        if start <= moment <= latest and QUEUE_OPERATION.search(line.decode(errors="replace")):
                            yield line.decode(errors="replace")
            except OSError:
                continue


def queued_since(root, pids, start):
    return next(_queue_lines(root, pids, start), None) is not None


def queued_retry_after(root, pids, start):
    line = next(_queue_lines(root, pids, start), None)
    if line is None:
        return None
    match = RETRY_AFTER.search(line)
    return int(match.group(1)) if match else None
