"""Choose a native development subagent or an independent, visible Paseo session."""
import argparse
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit

CATALOG = json.loads((Path(__file__).resolve().parents[1]/"model-catalog.json").read_bytes())
WB_MODELS = CATALOG["wbCodex"]
TASK_TIER = CATALOG["personalEntry"]
TASKS = ("script", *TASK_TIER)
PERSONAL_MODELS = {int(key): value for key, value in CATALOG["personalTiers"].items()}
NATIVE_TASKS = {"routine", "fix", "development", "mixed", "algorithm", "complex"}
CODEX_MODELS = {*WB_MODELS.values(), "gpt-6.1-sol"}
CLAUDE_ALIASES = {"sonnet", "opus", "haiku"}
PROVIDER_FAMILIES = {"codex-compact-400k": "codex", "claude-code": "claude", "claude code": "claude"}
MODE_OPTIONS = {
    "codex": (("Full Access", "full-access"), ("Default Permissions", "auto")),
    "claude": (("Bypass", "bypassPermissions"), ("Bypass Permissions", "bypassPermissions"),
               ("Always Ask", "default"), ("Default", "default")),
    "codebuddy-code": (("Bypass Permissions", "bypassPermissions"), ("Full Access", "fullAccess"),
                       ("Always Ask", "default"), ("Default", "default")),
    "qoderclicn": (("Bypass Permissions", "yolo"), ("Default", "default")),
    "minimax-code": (("Default", "default"),),
}


def provider_family(name):
    if not name:
        return None
    name = name.strip().lower()
    return PROVIDER_FAMILIES.get(name, name)


def detect_parent():
    if agent_id := os.environ.get("PASEO_AGENT_ID"):
        try:
            row = json_command(["paseo", "inspect", agent_id, "--json"])
            return provider_family(row.get("Provider"))
        except (subprocess.SubprocessError, OSError, ValueError):
            return None
    codex = bool(os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID"))
    claude = os.environ.get("CLAUDECODE") == "1"
    if codex != claude:
        return "codex" if codex else "claude"
    return None


def native_codex_models():
    root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        rows = json.loads((root / "models_cache.json").read_bytes())["models"]
        return [{"id": row["slug"], "thinkingOptionIds": [level["effort"] for level in row["supported_reasoning_levels"]]}
                for row in rows]
    except (OSError, KeyError, TypeError, ValueError):
        return []


def native_decision(provider, model, effort):
    if provider == "codex":
        actual = next((row for row in native_codex_models() if row["id"] == model), None)
        if actual is None:
            return {"action": "unavailable", "reason": "native-model-not-listed"}
        if effort not in actual["thinkingOptionIds"]:
            return {"action": "unavailable", "reason": "native-thinking-not-supported"}
        tool = "spawn_agent"
        arguments = {"model": model, "reasoning_effort": effort, "fork_turns": "none"}
    else:
        if model not in CLAUDE_ALIASES:
            return {"action": "blocked", "reason": "native-claude-requires-supported-model-alias"}
        tool = "Agent"
        arguments = {"subagent_type": "general-purpose", "model": model, "effort": effort}
    return {"action": "native-subagent", "tool": tool, "provider": provider + "/" + model,
            "permission": "inherit", "arguments": arguments}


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


def paid_candidates(policy, task, tier, only, authorize_provider):
    """Return an authorization decision before touching any model inventory."""
    scope = "workspace" if policy.get("rule") else "personal"
    provider, _, model = (only or "").partition("/")
    if only is not None and (not provider or not model):
        return {"action": "blocked", "reason": "model-requires-provider-and-id"}
    family = provider_family(provider)
    if provider in {"claude-code", "claude code"}:
        only = "claude/" + model
    if authorize_provider and (only is None or family != authorize_provider):
        return {"action": "blocked", "reason": "authorization-requires-matching-model"}
    if scope == "workspace":
        if policy.get("rule") != "wb-free-pool-only" or tier is not None:
            return {"action": "blocked", "reason": "policy-or-tier-not-supported"}
        fallback = (policy.get("fallback") or {}).get("upstream")
        family = family if only else fallback
        if family not in (policy.get("allow") or {}).get("upstreams", []):
            return {"action": "blocked", "reason": "workspace-upstream-not-authorized"}
        if only is None and fallback == "codex":
            only = "codex/" + WB_MODELS[task]
        if not only or family not in {"codex", "claude"}:
            return {"action": "blocked", "reason": "workspace-model-not-authorized"}
        if family == "codex" and only.split("/", 1)[1] not in CODEX_MODELS:
            return {"action": "blocked", "reason": "workspace-model-not-authorized"}
        return {"specs": [only], "tier": None, "scope": scope}
    if family in {"codex", "claude"}:
        if authorize_provider != family:
            return {"action": "blocked", "reason": "personal-upstream-requires-explicit-authorization"}
        if tier is not None and (tier != 4 or task != "review"):
            return {"action": "blocked", "reason": "model-not-authorized-for-tier"}
        return {"specs": [only], "tier": tier, "scope": scope}

    rank = tier or TASK_TIER[task]
    if rank == 4 and task != "review":
        return {"action": "blocked", "reason": "tier-4-requires-independent-review"}
    # Tier four is an independent review stage. Its default reviewer uses a fixed plan model.
    model_tier = 3 if rank == 4 else rank
    if only:
        if only in CATALOG["personalOptional"] and task == "review":
            return {"action": "blocked", "reason": "review-requires-fixed-model"}
        pinned_tier = CATALOG["personalOptional"].get(only)
        if pinned_tier is None:
            pinned_tier = next((n for n, rows in PERSONAL_MODELS.items() if only in rows), None)
        if pinned_tier is None or (tier not in (None, 4) and tier != pinned_tier):
            return {"action": "blocked", "reason": "model-not-authorized-for-tier"}
        return {"specs": [only], "tier": 4 if tier == 4 else pinned_tier, "scope": scope}
    specs = list(PERSONAL_MODELS[model_tier])
    preferred = CATALOG["personalPreferred"].get(task)
    if preferred in specs:
        specs.remove(preferred)
        specs.insert(0, preferred)
    return {"specs": specs, "tier": rank, "scope": scope}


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
                choices = MODE_OPTIONS[provider_family(provider)]
                if inspect_only:
                    choices = (("Plan", "plan"), ("Plan Mode", "plan")) + choices
                mode = next((mid for label, mid in choices if label in available), None)
                if mode is None:
                    skipped.append([host, model, "compatible-mode-not-listed"])
                    continue
                settings["modeId"] = mode
            return {"action":"create-child", "provider":host + "/" + model, "settings":settings,
                    "background":False, "notifyOnFinish":True, "skipped":skipped}
    return {"action":"unavailable", "reason":"no-compatible-provider-model-or-mode", "skipped":skipped}


def review_constraints(decision, task):
    if task == "review" and decision.get("action") == "create-child":
        decision.update(independent=True, access="read-only", requiredInstructions=(
            "Independently review the frozen revision in this fresh session. "
            "Use read-only inspection and return findings to the parent. Do not edit the worktree."
        ))
    return decision


def resolve(policy, task, providers, models, *, tier=None, thinking=None, only=None,
            parent_provider=None, authorize_provider=None):
    if task == "script":
        return {"action":"run-script"}
    selection = paid_candidates(policy, task, tier, only, authorize_provider)
    if "action" in selection:
        return selection
    specs = selection["specs"]
    provider, model = specs[0].split("/", 1)
    family = provider_family(provider)
    effort = thinking or ("high" if task in {"complex", "review"} else "medium")
    native_eligible = task in NATIVE_TASKS and family in {"codex", "claude"}
    if native_eligible and not parent_provider:
        return {"action": "blocked", "reason": "parent-provider-unknown"}
    if native_eligible and provider_family(parent_provider) == family:
        result = native_decision(family, model, effort)
    else:
        catalog = providers() if callable(providers) else providers
        if native_eligible and provider_family(parent_provider) not in {"codex", "claude"} and parent_provider not in catalog:
            return {"action": "blocked", "reason": "parent-provider-unknown"}
        result = prepare(specs, catalog, models, effort, thinking is not None, task == "review")
    result.update(scope=selection["scope"], tier=selection["tier"])
    return review_constraints(result, task)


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
    if plan.get("action") == "native-subagent":
        return {"action":"blocked","reason":"observe-native-child-with-host-tool"}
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
    ap.add_argument("--tier", type=int, choices=range(1, 5))
    ap.add_argument("--pool", choices=("auto","free","paid"), default="auto")
    ap.add_argument("--model", help="Permitted provider/model. Claude native uses claude/haiku, claude/sonnet or claude/opus.")
    ap.add_argument("--parent-provider", help="Actual caller provider. Otherwise inspect the Paseo parent or native CLI markers.")
    ap.add_argument("--authorize-provider", choices=("codex", "claude"),
                    help="Explicit one-task personal authorization for the matching --model. Workspace policy still applies.")
    ap.add_argument("--thinking", choices=("low","medium","high","xhigh","max"))
    args = ap.parse_args(argv)
    if args.task == "script":
        return {"action":"run-script"}
    policy_script = Path(__file__).with_name("local-policy.py")
    try:
        policy = json_command([sys.executable, str(policy_script), "--cwd", args.cwd])
    except (subprocess.SubprocessError, OSError, ValueError):
        return {"action":"blocked","reason":"workspace-policy-unresolved"}
    if no_workspace_policy(args.cwd, policy) or (policy.get("rule") and policy["rule"] != "wb-free-pool-only"):
        return {"action":"blocked","reason":"workspace-policy-unresolved"}
    if args.tier and policy.get("rule"):
        return {"action":"blocked","reason":"personal-tier-in-workspace"}
    if args.authorize_provider and provider_family((args.model or "").partition("/")[0]) != args.authorize_provider:
        return {"action":"blocked","reason":"authorization-requires-matching-model"}
    @lru_cache(maxsize=1)
    def providers():
        try:
            return {r["provider"]: r for r in json_command(["paseo", "provider", "ls", "--json"])}
        except (subprocess.SubprocessError, OSError, ValueError):
            return {}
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
                cfg = Path(os.environ.get("PI_CODING_AGENT_DIR", Path.home()/".pi/agent"))/"models.json"
                try:
                    step = json.loads(cfg.read_bytes()).get("providers", {}).get("stepfun", {})
                    plan_path = urlsplit(step.get("baseUrl", "")).path.split("/")
                except (OSError, ValueError):
                    plan_path = []
                if "step_plan" not in plan_path:
                    rows = []
            cache[prv] = rows
        return cache[prv]
    explicit = args.model
    allowed_free = not policy.get("rule") or (policy.get("allow") or {}).get("freePool") is True
    if args.pool == "free" and args.tier:
        return {"action":"blocked","reason":"free-and-paid-tier-conflict"}
    if allowed_free and args.pool != "paid" and not args.tier:
        cat = CATALOG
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
                if providers().get(prv, {}).get("status") != "available":
                    continue
                live = [{"modelId":r["id"],"name":r["id"],"description":r.get("description")} for r in models(prv)]
                free_ids = {r["modelId"] for r in free_models(live)}
                mids = sorted((mid for mid in mids if mid in free_ids),key=lambda mid:mid!=QODER_PREFERRED_MODEL)
            if explicit:
                mids = [mid for mid in mids if prv+"/"+mid == explicit]
            possible = [prv + "/" + mid for mid in mids]
            # Check installed model and permission mode before spending a probe.
            if not possible:
                continue
            plan = prepare(possible, providers(), models, args.thinking or "medium", bool(args.thinking), args.task == "review")
            if plan["action"] == "create-child":
                mid = plan["provider"].split("/",1)[1]
                receipt = free_probe(candidate["agent"],mid)
                if receipt.get("eligible") and receipt.get("model") == mid:
                    plan.update(scope="workspace" if policy.get("rule") else "personal", tier=0)
                    return review_constraints(plan, args.task)
    if args.pool == "free":
        return {"action":"unavailable","reason":"no-eligible-free-model"}
    return resolve(policy, args.task, providers, models, tier=args.tier, thinking=args.thinking,
                   only=explicit, parent_provider=args.parent_provider or detect_parent(),
                   authorize_provider=args.authorize_provider)
