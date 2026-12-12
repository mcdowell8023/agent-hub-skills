"""Shared dispatch decisions for visible Paseo agents and free-pool admission."""
import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from uuid import UUID
import time
import tempfile
from datetime import datetime
from pathlib import Path

from billing import classify
from dispatch_probes import answer, qoder_models, ProbeFailure

EFFORT = {"read": "low", "verification": "medium", "development": "medium", "complex": "high"}
RATE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*[x×]\s*credits?\b", re.I)
QODER_PREFERRED_MODEL = "gfmodel"


def options(relation, task, thinking):
    settings = {"thinkingOptionId": thinking or EFFORT[task]}
    return {"notifyOnFinish": relation == "child", "settings": settings}


def follow_existing(root, caller, target, remote):
    if remote or not caller or caller == target:
        return False
    try:
        if str(UUID(target)) != target or str(UUID(caller)) != caller:
            return False
        files = list((root/"agents").glob("*/" + target + ".json"))
        if len(files) != 1:
            return False
        obj = json.loads(files[0].read_bytes())
        if obj.get("id") != target or obj.get("labels", {}).get("paseo.parent-agent-id") != caller:
            return False
        active = root/"finish-subscriptions.json"
        watches = json.loads(active.read_bytes()) if active.exists() else []
        return not any({row.get("callerAgentId"),row.get("childAgentId")} == {caller,target} for row in watches)
    except (ValueError, OSError, TypeError, AttributeError):
        return False


def free_models(rows):
    result = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("modelId") or not row.get("name"):
            continue
        rates = RATE.findall(row.get("description") or "")
        if len(rates) == 1 and classify(rates[0])[0] == "free":
            result.append(row)
    return result


def probe_result(data, provider, nonce):
    events = data if isinstance(data, list) else [data]
    if isinstance(data, list):
        data = next((e for e in reversed(data) if isinstance(e, dict) and e.get("type") == "result"), {})
    if not isinstance(data, dict) or data.get("is_error") or data.get("subtype") not in (None, "success"):
        return False
    if str(data.get("result") or "").strip() != nonce:
        return False
    if provider == "qoder-cn":
        return classify(data.get("total_credits"))[0] == "free"
    credits = []
    for event in events:
        if not isinstance(event, dict):
            continue
        for obj in (event, event.get("message"), event.get("providerData")):
            usage = obj.get("rawUsage") if isinstance(obj, dict) else None
            if isinstance(usage, dict) and "credit" in usage:
                credits.append(usage["credit"])
    return bool(credits) and all(classify(v)[0] == "free" for v in credits)


def recovery(message):
    if re.search(r"RESOURCE_LIMIT|isQueued|retryAfterSeconds", message, re.I):
        return "backoff"
    if not re.search(r"\b429\b|rate[_ -]?limit|quota[_ -]?(?:exceeded|exhausted)|额度耗尽", message, re.I):
        return "diagnose"
    if re.search(r"retry[-_ ]after|organization|workspace|service[- ]wide|per[- ]ip|concurren|并发|组织|全局|服务限流", message, re.I):
        return "backoff"
    if re.search(r"(?:account|user|个人|账号).{0,24}(?:quota|额度).{0,16}(?:exceed|exhaust|limit|用尽|耗尽)", message, re.I):
        return "account-quota"
    return "backoff"


def pool(provider, requested=None):
    if provider == "qoder-cn":
        catalog = qoder_models()
        candidates = free_models(catalog)
        if requested:
            candidates = [m for m in candidates if requested in (m["modelId"], m["name"])]
        if not candidates:
            return {"eligible": False, "reason": "no-zero-rate-model", "catalog_count": len(catalog)}
        candidate = next((model for model in candidates if model["modelId"] == QODER_PREFERRED_MODEL), candidates[0])
        model_id, cli_model = candidate["modelId"], candidate["name"]
    else:
        model_id = cli_model = "hy4flash-free"
        if requested and requested != model_id:
            return {"eligible": False, "reason": "not-a-free-candidate"}
    nonce = "RIFT_" + secrets.token_hex(5)
    ok = probe_result(answer(provider, cli_model, nonce), provider, nonce)
    return {"eligible": ok, "model": model_id, "reason": "verified-zero" if ok else "answer-or-billing-unverified"}


def account_action(agent, args, diagnostic=""):
    helper = Path(__file__).with_name("dispatch_accounts.py")
    try:
        proc = subprocess.run([sys.executable, str(helper), "--agent", agent, *args],
                              input=diagnostic, capture_output=True, text=True, timeout=25)
        return json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def cached_check(root, agent, model, stamp, check, now=None):
    if not stamp:
        return check()
    key = hashlib.sha256(json.dumps([agent, model, stamp]).encode()).hexdigest()
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = root / (key + ".json")
    with (root / (key + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        clock = time.time() if now is None else now
        try:
            entry = json.loads(path.read_text())
            if entry["created"] <= clock < entry["until"]:
                return dict(entry["result"], cached=True)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        result = check()
        until = clock + (300 if result.get("eligible") else 60)
        if result.get("provider_reset"):
            try:
                value = result["provider_reset"]
                date, offset = value.split(" UTC")
                timezone = ("+" if int(offset) >= 0 else "-") + f"{abs(int(offset)):02d}:00"
                until = max(until, min(datetime.fromisoformat(date + timezone).timestamp(), clock + 7*86400))
            except (ValueError, TypeError):
                pass
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as out:
            json.dump({"created":clock,"until":until,"result":result},out)
        os.replace(out.name,path)
        return result


def check_candidate(agent, model, account):
    try:
        return pool(agent, model)
    except ProbeFailure as exc:
        attempt = {"eligible":False, "reason":recovery(exc.diagnostic)}
        if attempt["reason"] == "account-quota" and account.get("effective"):
            effect = account_action(agent, ["--apply", "--stamp", account["stamp"]], exc.diagnostic)
            attempt["account_action"] = effect.get("action", "unavailable")
        reset = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC[+-]\d{1,2})", exc.diagnostic)
        if reset:
            attempt["provider_reset"] = reset[1]
        return attempt
    except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired) as exc:
        return {"eligible":False, "reason":type(exc).__name__}


def main():
    if sys.argv[1:2] in (["route"], ["check-child"]):
        from workflow_route import route, check_child
        try:
            result = route(sys.argv[2:], verified_candidate) if sys.argv[1] == "route" else check_child(sys.argv[2:])
        except (subprocess.SubprocessError, OSError, KeyError, ValueError, TypeError) as exc:
            result = {"action":"unavailable","reason":type(exc).__name__}
        print(json.dumps(result))
        return 0 if result["action"] in ("create-child","native-subagent","run-script","idle","running","finished") else 2
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--relation", required=True, choices=("child", "peer", "report"))
    plan.add_argument("--task", required=True, choices=EFFORT)
    plan.add_argument("--thinking", choices=("low", "medium", "high", "xhigh", "max"))
    free = sub.add_parser("free-pool")
    free.add_argument("--provider", choices=("codebuddy", "qoder-cn"))
    free.add_argument("--model")
    sub.add_parser("classify-error", help="Read a provider diagnostic from stdin")
    existing = sub.add_parser("existing", help="Prepare completion subscriptions for a follow-up")
    existing.add_argument("--target", required=True)
    existing.add_argument("--remote", action="store_true")
    args = parser.parse_args()
    if args.action == "plan":
        result = options(args.relation, args.task, args.thinking)
    elif args.action == "classify-error":
        result = {"action": recovery(sys.stdin.read(65536))}
    elif args.action == "existing":
        root = Path(os.environ.get("PASEO_HOME", str(Path.home()/".paseo")))
        result = {"agentId":args.target,"notifyOnFinish":follow_existing(root,os.getenv("PASEO_AGENT_ID"),args.target,args.remote)}
    else:
        catalog = Path(__file__).resolve().parents[1] / "model-catalog.json"
        candidates = json.loads(catalog.read_text())["freePool"]["runtimeCandidates"]
        checks = {}
        result = {"eligible": False, "reason": "no-eligible-candidate"}
        for candidate in candidates:
            agent = candidate["agent"]
            if args.provider and agent != args.provider:
                continue
            attempt = verified_candidate(agent, args.model)
            checks[agent] = attempt
            if attempt["eligible"] or args.provider:
                result = dict(attempt, provider=candidate["provider"])
                break
        result["checks"] = checks
    print(json.dumps(result))
    return 2 if result.get("eligible") is False else 0


def verified_candidate(agent, model):
    account = account_action(agent, ["--status"])
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home()/".local/state"))/"rift-dispatch"/"probes"
    tag = account.get("stamp") if account.get("effective") else None
    # Use one receipt for the same CodeBuddy model regardless of how it was requested.
    key = None if agent == "codebuddy" and model == "hy4flash-free" else model
    return cached_check(root, agent, key, tag, lambda: check_candidate(agent, model, account))


if __name__ == "__main__":
    sys.exit(main())
