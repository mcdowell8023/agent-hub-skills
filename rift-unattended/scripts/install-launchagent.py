#!/usr/bin/env python3
"""Manage the five-minute Rift unattended watcher for the current macOS GUI user."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from xml.parsers.expat import ExpatError


LABEL = "io.rift.unattended.watch"
LAUNCHCTL = "/bin/launchctl"
INTERVAL = 300
MARKER = "RIFT_UNATTENDED_LAUNCHAGENT"
CONTEXT_ENV = ("PASEO_HOME", "XDG_STATE_HOME", "CODEX_HOME", "CODEX_SQLITE_HOME")
SYSTEM_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")


class InstallError(Exception):
    pass


def absolute_path(value, name):
    if not value or not Path(value).is_absolute() or any(char in value for char in "\r\n"):
        raise InstallError(f"{name} requires an absolute path without line breaks")
    return value


def job_definition(home):
    python = absolute_path(sys.executable, "Python executable")
    watch = Path(__file__).resolve().with_name("watch.py")
    if not watch.is_file() or not os.access(watch, os.R_OK):
        raise InstallError(f"Cannot read watcher: {watch}")
    volta = Path(absolute_path(os.environ.get("VOLTA_HOME") or str(home / ".volta"), "VOLTA_HOME"))
    paths = [str(home / ".local/bin"), str(volta / "bin"), str(home / ".volta/bin"), *SYSTEM_PATH]
    # Pick up installations in custom tool directories without embedding the shell's entire PATH.
    for executable in ("paseo", "node"):
        if not shutil.which(executable, path=":".join(paths)):
            found = shutil.which(executable)
            if found and Path(found).is_absolute():
                paths.insert(0, str(Path(found).parent))
    if any(":" in path for path in paths):
        raise InstallError("Executable directories cannot contain a colon")
    path = ":".join(dict.fromkeys(paths))
    if not shutil.which("paseo", path=path):
        raise InstallError("Paseo is unavailable in the LaunchAgent PATH")
    env = {"PATH": path, "VOLTA_HOME": str(volta), MARKER: "1"}
    env.update({key: absolute_path(os.environ[key], key) for key in CONTEXT_ENV if os.environ.get(key)})
    return {
        "Label": LABEL,
        "ProgramArguments": [python, absolute_path(str(watch), "Watcher"), "check", "--deliver"],
        "StartInterval": INTERVAL,
        "EnvironmentVariables": env,
    }


def read_plist(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o022 or metadata.st_size > 65536):
            raise InstallError(f"Unsafe LaunchAgent plist: {path}")
        try:
            job = plistlib.load(stream)
        except (ValueError, TypeError, OverflowError, ExpatError, plistlib.InvalidFileException) as error:
            raise InstallError(f"Cannot read LaunchAgent plist: {path}") from error
    if not isinstance(job, dict) or job.keys() != {
        "Label", "ProgramArguments", "StartInterval", "EnvironmentVariables",
    }:
        raise InstallError(f"Existing plist is not managed by this installer: {path}")
    args = job["ProgramArguments"]
    env = job["EnvironmentVariables"]
    if (job["Label"] != LABEL or job["StartInterval"] != INTERVAL
            or not isinstance(args, list) or len(args) != 4
            or not all(isinstance(arg, str) for arg in args)
            or not all(Path(arg).is_absolute() for arg in args[:2])
            or Path(args[1]).name != "watch.py" or args[2:] != ["check", "--deliver"]
            or not isinstance(env, dict) or env.get(MARKER) != "1"
            or not {"PATH", "VOLTA_HOME"} <= env.keys()
            or env.keys() - {"PATH", "VOLTA_HOME", MARKER, *CONTEXT_ENV}
            or not all(isinstance(value, str) for value in env.values())):
        raise InstallError(f"Existing plist is not managed by this installer: {path}")
    return job


def launchctl(*args):
    return subprocess.run(
        [LAUNCHCTL, *args], text=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=15,
    )


def command(*args):
    result = launchctl(*args)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise InstallError(f"launchctl {args[0]} failed ({result.returncode}): {detail}")
    return result.stdout


def disabled_override(domain):
    output = command("print-disabled", domain)
    listing = re.fullmatch(r"\s*disabled services\s*=\s*\{(.*)\}\s*", output, re.DOTALL)
    if listing is None:
        raise InstallError(f"Could not verify disabled services in {domain}")
    entries = re.findall(rf'^\s*"?{re.escape(LABEL)}"?\s*=>\s*(.*)$', listing[1], re.MULTILINE)
    entries = [entry.strip() for entry in entries]
    if not entries:
        return False
    if len(entries) != 1 or entries[0] not in ("enabled", "disabled", "false", "true"):
        raise InstallError(f"Could not verify the enabled state of {LABEL}")
    return entries[0] in ("disabled", "true")


def loaded_job(target, path, owned):
    result = launchctl("print", target)
    if result.returncode:
        if re.search(rf'Could not find service "{re.escape(LABEL)}" in domain\b', result.stderr):
            return {}
        detail = (result.stderr or result.stdout).strip()
        raise InstallError(f"Cannot inspect {target} ({result.returncode}): {detail}")
    source = re.search(r"^[ \t]+path = (.+)$", result.stdout, re.MULTILINE)
    if not owned or source is None or source[1] != str(path):
        raise InstallError(f"Loaded {target} has a different or unverified plist source")
    state = re.search(r"^[ \t]+state = (.+)$", result.stdout, re.MULTILINE)
    if state is None:
        raise InstallError(f"Cannot verify the state of {target}")
    info = {"launchd_state": state[1]}
    last_exit = re.search(r"^[ \t]+last exit code = (-?\d+)$", result.stdout, re.MULTILINE)
    if last_exit:
        info["last_exit_code"] = int(last_exit[1])
    return info


def readback(domain, target, path, job):
    disabled = disabled_override(domain)
    state = loaded_job(target, path, job is not None)
    return {
        "label": LABEL, "domain": domain, "plist": str(path), "installed": job is not None,
        "disabled": disabled, "loaded": bool(state), "start_interval_seconds": INTERVAL if job else None,
        **state,
    }


def write_plist(path, job):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".rift-unattended-") as staged:
        plistlib.dump(job, staged)
        staged.flush()
        os.link(staged.name, path)


def apply(mode, domain, target, path, expected):
    job = read_plist(path)
    info = readback(domain, target, path, job)
    if mode == "check":
        return info
    if mode == "install":
        if job is None:
            write_plist(path, expected)
            job = read_plist(path)
        if job != expected:
            raise InstallError(f"Existing managed plist differs from this installation: {path}")
        if info["disabled"]:
            command("enable", target)
            if disabled_override(domain):
                raise InstallError(f"Could not verify enable of {target}")
        if not info["loaded"]:
            command("bootstrap", domain, str(path))
    else:
        if job is None:
            raise InstallError(f"No managed LaunchAgent plist at {path}")
        if not info["disabled"]:
            command("disable", target)
            if not disabled_override(domain):
                raise InstallError(f"Could not verify durable disable of {target}")
        if info["loaded"]:
            command("bootout", target)
    return readback(domain, target, path, read_plist(path))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    for mode in ("dry-run", "install", "check", "stop"):
        modes.add_argument(f"--{mode}", dest="mode", action="store_const", const=mode)
    mode = parser.parse_args(argv).mode or "dry-run"
    try:
        if platform.system() != "Darwin":
            raise InstallError("The LaunchAgent requires macOS")
        home = Path.home().resolve(strict=True)
        path = home / "Library" / "LaunchAgents" / (LABEL + ".plist")
        expected = job_definition(home) if mode in ("dry-run", "install") else None
        if mode == "dry-run":
            print(str(path))
            print(plistlib.dumps(expected).decode(), end="")
            return 0
        domain = f"gui/{os.getuid()}"
        target = f"{domain}/{LABEL}"
        if mode == "install" and not path.parent.is_dir():
            # Verify the GUI domain and absence of another job before making any files.
            readback(domain, target, path, None)
            path.parent.mkdir(parents=True, exist_ok=True)
        if mode in ("install", "stop") and path.parent.exists():
            # Serialize this installer's changes without leaving a lock file in LaunchAgents.
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                info = apply(mode, domain, target, path, expected)
            finally:
                os.close(fd)
        else:
            info = apply(mode, domain, target, path, expected)
        print(json.dumps(info))
        if mode == "stop":
            return 0 if info["installed"] and info["disabled"] and not info["loaded"] else 1
        return 0 if info["installed"] and info["loaded"] and not info["disabled"] else 1
    except (InstallError, OSError, subprocess.SubprocessError) as error:
        print(f"rift-unattended: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
