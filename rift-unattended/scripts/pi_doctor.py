#!/usr/bin/env python3
"""Preflight for a Pi unattended Paseo session.

Checks the host, Pi extensions, Paseo agent identity, watch enrollment and
heartbeat ownership. Read-only: never reloads, installs, creates or deletes.
Exit 0 when the core Pi prerequisites pass; 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

MIN_PI = (0, 80, 6)
GOAL_PKG = "@narumitw/pi-goal"
LOOP_PKG = "@trevonistrevon/pi-loop"


def run(cmd: list[str], env: dict | None = None, timeout: int = 20) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, "command not found"
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def parse_json(text: str):
    start = text.find("{")
    if start < 0:
        return None
    try:
        return json.loads(text[start:])
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default=os.environ.get("PASEO_AGENT_ID", ""))
    ap.add_argument("--min-pi", default="0.80.6")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    checks: list[dict] = []
    def add(name: str, ok: bool, detail: str, action: str = ""):
        checks.append({"check": name, "ok": ok, "detail": detail, "action": action})

    pi = shutil.which("pi")
    add("pi", bool(pi), pi or "not found", "install pi first")
    if pi:
        _, out = run([pi, "--version"])
        ver = out.strip().splitlines()[-1] if out.strip() else "unknown"
        try:
            parts = tuple(int(x) for x in ver.split(".")[:3])
            ok = parts >= MIN_PI
        except Exception:
            ok = False
        add("pi_version", ok, ver, "pi update self")

        _, out = run([pi, "list"], timeout=30)
        add("pi_goal", GOAL_PKG in out, "installed" if GOAL_PKG in out else "missing",
            f"pi install npm:{GOAL_PKG}")
        add("pi_loop", LOOP_PKG in out, "installed" if LOOP_PKG in out else "optional, missing",
            f"pi install npm:{LOOP_PKG}")

    paseo = shutil.which("paseo")
    add("paseo", bool(paseo), paseo or "not found", "install Paseo")

    agent = args.agent
    add("agent_id", bool(agent), agent or "missing", "export PASEO_AGENT_ID or pass --agent")
    if paseo and agent:
        _, out = run([paseo, "agent", "inspect", "--json", agent], timeout=30)
        obj = parse_json(out)
        if obj:
            add("agent_provider", obj.get("Provider") == "pi", str(obj.get("Provider")),
                "use a Pi session, or switch provider")
            add("agent_status", obj.get("Status") in ("idle", "running"), str(obj.get("Status")),
                "check paseo agent inspect")
            add("agent_cwd", bool(obj.get("Cwd")), str(obj.get("Cwd")), "")
        else:
            add("agent_inspect", False, out.strip()[:200], "check agent id and daemon")

    if agent:
        env = dict(os.environ, PASEO_AGENT_ID=agent)
        script = os.path.join(os.path.dirname(__file__), "watch.py")
        _, out = run([sys.executable, script, "status"], env=env, timeout=30)
        obj = parse_json(out)
        if obj:
            add("watch_enrolled", bool(obj.get("enrolled")), json.dumps(obj, ensure_ascii=False)[:300],
                "python3 watch.py enroll --heartbeat <id>")
            add("watch_status", obj.get("status") in ("ok", "unknown"), str(obj.get("status")),
                "check watch.py status")
            if obj.get("reason") == "heartbeat_missing":
                add("heartbeat_present", False, "heartbeat_missing",
                    "paseo heartbeat create ...; watch.py leave; watch.py enroll --heartbeat <new>")
        else:
            add("watch_status_read", False, out.strip()[:200], "check PASEO_AGENT_ID")

    failed_core = [c for c in checks if not c["ok"] and c["check"] in
                   ("pi", "pi_version", "pi_goal", "paseo", "agent_id", "agent_provider")]
    if args.json:
        print(json.dumps({"ok": not failed_core, "checks": checks}, ensure_ascii=False, indent=2))
    else:
        for c in checks:
            print(("PASS " if c["ok"] else "FAIL ") + c["check"] + ": " + c["detail"])
            if not c["ok"] and c["action"]:
                print("      -> " + c["action"])
        print("\nRESULT: " + ("PASS" if not failed_core else "FAIL"))
    return 0 if not failed_core else 1


if __name__ == "__main__":
    raise SystemExit(main())
