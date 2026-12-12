"""Resolve a visible child specification from workspace policy and local Paseo catalogs."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

CATALOG = json.loads((Path(__file__).resolve().parents[1]/"model-catalog.json").read_bytes())
WB_MODELS = CATALOG["wbCodex"]
TASK_TIER = CATALOG["personalEntry"]
TASKS = ("script", *TASK_TIER)
PERSONAL_MODELS = {int(key): value for key, value in CATALOG["personalTiers"].items()}
MODE_OPTIONS = {
    "codex": (("Auto-review", "auto-review"), ("Default Permissions", "auto")),
    "codebuddy-code": (("Auto", "auto"), ("Accept Edits", "acceptEdits"), ("Always Ask", "default")),
    "qoderclicn": (("Auto", "auto"), ("Accept Edits", "acceptEdits"), ("Default", "default")),
    "minimax-code": (("Default", "default"),),
}


def no_workspace_policy(cwd, policy):
    home = Path.home() / "wb"
    target = Path(os.path.abspath(os.path.expanduser(cwd)))
    return not policy.get("rule") and any(
        path == root or root in path.parents
        for path, root in ((target, home), (target.resolve(), home.resolve()))
    )


def json_command(args):
    proc = subprocess.run(args, capture_output=True, timeout=30, check=True)
    return json.loads(proc.stdout)


def candidates(policy, task, tier):
    if policy.get("rule"):
        if (policy.get("rule") != "wb-free-pool-only" or
                "codex" not in (policy.get("allow") or {}).get("upstreams", []) or
                (policy.get("fallback") or {}).get("upstream") != "codex" or tier):
            return [], None
        return ["codex/" + WB_MODELS[task]], None
    rank = tier or TASK_TIER[task]
    options = list(PERSONAL_MODELS[rank])
    if rank == 2 and task == "algorithm":
        options = [options[1], options[2], options[0]]
    if rank == 3 and task == "mixed":
        options.reverse()
    return options, rank


def prepare(specs, providers, models, effort, explicit_effort=False, inspect_only=False):
    skipped = []
    for spec in specs:
        provider, model = spec.split("/", 1)
        variants = [provider, "codebuddy-local"] if provider == "codebuddy-code" else [provider]
        for host in variants:
            info = providers.get(host, {})
            if info.get("status") != "available":
                continue
            actual = next((row for row in models(host) if row.get("id") == model), None)
            if actual is None:
                skipped.append([host, model, "model-not-listed"])
                continue
            settings = {}
            levels = actual.get("thinkingOptionIds") or []
            if effort in levels:
                settings["thinkingOptionId"] = effort
            elif explicit_effort:
                skipped.append([host, model, "thinking-not-supported"])
                continue
            elif levels:
                default = actual.get("defaultThinkingOptionId")
                if default in levels:
                    settings["thinkingOptionId"] = default
            if provider != "pi":
                available = {s.strip() for s in (info.get("modes") or "").split(",")}
                choices = MODE_OPTIONS[provider]
                if inspect_only and provider in ("codebuddy-code", "minimax-code"):
                    choices = (("Plan", "plan"),) + tuple(pair for pair in choices if pair[1] != "acceptEdits")
                mode = next((mid for label, mid in choices if label in available), None)
                if mode is None:
                    skipped.append([host, model, "compatible-mode-not-listed"])
                    continue
                settings["modeId"] = mode
            return {"action":"create-child", "provider":host + "/" + model, "settings":settings,
                    "background":False, "notifyOnFinish":True, "skipped":skipped}
    return {"action":"unavailable", "skipped":skipped}


def resolve(policy, task, providers, models, *, tier=None, thinking=None, only=None):
    if task == "script":
        return {"action":"run-script"}
    specs, rank = candidates(policy, task, tier)
    if not specs:
        return {"action":"blocked", "reason":"policy-or-tier-not-supported"}
    if only:
        if policy.get("rule"):
            approved = {"gpt-6-luna","gpt-6.1-terra","gpt-6.1-sol","gpt-6.2-sol"}
            specs = [only] if only.startswith("codex/") and only[6:] in approved else []
        else:
            rank = next((n for n, rows in PERSONAL_MODELS.items() if only in rows and (tier is None or tier == n)),None)
            specs = [only] if rank else []
    effort = thinking or ("high" if task == "complex" else "medium")
    out = prepare(specs, providers, models, effort, thinking is not None, task == "read")
    out.update(scope="workspace" if policy.get("rule") else "personal", tier=rank)
    return out


def child_state(decision, row, parent=None):
    if parent and parent != row.get("ParentAgentId"):
        return {"action":"wrong-owner"}
    pending = row.get("PendingPermissions")
    if not isinstance(pending, list):
        return {"action":"unknown-permission-state"}
    if pending:
        requests = [{key: item[key] for key in ("id", "tool") if key in item}
                    for item in pending if isinstance(item,dict)]
        return {"action":"permission-pending","count":len(pending),"requests":requests}
    provider, model = decision["provider"].split("/", 1)
    settings = decision["settings"]
    expected = {"Provider":provider,"Model":model}
    if settings.get("modeId"):
        expected["Mode"] = settings["modeId"]
    if settings.get("thinkingOptionId"):
        expected["Thinking"] = settings["thinkingOptionId"]
    mismatch = [key for key, value in expected.items() if row.get(key) != value]
    if mismatch:
        return {"action":"settings-mismatch","fields":mismatch}
    return {"action":row.get("Status") or "unknown"}


def check_child(argv):
    ap = argparse.ArgumentParser(description="Observe an existing child; never approve a tool action.")
    ap.add_argument("--id", required=True)
    ap.add_argument("--decision", required=True, type=Path)
    ap.add_argument("--parent", default=os.environ.get("PASEO_AGENT_ID"))
    ap.add_argument("--wait", default=0, type=int, choices=range(0,3601), metavar="SECONDS")
    args = ap.parse_args(argv)
    plan = json.loads(args.decision.read_bytes())
    deadline = time.monotonic() + args.wait
    while True:
        row = json_command(["paseo","inspect",args.id,"--json"])
        status = child_state(plan, row, args.parent)
        remaining = deadline - time.monotonic()
        if status["action"] not in ("running","initializing","starting") or remaining <= 0:
            return status
        time.sleep(min(10,remaining))


def route(argv, free_probe):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cwd", required=True, help="Target task directory used for wallet authorization")
    ap.add_argument("--task", required=True, choices=TASKS)
    ap.add_argument("--tier", type=int, choices=PERSONAL_MODELS)
    ap.add_argument("--pool", choices=("auto","free","paid"), default="auto")
    ap.add_argument("--model", help="Exact permitted provider/model. For personal paid models specify its tier.")
    ap.add_argument("--thinking", choices=("low","medium","high","xhigh","max"))
    args = ap.parse_args(argv)
    if args.task == "script":
        return {"action":"run-script"}
    policy_script = Path(__file__).with_name("local-policy.py")
    policy = json_command([sys.executable,str(policy_script),"--cwd",args.cwd])
    if no_workspace_policy(args.cwd, policy) or (policy.get("rule") and policy["rule"] != "wb-free-pool-only"):
        return {"action":"blocked","reason":"workspace-policy-unresolved"}
    if args.tier and policy.get("rule"):
        return {"action":"blocked","reason":"personal-tier-in-workspace"}
    providers = {r["provider"]:r for r in json_command(["paseo","provider","ls","--json"])}
    cache = {}
    def models(prv):
        if prv not in cache:
            try:
                rows = json_command(["paseo","provider","models",prv,"--json"])
            except (subprocess.SubprocessError, OSError, ValueError):
                rows = []
            if not isinstance(rows,list):
                raise ValueError("unrecognized model catalog")
            if prv == "pi":
                from urllib.parse import urlsplit
                cfg = Path(os.environ.get("PI_CODING_AGENT_DIR", Path.home()/".pi/agent"))/"models.json"
                step = json.loads(cfg.read_bytes()).get("providers",{}).get("stepfun",{})
                if "step_plan" not in urlsplit(step.get("baseUrl","")).path.split("/"):
                    rows = []
            cache[prv] = rows
        return cache[prv]
    explicit = args.model
    allowed_free = not policy.get("rule") or (policy.get("allow") or {}).get("freePool") is True
    if args.pool == "free" and args.tier:
        return {"action":"blocked","reason":"free-and-paid-tier-conflict"}
    if allowed_free and args.pool != "paid" and not args.tier:
        cat = json.loads((Path(__file__).resolve().parents[1]/"model-catalog.json").read_bytes())
        for candidate in cat["freePool"]["runtimeCandidates"]:
            prv = candidate["provider"]
            if explicit and not explicit.startswith(prv + "/"):
                continue
            if args.pool == "auto" and args.task in ("algorithm","complex") and prv == "codebuddy-code":
                continue
            mids = cat["whitelist"].get(prv,[])
            if prv == "codebuddy-code":
                mids = ["hy4flash-free"] if "hy4flash-free" in mids else []
            else:
                from dispatch_control import QODER_PREFERRED_MODEL, free_models
                if providers.get(prv, {}).get("status") != "available":
                    continue
                live = [{"modelId":r["id"],"name":r["id"],"description":r.get("description")} for r in models(prv)]
                free_ids = {r["modelId"] for r in free_models(live)}
                mids = sorted((mid for mid in mids if mid in free_ids),key=lambda mid:mid!=QODER_PREFERRED_MODEL)
            if explicit:
                mids = [mid for mid in mids if prv+"/"+mid == explicit]
            possible = [prv + "/" + mid for mid in mids]
            # Check installed model and permission mode before spending a probe.
            plan = prepare(possible, providers, models, args.thinking or "medium", bool(args.thinking), args.task == "read")
            if plan["action"] == "create-child":
                mid = plan["provider"].split("/",1)[1]
                receipt = free_probe(candidate["agent"],mid)
                if receipt.get("eligible") and receipt.get("model") == mid:
                    plan.update(scope="workspace" if policy.get("rule") else "personal", tier=0)
                    return plan
    if args.pool == "free":
        return {"action":"unavailable","reason":"no-eligible-free-model"}
    return resolve(policy, args.task, providers, models, tier=args.tier, thinking=args.thinking, only=explicit)
