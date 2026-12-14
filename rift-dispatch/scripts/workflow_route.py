"""Choose a native development subagent or an independent, visible Paseo session."""
import argparse
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from dispatch_catalog import CATALOG
from dispatch_grants import codex_exhaustion, grant_details, permitted_wallets
from gift_credits import is_enabled as gift_active, is_retired as gift_retired

TASKS = ("script", *CATALOG.tasks)

# Only these bounded enums and non-negative integers may pass into the trace.
# Raw provider diagnostics and account identifiers never land in a decision record.
SAFE_ACCOUNT_ACTIONS = frozenset({
    "switched", "pending", "stale-account", "no-available-slot", "can-switch",
    "login-required", "rsw-unavailable", "unauthorized", "gift-slot-not-authorized",
})
SAFE_REASONS = frozenset({
    "receipt-missing", "non-zero-rate", "verified-zero", "diagnose", "backoff",
    "account-quota", "account-cooling", "model-queued", "probe-timeout", "no-zero-rate-model",
    "answer-model-or-billing-unverified", "no-eligible-candidate",
    "no-eligible-free-model", "unknown-free-model", "no-gift-model",
    "gift-slot-not-authorized", "gift-receipt-unverified", "gift-model-not-enabled", "gift-model-not-offered",
    "gift-catalog-unavailable", "unknown-gift-model", "qoder-gift-not-authorized",
    "qoder-gift-credits-exhausted", "gift-credits-are-not-a-paid-pool",
})


def safe_reason(value):
    """Short known reason codes only; reject raw diagnostics and non-strings."""
    return value if isinstance(value, str) and value in SAFE_REASONS else None


def safe_count(value, ceiling=None):
    """Non-negative ints only, optionally bounded; bool and junk are rejected."""
    if type(value) is not int or value < 0:
        return None
    return value if ceiling is None else min(value, ceiling)


def provider_family(name):
    return CATALOG.family(name) or (name or "").strip().lower() or None


def detect_parent():
    if agent_id := os.environ.get("PASEO_AGENT_ID"):
        try:
            row = json_command(["paseo", "inspect", agent_id, "--json"])
            return provider_family(row.get("Provider")) if isinstance(row, dict) else None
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


def native_decision(provider, key, effort):
    config = CATALOG.models[key]
    adapter = CATALOG.providers[provider]["native"]
    model = config.get("nativeId", config["id"])
    if adapter == "codex":
        actual = next((row for row in native_codex_models() if row["id"] == model), None)
        if actual is None:
            return {"action": "unavailable", "reason": "native-model-not-listed"}
        if effort not in actual["thinkingOptionIds"]:
            return {"action": "unavailable", "reason": "native-thinking-not-supported"}
        tool = "spawn_agent"
        arguments = {"model": model, "reasoning_effort": effort, "fork_turns": "none"}
    else:
        if not config.get("nativeId"):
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


def blocked(reason):
    return {"action": "blocked", "reason": reason}


def personal_candidates(task, tier, key, wallets=None, flex_fallback=False):
    rule = CATALOG.tasks[task]
    rank = tier or (CATALOG.rank.get(key) if key else None) or rule["personalTier"]
    if rank == 4 and task != "review":
        return blocked("tier-4-requires-independent-review")
    if key:
        if key not in CATALOG.rank or (tier not in (None, 4, CATALOG.rank[key])):
            return blocked("model-not-authorized-for-tier")
        if task == "review" and CATALOG.models[key].get("variableModel"):
            return blocked("review-requires-fixed-model")
        keys = [key]
    else:
        keys = list(CATALOG.tiers[min(rank, 3)])
        preferred = rule.get("preferred")
        if preferred in keys:
            keys.remove(preferred)
            keys.insert(0, preferred)
        # An unpinned default tier-1 request may try tier 2 only after every
        # tier-1 model is incompatible. An explicit tier/model/thinking never
        # reaches here, so a paid constraint is never relaxed silently.
        if flex_fallback and rank == 1:
            keys.extend(k for k in CATALOG.tiers[2] if k not in keys)
    if wallets is not None:
        if key is None and tier is None:
            for higher in range(rank + 1, 4):
                keys.extend(CATALOG.tiers[higher])
        keys = [k for k in keys if CATALOG.providers[CATALOG.models[k]["provider"]]["wallet"] in wallets]
        if not keys:
            return blocked("no-authorized-personal-model-for-tier")
    return {"specs": [CATALOG.spec(k) for k in keys], "tier": rank}


def paid_candidates(policy, task, tier, only, authorize_provider, *, work_item=None, cwd=None,
                    thinking=None):
    key = CATALOG.find(only)
    if only is not None and not key:
        return blocked("unknown-model")
    model = CATALOG.models.get(key, {})
    family = model.get("provider")
    if authorize_provider and family != authorize_provider:
        return blocked("authorization-requires-matching-model")
    if not policy.get("rule"):
        if model.get("usage") == "upstream":
            if authorize_provider != family:
                return blocked("personal-upstream-requires-explicit-authorization")
            if tier is not None and (tier != 4 or task != "review"):
                return blocked("model-not-authorized-for-tier")
            return {"specs": [CATALOG.spec(key)], "tier": tier, "scope": "personal"}
        flex = tier is None and key is None and thinking is None
        return dict(personal_candidates(task, tier, key, flex_fallback=flex), scope="personal")

    if policy["rule"] != "wb-free-pool-only":
        return blocked("workspace-policy-unresolved")
    default = provider_family((policy.get("fallback") or {}).get("upstream"))
    allowed = (policy.get("allow") or {}).get("upstreams", [])
    target = family if model.get("usage") == "upstream" else default
    if target not in allowed:
        return blocked("workspace-upstream-not-authorized")
    exhaustion = codex_exhaustion() if target == "codex" else None
    if exhaustion:
        if key and model.get("usage") == "upstream":
            return dict(blocked("requested-model-quota-exhausted"), scope="workspace",
                        model=CATALOG.spec(key), reset_at=exhaustion["reset_at"])
        wallets = permitted_wallets(work_item, cwd) if work_item and cwd else None
        details = grant_details(work_item, cwd) if wallets else None
        if not details or not (wallets := wallets.intersection(details["wallets"])):
            return dict(blocked("work-item-grant-required"), scope="workspace", reset_at=exhaustion["reset_at"])
        selected = personal_candidates(task, tier, key if model.get("usage") == "personal" else None, wallets)
        if "specs" in selected:
            selected.update(workItem=work_item, grant=details)
        return dict(selected, scope="workspace")

    if tier is not None or (only and model.get("usage") != "upstream"):
        return blocked("workspace-model-not-authorized")
    key = key or CATALOG.tasks[task]["workspaceModel"]
    if CATALOG.models[key]["provider"] != target:
        return blocked("workspace-model-not-authorized")
    return {"specs": [CATALOG.spec(key)], "tier": None, "scope": "workspace"}


def prepare(specs, providers, models, effort, explicit_effort=False, inspect_only=False,
            flex_thinking=False):
    skipped = []
    for spec in specs:
        provider, model = spec.split("/", 1)
        family = provider_family(provider)
        config = CATALOG.providers[family]
        variants = CATALOG.hosts(family) if provider == family else [provider]
        for host in variants:
            info = providers.get(host, {})
            if info.get("status") != "available":
                continue
            actual = next((row for row in models(host) if row.get("id") == model), None)
            if actual is None:
                skipped.append([host, model, "model-not-listed"])
                continue
            settings = {}
            source = "omitted"
            levels = actual.get("thinkingOptionIds") or []
            if effort in levels:
                settings["thinkingOptionId"] = effort
                source = "requested"
            elif explicit_effort and not flex_thinking:
                skipped.append([host, model, "thinking-not-supported"])
                continue
            elif levels:
                default = actual.get("defaultThinkingOptionId")
                if default in levels:
                    settings["thinkingOptionId"] = default
                    source = "model-default"
            if config["modes"]:
                available = {s.strip() for s in (info.get("modes") or "").split(",")}
                choices = list(config["modes"])
                if inspect_only:
                    choices = [("Plan", "plan"), ("Plan Mode", "plan")] + choices
                mode = next((mid for label, mid in choices if label in available), None)
                if mode is None:
                    skipped.append([host, model, "compatible-mode-not-listed"])
                    continue
                settings["modeId"] = mode
            plan = {"action":"create-child", "provider":host + "/" + model, "settings":settings,
                    "background":False, "notifyOnFinish":True, "skipped":skipped}
            if flex_thinking:
                plan["thinkingSource"] = source
            return plan
    return {"action":"unavailable", "reason":"no-compatible-provider-model-or-mode", "skipped":skipped}


def review_constraints(decision, task):
    if task == "review" and decision.get("action") == "create-child":
        decision.update(independent=True, access="read-only", requiredInstructions=(
            "Independently review the frozen revision in this fresh session. "
            "Use read-only inspection and return findings to the parent. Do not edit the worktree."
        ))
    return decision


def resolve(policy, task, providers, models, *, tier=None, thinking=None, only=None,
            parent_provider=None, authorize_provider=None, work_item=None, cwd=None):
    if task == "script":
        return {"action":"run-script"}
    selection = paid_candidates(policy, task, tier, only, authorize_provider, work_item=work_item,
                                cwd=cwd, thinking=thinking)
    if "action" in selection:
        return selection
    specs = selection["specs"]
    provider, model = specs[0].split("/", 1)
    family = provider_family(provider)
    effort = thinking or CATALOG.tasks[task]["thinking"]
    native_eligible = CATALOG.tasks[task]["nativeDevelopment"] and CATALOG.providers[family].get("native")
    if native_eligible and not parent_provider:
        return {"action": "blocked", "reason": "parent-provider-unknown"}
    if native_eligible and provider_family(parent_provider) == family:
        result = native_decision(family, CATALOG.find(specs[0]), effort)
    else:
        catalog = providers() if callable(providers) else providers
        if native_eligible and provider_family(parent_provider) not in {"codex", "claude"} and parent_provider not in catalog:
            return {"action": "blocked", "reason": "parent-provider-unknown"}
        result = prepare(specs, catalog, models, effort, thinking is not None, task == "review")
    result.update({k: v for k, v in selection.items() if k != "specs"})
    if isinstance(result.get("tier"), int) and result["tier"] != 4 and result.get("provider"):
        actual = CATALOG.find(result["provider"])
        actual_rank = CATALOG.rank.get(actual) if actual else None
        if actual_rank is not None and actual_rank != result["tier"]:
            reason = ("no-compatible-authorized-model-in-requested-tier" if result.get("grant")
                      else "no-compatible-model-in-requested-tier")
            result.update(tier=actual_rank, fallbackReason=reason)
    return review_constraints(result, task)


def child_state(decision, row, parent=None):
    if not isinstance(decision, dict):
        return {"action": "invalid-decision", "reason": "decision-not-an-object"}
    settings = decision.get("settings")
    if not isinstance(settings, dict):
        return {"action": "invalid-decision", "reason": "decision-missing-settings"}
    provider = decision.get("provider")
    if not isinstance(provider, str) or "/" not in provider:
        return {"action": "invalid-decision", "reason": "decision-missing-provider"}
    if parent and parent != row.get("ParentAgentId"):
        return {"action":"wrong-owner"}
    pending = row.get("PendingPermissions")
    if not isinstance(pending, list):
        return {"action":"unknown-permission-state"}
    if pending:
        requests = [{key: item[key] for key in ("id", "tool") if key in item}
                    for item in pending if isinstance(item,dict)]
        return {"action":"permission-pending","count":len(pending),"requests":requests}
    provider, model = provider.split("/", 1)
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
    if (plan.get("action") or plan.get("channel")) == "native-subagent":
        return {"action":"blocked","reason":"observe-native-child-with-host-tool"}
    deadline = time.monotonic() + args.wait
    while True:
        row = json_command(["paseo","inspect",args.id,"--json"])
        status = child_state(plan, row, args.parent)
        remaining = deadline - time.monotonic()
        if status["action"] not in ("running","initializing","starting") or remaining <= 0:
            return status
        time.sleep(min(10,remaining))


def route(argv, free_probe, record=None, gift_probe=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cwd", required=True, help="Target task directory used for wallet authorization")
    ap.add_argument("--task", required=True, choices=TASKS)
    ap.add_argument("--work-item", help="Work item for an approved, directory-bound WB wallet")
    ap.add_argument("--tier", type=int, choices=range(1, 5))
    ap.add_argument("--pool", choices=("auto","free","paid"), default="auto")
    ap.add_argument("--model", help="Permitted provider/model. Claude native uses claude/haiku, claude/sonnet or claude/opus.")
    ap.add_argument("--parent-provider", help="Actual caller provider. Otherwise inspect the Paseo parent or native CLI markers.")
    ap.add_argument("--authorize-provider", choices=("codex", "claude"),
                    help="Explicit one-task personal authorization for the matching --model. Workspace policy still applies.")
    ap.add_argument("--thinking", choices=("low","medium","high","xhigh","max"))
    args = ap.parse_args(argv)
    trace = {"status": "not-applicable", "probes": 0}
    # Read fresh on every route, including follow-up sessions; a stale cache cannot re-enable a retired path.
    retired = gift_retired()
    gift_key = CATALOG.gift[0] if CATALOG.gift else None

    def finish(result):
        if record and result["action"] in {"native-subagent", "create-child", "run-script"}:
            decision_id = record(result, args.task, trace)
            result["decisionId"] = decision_id
            if result["action"] == "create-child":
                result["background"] = False
                result.setdefault("labels", {})["rift.decision"] = decision_id
        return result

    if args.task == "script":
        return finish({"action": "run-script"})
    policy_script = Path(__file__).with_name("local-policy.py")
    try:
        policy = json_command([sys.executable, str(policy_script), "--cwd", args.cwd])
    except (subprocess.SubprocessError, OSError, ValueError):
        return {"action":"blocked","reason":"workspace-policy-unresolved"}
    if no_workspace_policy(args.cwd, policy) or (policy.get("rule") and policy["rule"] != "wb-free-pool-only"):
        return {"action":"blocked","reason":"workspace-policy-unresolved"}
    key = CATALOG.find(args.model)
    if args.model and not key:
        return blocked("unknown-model")
    explicit_gift = bool(key and CATALOG.models[key].get("creditSource") == "gift")
    if explicit_gift and retired:
        return dict(blocked("qoder-gift-credits-exhausted"), creditSource="gift")
    if explicit_gift and args.pool == "paid":
        return dict(blocked("gift-credits-are-not-a-paid-pool"), creditSource="gift")
    if args.authorize_provider and (not key or CATALOG.models[key]["provider"] != args.authorize_provider):
        return blocked("authorization-requires-matching-model")
    @lru_cache(maxsize=1)
    def providers():
        try:
            return {r["provider"]: r for r in json_command(["paseo", "provider", "ls", "--json"])}
        except (subprocess.SubprocessError, OSError, ValueError):
            return {}
    cache = {}
    def note_plan(stage, plan):
        # Safe reason codes only: no raw diagnostics or sensitive fields land in the trace.
        for host, mid, reason in plan.get("skipped", []):
            trace.setdefault("candidates", []).append(
                {"stage": stage, "model": host + "/" + mid, "skipped": reason})
        return plan["action"] == "create-child"

    def note_receipt(stage, plan, receipt):
        row = receipt if isinstance(receipt, dict) else {}
        served = plan["provider"].split("/", 1)[1]
        # A receipt selects only its own model, and only when it is truly free.
        eligible = row.get("eligible") is True and row.get("model") == served
        entry = {"stage": stage, "model": plan["provider"],
                 "thinking": plan["settings"].get("thinkingOptionId"),
                 "thinkingSource": plan.get("thinkingSource"),
                 "eligible": eligible, "cached": bool(row.get("cached"))}
        if not row:
            entry["reason"] = "receipt-missing"
        else:
            reason = safe_reason(row.get("reason"))
            if not eligible and reason:
                entry["reason"] = reason
            action = row.get("account_action")
            if isinstance(action, str) and action in SAFE_ACCOUNT_ACTIONS:
                entry["account_action"] = action
                entry["accountAction"] = action
            attempts = safe_count(row.get("probeAttempts"), 2)
            if attempts is not None:
                entry["probeAttempts"] = attempts
            cooldown = safe_count(row.get("cooldownSeconds"))
            if cooldown is not None:
                entry["cooldownSeconds"] = cooldown
            remaining = safe_count(row.get("cacheRemaining"))
            if remaining is not None:
                entry["cacheRemaining"] = remaining
        trace.setdefault("candidates", []).append(entry)
        return entry["eligible"]
    def models(prv):
        if prv not in cache:
            try:
                rows = json_command(["paseo","provider","models",prv,"--json"])
            except (subprocess.SubprocessError, OSError, ValueError):
                rows = []
            if not isinstance(rows,list):
                raise ValueError("unrecognized model catalog")
            endpoint = CATALOG.providers[provider_family(prv)].get("planEndpoint")
            if endpoint:
                cfg = Path(os.environ.get("PI_CODING_AGENT_DIR", Path.home()/".pi/agent"))/"models.json"
                try:
                    step = json.loads(cfg.read_bytes()).get("providers", {}).get(endpoint["upstream"], {})
                    base = step.get("baseUrl", "").rstrip("/")
                except (AttributeError, OSError, ValueError):
                    base = ""
                if base not in {url.rstrip("/") for url in endpoint["baseUrls"]}:
                    rows = []
            cache[prv] = rows
        return cache[prv]
    explicit_free = key and CATALOG.models[key]["usage"] == "free"
    allowed_free = not policy.get("rule") or (policy.get("allow") or {}).get("freePool") is True
    trace["status"] = "no-eligible-model" if allowed_free else "workspace-policy-disabled"
    if allowed_free:
        from dispatch_control import free_models
        held = set()
        for ref in CATALOG.free:
            entry = CATALOG.models[ref]
            provider = entry["provider"]
            if provider in held or explicit_gift or (explicit_free and ref != key):
                continue
            if not explicit_free and args.task in entry.get("exceptTasks", []):
                continue
            plan = prepare([CATALOG.spec(ref)], providers(), models, args.thinking or CATALOG.tasks[args.task]["thinking"],
                           bool(args.thinking), args.task == "review", flex_thinking=True)
            if not note_plan("free", plan):
                continue
            host, mid = plan["provider"].split("/", 1)
            probe = CATALOG.providers[provider]["probe"]
            rows = [{"modelId": r.get("id"), "name": r.get("id"), "description": r.get("description")}
                    for r in models(host) if r.get("id") == mid]
            if len(rows) != 1:
                continue
            if not free_models(rows):
                # A non-zero advertised rate is a skip, not a probe failure.
                trace.setdefault("candidates", []).append(
                    {"stage": "free", "model": host + "/" + mid, "skipped": "non-zero-rate"})
                continue
            trace["probes"] += 1
            receipt = free_probe(probe["agent"], mid)
            if note_receipt("free", plan, receipt) and receipt.get("model") == mid:
                plan.update(scope="workspace" if policy.get("rule") else "personal", tier=0)
                if receipt.get("modelIdentity"):
                    trace["modelIdentity"] = receipt["modelIdentity"]
                    plan["modelIdentity"] = receipt["modelIdentity"]
                trace["status"] = "selected"
                return finish(review_constraints(plan, args.task))
            if isinstance(receipt, dict) and safe_reason(receipt.get("reason")) in {"backoff", "account-quota"}:
                held.add(provider)
    # Non-cash gift credits are a separate, time-limited path after strict zero-fee.
    # A paid request never lands on gift credits, and an explicit gift request never
    # falls back to another provider.
    if (allowed_free and gift_key and not retired
            and args.pool not in ("free", "paid") and not explicit_free):
        if explicit_gift and not gift_active():
            return dict(blocked("qoder-gift-not-authorized"), creditSource="gift")
        if explicit_gift or gift_active():
            if explicit_gift and key != gift_key:
                return dict(blocked("gift-model-not-enabled"), creditSource="gift")
            gift_row = CATALOG.models[gift_key]
            effort = args.thinking or CATALOG.tasks[args.task]["thinking"]
            gift_plan = prepare([CATALOG.spec(gift_key)], providers(), models, effort,
                                bool(args.thinking), args.task == "review", flex_thinking=True)
            if note_plan("gift", gift_plan):
                gift_provider = gift_row["provider"]
                probe = CATALOG.providers[gift_provider]["probe"]
                receipt = (gift_probe or free_probe)(probe["agent"], gift_row["id"])
                if note_receipt("gift", gift_plan, receipt) and receipt.get("model") == gift_row["id"]:
                    gift_plan.update(scope="workspace" if policy.get("rule") else "personal",
                                     tier=0, creditSource="gift", giftPool=True)
                    trace.update(status="gift-selected", creditSource="gift")
                    if receipt.get("modelIdentity"):
                        gift_plan["modelIdentity"] = receipt["modelIdentity"]
                    return finish(review_constraints(gift_plan, args.task))
    if args.pool == "free" or explicit_free:
        result = {"action":"unavailable","reason":"no-eligible-free-model"}
        return dict(result, creditSource="gift") if explicit_gift else result
    if allowed_free:
        # The receipt of a paid fallback still carries the free and gift attempts.
        trace["status"] = "paid-fallback"
    return finish(resolve(policy, args.task, providers, models, tier=args.tier, thinking=args.thinking,
                   only=args.model, parent_provider=args.parent_provider or detect_parent(),
                   authorize_provider=args.authorize_provider, work_item=args.work_item, cwd=args.cwd))
