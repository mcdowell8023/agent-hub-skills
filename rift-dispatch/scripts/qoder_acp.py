"""Pass through Qoder ACP. Surface long waits, provider errors and empty replies."""
import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path
from datetime import datetime

from dispatch_control import codebuddy_recovery, recovery, account_action
import gift_credits


def notice(session, text):
    return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session,
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}}


def queued_since(root, pids, start):
    for pid in pids:
        for log in root.glob("*-p" + str(pid) + "/qodercli.log"):
            try:
                with log.open("rb") as stream:
                    stream.seek(max(0, log.stat().st_size - 65536))
                    for line in stream:
                        if b"operation=inference.queue.getStatus" in line:
                            ts = datetime.fromisoformat(line.partition(b" ")[0].decode())
                            if ts.timestamp() >= start:
                                return True
            except (OSError, ValueError):
                continue
    return False


def process_family(parent):
    family = {parent}
    try:
        listing = subprocess.check_output(["ps", "-Ao", "pid=,ppid="], text=True, timeout=2)
        rows = [tuple(map(int, row.split())) for row in listing.splitlines() if row.strip()]
        for _ in range(5):
            family.update(pid for pid, ppid in rows if ppid in family)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return family


class PendingPrompts:
    def __init__(self, provider="qoder-cn", recover=None, queued=None, stamp=None):
        self.requests = {}
        self.provider = provider
        self.recover = recover
        self.queued = queued
        self.stamp = stamp
        # Only the Qoder session owns a gift state; another provider never writes it.
        self.gift = provider == "qoder-cn"

    def client(self, msg, now):
        """Register an incoming prompt. Returns (events, forward)."""
        events = []
        method = msg.get("method")
        session = (msg.get("params") or {}).get("sessionId")
        if method == "session/prompt" and session and "id" in msg:
            refusal = self.refusal(msg["id"])
            if refusal is not None:
                # The request is refused, the requests already in flight stay.
                events.append(refusal)
                return events, False
            self.requests[msg["id"]] = {"session": session, "start": now, "wall": time.time(), "text": False, "reported": False}
        elif method == "session/cancel":
            for item in self.requests.values():
                if item["session"] == session:
                    item["reported"] = True
        return events, True

    def refusal(self, request_id):
        """Read the gift state again for every new prompt of a running session."""
        if not self.gift or not gift_credits.is_retired():
            return None
        message = ("Qoder 赠额余额已耗尽并永久退役，本会话不再接受新请求；"
                   "在途请求继续完成，不会自动充值、购买或换号续用。")
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32002, "message": message}}

    def gift_notice(self, action=None):
        if gift_credits.is_retired():
            return "Qoder 赠额余额已耗尽（全部已授权槽用尽），赠额路径已永久退役。"
        remaining = len(gift_credits.available_slots())
        text = ("Qoder 当前槽赠额余额已耗尽；其余已授权槽仍保留候选（%d 个），"
                "不会切到未授权或已耗尽的槽。" % remaining)
        if action:
            text += "切换结果：" + action + "。"
        return text

    def tick(self, now):
        output = []
        for item in self.requests.values():
            if self.provider == "qoder-cn" and not item["text"] and not item["reported"] and now - item["start"] >= 30:
                item["reported"] = True
                waiting = "Qoder 已等待 30 秒，尚未返回正文。"
                if len(self.requests) == 1 and self.queued and self.queued(item["wall"]):
                    waiting = "Qoder 服务端正在排队，尚未开始返回模型正文。"
                output.append(notice(item["session"], waiting + "请求仍在进行，可以取消。\n"))
        return output

    def server(self, msg):
        if msg.get("method") == "session/update":
            params = msg.get("params") or {}
            update = params.get("update") or {}
            if update.get("sessionUpdate") == "agent_message_chunk" and (update.get("content") or {}).get("text"):
                for item in self.requests.values():
                    if item["session"] == params.get("sessionId"):
                        item["text"] = True
        if "method" in msg or "id" not in msg:
            return [msg]
        item = self.requests.pop(msg["id"], None)
        if item is None:
            return [msg]
        if "error" in msg:
            error = json.dumps(msg["error"], ensure_ascii=False).lower()
            if self.gift:
                outcome = gift_credits.observe(error, "acp", self.stamp)
                if outcome.get("action") == "slot-exhausted":
                    action = ""
                    if not gift_credits.is_retired() and self.recover:
                        action = self.recover(error)
                    return [notice(item["session"], self.gift_notice(action)), msg]
            if self.provider == "qoder-cn" and ("resource_limit" in error or "isqueued" in error):
                return [notice(item["session"], "Qoder 服务报告资源排队。请按服务端等待时间处理。"), msg]
            classify = codebuddy_recovery if self.provider == "codebuddy" else recovery
            if self.recover and classify(error) == "account-quota":
                action = self.recover(error)
                return [notice(item["session"], "登记账号额度已耗尽。rsw 处理结果为 " + action + "。本次任务没有自动重发。"), msg]
            return [msg]
        if self.provider == "qoder-cn" and not item["text"] and (msg.get("result") or {}).get("stopReason") == "end_turn":
            message = "Qoder 回合返回空正文，未确认交付。请检查服务端状态或模型。"
            return [notice(item["session"], message),
                    {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": message}}]
        return [msg]


def emit(msg):
    sys.stdout.buffer.write(json.dumps(msg, ensure_ascii=False).encode() + b"\n")
    sys.stdout.buffer.flush()


def session_command(agent, argv, catalog, retired=None, enabled=None):
    """Use a catalog default only when no model is explicit and the gift path allows it.

    The catalogued default is a gift model, so it is only pinned while the user
    authorized the gift path and it has not been retired. An explicit model in
    the original command is always kept.
    """
    provider = catalog.providers[catalog.families[agent]]
    default = provider.get("sessionDefault")
    if not default or any(arg in ("-m", "--model") or arg.startswith("--model=") for arg in argv):
        return argv
    if retired is None:
        retired = gift_credits.is_retired()
    if retired:
        return argv
    if enabled is None:
        enabled = gift_credits.is_enabled()
    if not enabled:
        return argv
    return [*argv, "--model", catalog.models[default]["cliName"]]


def gift_launch_stamp(provider):
    """The account fingerprint behind the effective slot, used for gift attribution.

    The gift path follows the account, not the slot name, so a slot that was
    rebound to another account never inherits the authorization of the session.
    The name-only stamp of the account helper stays reserved for the legacy rsw
    recovery path.
    """
    if provider != "qoder-cn":
        return None
    return gift_credits.current_slot_fingerprint()


def limit_handler(provider, account, message):
    """Switch to another account only while the gift path still allows it.

    Once every authorized gift slot is spent the path is retired for good, so
    no further switch is attempted and no account is used to continue.
    """
    if provider == "qoder-cn" and gift_credits.is_retired():
        return "gift-retired"
    if not account.get("effective"):
        return "no-active-account"
    # The CodeBuddy launch stamp follows the account, so a rebound slot is stale.
    mark = account.get("identity") if provider == "codebuddy" else account.get("stamp")
    if not mark:
        return "no-active-account"
    return account_action(provider, ["--apply", "--stamp", mark], message).get("action", "unavailable")


def main(argv):
    if len(argv) < 3 or argv[0] not in ("codebuddy", "qoder-cn") or argv[1] != "--":
        raise SystemExit("usage: qoder_acp.py {qoder-cn,codebuddy} -- <original command> [args...]")
    from dispatch_catalog import CATALOG
    provider = argv[0]
    if provider == "qoder-cn" and gift_credits.is_retired():
        # A retired gift path never starts a session, so no request can be sent.
        sys.stderr.write("Qoder 赠额已耗尽并永久退役，不再启动 Qoder ACP 会话。\n")
        return 3
    cmd = session_command(provider, argv[2:], CATALOG)
    account = account_action(provider, ["--status"])
    def handle_limit(message):
        return limit_handler(provider, account, message)
    child = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    log_root = Path.home() / ".qoder-cn/logs/runs"
    gift_stamp = gift_launch_stamp(provider)
    state = PendingPrompts(provider, handle_limit,
                           lambda start: queued_since(log_root, process_family(child.pid), start),
                           gift_stamp)
    with selectors.DefaultSelector() as sel:
        sel.register(sys.stdin.buffer, selectors.EVENT_READ, "client")
        sel.register(child.stdout, selectors.EVENT_READ, "server")
        buffers = {"client": bytearray(), "server": bytearray()}
        try:
            while True:
                for key, _ in sel.select(timeout=1):
                    side = key.data
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        if side == "server":
                            return child.wait()
                        sel.unregister(key.fileobj)
                        child.stdin.close()
                        continue
                    buf = buffers[side]
                    buf.extend(chunk)
                    while b"\n" in buf:
                        line, _, rest = buf.partition(b"\n")
                        buf[:] = rest
                        if not line.strip():
                            continue
                        msg = json.loads(line)
                        if side == "client":
                            events, forward = state.client(msg, time.monotonic())
                            for event in events:
                                emit(event)
                            if not forward:
                                # Refused before the request reached the provider.
                                continue
                            child.stdin.write(line + b"\n")
                            child.stdin.flush()
                        else:
                            for event in state.server(msg):
                                emit(event)
                for event in state.tick(time.monotonic()):
                    emit(event)
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
