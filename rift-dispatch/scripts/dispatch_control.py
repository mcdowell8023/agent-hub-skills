"""Shared dispatch decisions for visible Paseo agents and free-pool admission."""
import argparse
import json
import re
import secrets
import subprocess
import sys
from pathlib import Path

from billing import classify
from dispatch_probes import answer, qoder_models

EFFORT = {"read": "low", "verification": "medium", "development": "medium", "complex": "high"}
RATE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*[x×]\s*credits?\b", re.I)


def options(relation, task, thinking):
    settings = {"thinkingOptionId": thinking or EFFORT[task]}
    return {"notifyOnFinish": relation == "child", "settings": settings}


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
        candidate = candidates[0]
        model_id, cli_model = candidate["modelId"], candidate["name"]
    else:
        model_id = cli_model = "hy4flash-free"
        if requested and requested != model_id:
            return {"eligible": False, "reason": "not-a-free-candidate"}
    nonce = "RIFT_" + secrets.token_hex(5)
    ok = probe_result(answer(provider, cli_model, nonce), provider, nonce)
    return {"eligible": ok, "model": model_id, "reason": "verified-zero" if ok else "answer-or-billing-unverified"}


def main():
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
    args = parser.parse_args()
    if args.action == "plan":
        result = options(args.relation, args.task, args.thinking)
    elif args.action == "classify-error":
        result = {"action": recovery(sys.stdin.read(65536))}
    else:
        catalog = Path(__file__).resolve().parents[1] / "model-catalog.json"
        candidates = json.loads(catalog.read_text())["freePool"]["runtimeCandidates"]
        checks = {}
        result = {"eligible": False, "reason": "no-eligible-candidate"}
        for candidate in candidates:
            agent = candidate["agent"]
            if args.provider and agent != args.provider:
                continue
            try:
                attempt = pool(agent, args.model)
            except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired) as exc:
                attempt = {"eligible": False, "reason": type(exc).__name__}
            checks[agent] = attempt
            if attempt["eligible"] or args.provider:
                result = dict(attempt, provider=candidate["provider"])
                break
        result["checks"] = checks
    print(json.dumps(result))
    return 2 if result.get("eligible") is False else 0


if __name__ == "__main__":
    sys.exit(main())
