"""Bounded noninteractive CLI calls. Only synthetic probe output is parsed."""
from decimal import Decimal
import json
import os
import selectors
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager


@contextmanager
def process(argv, cwd, stderr=subprocess.DEVNULL):
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=stderr, start_new_session=True, bufsize=0)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()
        proc.stdin.close()
        proc.stdout.close()


def qoder_models(cli):
    with tempfile.TemporaryDirectory(prefix="rift-catalog-") as cwd, \
            process([cli, "--acp"], cwd) as proc, selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        pending = bytearray()

        def request(number, method, params):
            payload = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
            proc.stdin.write((json.dumps(payload) + "\n").encode())
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if b"\n" not in pending:
                    if not selector.select(max(0, deadline - time.monotonic())):
                        break
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        raise ValueError("Qoder ACP closed before answering")
                    pending.extend(chunk)
                    if len(pending) > 2**21:
                        raise ValueError("Oversized ACP response")
                    continue
                line, _, tail = pending.partition(b"\n")
                pending[:] = tail
                msg = json.loads(line)
                if msg.get("id") == number:
                    if "error" in msg or not isinstance(msg.get("result"), dict):
                        raise ValueError("Qoder rejected " + method)
                    return msg["result"]
            raise TimeoutError("No response to " + method)

        request(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        session = request(2, "session/new", {"cwd": cwd, "mcpServers": []})
        rows = (session.get("models") or {}).get("availableModels")
        if not isinstance(rows, list):
            raise ValueError("Qoder did not provide a model catalog")
        return rows


def paseo_models(provider):
    output = subprocess.run(["paseo", "provider", "models", provider, "--json"],
                            capture_output=True, timeout=15, check=True)
    rows = json.loads(output.stdout)
    if not isinstance(rows, list):
        raise ValueError("Paseo did not provide a model catalog")
    return rows


class ProbeFailure(ValueError):
    def __init__(self, diagnostic):
        super().__init__("provider probe failed")
        self.diagnostic = diagnostic


def decode_answer(rc, stdout, stderr):
    if rc or not stdout.strip():
        raise ProbeFailure((stderr or stdout)[:16384].decode(errors="replace"))
    try:
        result = json.loads(stdout, parse_float=Decimal)
    except ValueError:
        raise ProbeFailure((stderr or stdout)[:16384].decode(errors="replace")) from None
    return result


def answer(config, model, nonce):
    if config["adapter"] == "qoder-acp":
        argv = [config["cli"], "-p", "--no-session-persistence", "--max-model-request-retries", "0",
                "-m", model, "--tools", "", "-o", "json"]
    elif config["adapter"] == "codebuddy":
        argv = [config["cli"], "-p", "--model", model, "--tools", "", "--output-format", "json"]
    else:
        raise ValueError("unsupported probe adapter")
    argv.extend(["--", "Reply with exactly " + nonce])
    with tempfile.TemporaryDirectory(prefix="rift-answer-") as cwd, process(argv, cwd, subprocess.PIPE) as proc:
        raw, error = proc.communicate(timeout=45)
        return decode_answer(proc.returncode, raw, error)
