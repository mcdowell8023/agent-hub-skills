"""Choose a native development subagent or an independent, visible Paseo session."""
import argparse
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from dispatch_catalog import CATALOG
import dispatch_grants
from dispatch_grants import codex_exhaustion, grant_details, permitted_wallets
from gift_credits import is_enabled as gift_active, is_retired as gift_retired
from opencode_probe import REASONS as OPENCODE_REASONS
import probe_stats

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
    "receipt-model-mismatch", "public-input-required", "shared-limit", "task-not-authorized",
    "opencode-shared-limit",
    "step-plan-grant-required", "step-plan-grant-invalid", "step-plan-not-authorized-for-review",
    "step-plan-not-authorized-for-paid-pool", "step-plan-not-available",
    "personal-plan-not-authorized-for-review", "personal-plan-not-authorized-for-paid-pool",
    "personal-plan-not-available", "provider-not-available", "model-not-authorized-for-tier",
}) | OPENCODE_REASONS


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


def approved_plan_keys(details):
    """Resolve only exact, catalogued personal specs in the user's approved order."""
    if not isinstance(details, dict) or details.get("kind") not in {"step-plan-v1", "plan-v2"}:
        return [], None
    kind = details["kind"]
    specs = details.get("models")
    if kind == "step-plan-v1":
        legacy = getattr(CATALOG, "legacy_plan_key", None)
        if legacy not in CATALOG.models:
            return [], kind
        if specs is None and isinstance(details.get("model"), str):
            specs = [details["model"]]
        if specs != [CATALOG.spec(legacy)]:
            return [], kind
    if not isinstance(specs, list):
        return [], kind
    allowed = set(getattr(CATALOG, "plan_keys", ()))
    keys = []
    for spec in specs:
        if not isinstance(spec, str):
            continue
        key = CATALOG.find(spec)
        if key not in allowed or key not in CATALOG.models:
            continue
        row = CATALOG.models[key]
        if row.get("usage") != "personal" or CATALOG.spec(key) != spec or key in keys:
            continue
        keys.append(key)
    return keys, kind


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
                skipped.append([host, model, "provider-not-available"])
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


def agent_labels(agent_id, decision_id):
    """Read one agent's labels by exact id; never trust a partial or fuzzy match."""
    if not isinstance(agent_id, str) or not agent_id:
        return {}
    cmd = ["paseo", "agent", "ls", "--global", "--all", "--json"]
    if isinstance(decision_id, str) and decision_id:
        cmd += ["--label", "rift.decision=" + decision_id]
    try:
        rows = json_command(cmd)
    except (subprocess.SubprocessError, OSError, ValueError):
        return {}
    if not isinstance(rows, list):
        return {}
    for row in rows:
        if isinstance(row, dict) and row.get("id") == agent_id:
            labels = row.get("labels")
            return labels if isinstance(labels, dict) else {}
    return {}


def child_labels(row, agent_id, decision_id):
    """Labels of the inspected child: the inspected row first, then the agent listing."""
    if isinstance(row, dict):
        for key in ("Labels", "labels"):
            labels = row.get(key)
            if isinstance(labels, dict):
                return labels
    return agent_labels(agent_id, decision_id)


def child_state(decision, row, parent=None, labels=None):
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
    decision_id = decision.get("decisionId")
    if isinstance(decision_id, str) and decision_id:
        label = labels.get("rift.decision") if isinstance(labels, dict) else None
        if not isinstance(label, str) or label != decision_id:
            return {"action":"decision-mismatch","matched":False}
    return {"action":row.get("Status") or "unknown"}


def child_receipt(plan, row, status, child_id=None):
    """Persist bounded, non-identifying observation facts for local statistics."""
    provider = plan.get("provider") if isinstance(plan, dict) else None
    expected_provider, _, expected_model = provider.partition("/") if isinstance(provider, str) else ("", "", "")
    actual_provider = row.get("Provider") if isinstance(row, dict) else None
    actual_model = row.get("Model") if isinstance(row, dict) else None
    settings = plan.get("settings") if isinstance(plan, dict) else None
    settings = settings if isinstance(settings, dict) else {}
    expected_mode = settings.get("modeId")
    expected_thinking = settings.get("thinkingOptionId")
    actual_mode = row.get("Mode") if isinstance(row, dict) else None
    actual_thinking = row.get("Thinking") if isinstance(row, dict) else None
    matched = (status.get("action") in {"running", "finished", "idle"}
               and status.get("matched") is not False
               and expected_provider == actual_provider and expected_model == actual_model
               and (not expected_mode or expected_mode == actual_mode)
               and (not expected_thinking or expected_thinking == actual_thinking))
    def bounded(value):
        return value if isinstance(value, str) and len(value) <= 256 and value.isprintable() else None
    receipt = {"at": datetime.now(timezone.utc).isoformat(),
               "decisionId": bounded(plan.get("decisionId")) if isinstance(plan, dict) else None,
               "childId": bounded(child_id),
               "expectedProvider": bounded(expected_provider), "expectedModel": bounded(expected_model),
               "actualProvider": bounded(actual_provider), "actualModel": bounded(actual_model),
               "expectedMode": bounded(expected_mode), "actualMode": bounded(actual_mode),
               "expectedThinking": bounded(expected_thinking), "actualThinking": bounded(actual_thinking),
               "action": status.get("action"), "matched": matched}
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    directory = root / "rift-dispatch" / "child-receipts"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / (datetime.now(timezone.utc).strftime("%Y-%m") + ".jsonl")
    payload = (json.dumps(receipt, ensure_ascii=False) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return receipt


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
        # The inspected row may omit labels; fall back to the exact agent id it reports.
        child_id = row.get("Id") if isinstance(row, dict) and row.get("Id") else args.id
        labels = child_labels(row, child_id, plan.get("decisionId"))
        status = child_state(plan, row, args.parent, labels)
        remaining = deadline - time.monotonic()
        if status["action"] not in ("running","initializing","starting") or remaining <= 0:
            child_receipt(plan, row, status, child_id)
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
    ap.add_argument("--public-input", action="store_true",
                    help="Confirm this independent task contains only public or redacted input.")
    args = ap.parse_args(argv)
    started = time.monotonic()
    trace = {"status": "not-applicable", "probes": 0}
    # Read fresh on every route, including follow-up sessions; a stale cache cannot re-enable a retired path.
    retired = gift_retired()
    gift_key = CATALOG.gift[0] if CATALOG.gift else None

    def finish(result):
        trace["elapsedMs"] = safe_count(int((time.monotonic() - started) * 1000))
        if record:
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

    def note_receipt(stage, plan, receipt, elapsed_ms=None):
        row = receipt if isinstance(receipt, dict) else {}
        served = plan["provider"].split("/", 1)[1]
        # A receipt selects only its own model, and only when it is truly free.
        eligible = row.get("eligible") is True and row.get("model") == served
        entry = {"stage": stage, "model": plan["provider"],
                 "thinking": plan["settings"].get("thinkingOptionId"),
                 "thinkingSource": plan.get("thinkingSource"),
                 "eligible": eligible, "cached": bool(row.get("cached"))}
        stats_row = dict(row)
        if row and not eligible:
            stats_row["eligible"] = False
            if row.get("model") is not None and row.get("model") != served:
                stats_row["reason"] = "receipt-model-mismatch"
        recent = probe_stats.observe(plan["provider"].split("/", 1)[0], stats_row,
                                     int(elapsed_ms) if elapsed_ms is not None else None)
        if recent is not None:
            entry["recent"] = recent
            entry["recentProbe"] = recent
        elapsed = safe_count(elapsed_ms)
        if elapsed is not None:
            entry["elapsedMs"] = elapsed
        if not row:
            entry["reason"] = "receipt-missing"
        else:
            reason = safe_reason(row.get("reason"))
            if row.get("eligible") is True and row.get("model") != served:
                entry["reason"] = "receipt-model-mismatch"
            elif not eligible and reason:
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
        held_groups = set()
        for ref in CATALOG.free:
            entry = CATALOG.models[ref]
            provider = entry["provider"]
            group = entry.get("sharedGroup") or entry.get("sharedLimitGroup")
            shared_group = "opencode/" if entry["id"].startswith("opencode/") else group
            if provider in held or (shared_group and shared_group in held_groups) or explicit_gift or (explicit_free and ref != key):
                skipped_group = shared_group or group
                if skipped_group and skipped_group in held_groups:
                    reason = "opencode-shared-limit" if skipped_group == "opencode/" else "shared-limit"
                    trace.setdefault("candidates", []).append(
                        {"stage": "free", "model": CATALOG.spec(ref),
                         "skipped": reason, "sharedGroup": skipped_group, "reason": reason})
                continue
            if entry.get("publicOnly") is True and not args.public_input:
                trace.setdefault("candidates", []).append(
                    {"stage": "free", "model": CATALOG.spec(ref), "skipped": "public-input-required"})
                if explicit_free:
                    return {"action": "blocked", "reason": "public-input-required"}
                continue
            if not explicit_free and args.task in entry.get("exceptTasks", []):
                trace.setdefault("candidates", []).append(
                    {"stage": "free", "model": CATALOG.spec(ref), "skipped": "task-not-authorized"})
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
            if probe["adapter"] != "opencode" and not free_models(rows):
                # A non-zero advertised rate is a skip, not a probe failure.
                trace.setdefault("candidates", []).append(
                    {"stage": "free", "model": host + "/" + mid, "skipped": "non-zero-rate"})
                continue
            trace["probes"] += 1
            probe_started = time.monotonic()
            receipt = free_probe(probe["agent"], mid)
            elapsed_ms = int((time.monotonic() - probe_started) * 1000)
            if note_receipt("free", plan, receipt, elapsed_ms) and receipt.get("model") == mid:
                plan.update(scope="workspace" if policy.get("rule") else "personal", tier=0)
                if receipt.get("modelIdentity"):
                    trace["modelIdentity"] = receipt["modelIdentity"]
                    plan["modelIdentity"] = receipt["modelIdentity"]
                trace["status"] = "selected"
                return finish(review_constraints(plan, args.task))
            if isinstance(receipt, dict) and safe_reason(receipt.get("reason")) in {"backoff", "account-quota"}:
                held.add(provider)
                if group:
                    held_groups.add(group)
            if (isinstance(receipt, dict) and mid.startswith("opencode/")
                    and receipt.get("reason") == "opencode-shared-limit"):
                held_groups.add("opencode/")
    # Non-cash gift credits are a separate, time-limited path after strict zero-fee.
    # A paid request never lands on gift credits, and an explicit gift request never
    # falls back to another provider.
    if (allowed_free and CATALOG.gift and not retired
            and args.pool not in ("free", "paid") and not explicit_free):
        if not gift_active() and not explicit_gift:
            trace.setdefault("candidates", []).append(
                {"stage": "gift", "model": CATALOG.spec(CATALOG.gift[0]),
                 "skipped": "qoder-gift-not-authorized"})
        if explicit_gift and not gift_active():
            return dict(blocked("qoder-gift-not-authorized"), creditSource="gift")
        if explicit_gift or gift_active():
            for gift_key in CATALOG.gift:
                if explicit_gift and key != gift_key:
                    continue
                gift_row = CATALOG.models[gift_key]
                effort = args.thinking or CATALOG.tasks[args.task]["thinking"]
                gift_plan = prepare([CATALOG.spec(gift_key)], providers(), models, effort,
                                    bool(args.thinking), args.task == "review", flex_thinking=True)
                if not note_plan("gift", gift_plan):
                    continue
                gift_provider = gift_row["provider"]
                probe = CATALOG.providers[gift_provider]["probe"]
                probe_started = time.monotonic()
                receipt = (gift_probe or free_probe)(probe["agent"], gift_row["id"])
                elapsed_ms = int((time.monotonic() - probe_started) * 1000)
                eligible = note_receipt("gift", gift_plan, receipt, elapsed_ms) and receipt.get("model") == gift_row["id"]
                if eligible:
                    gift_plan.update(scope="workspace" if policy.get("rule") else "personal",
                                     tier=0, creditSource="gift", giftPool=True)
                    trace.update(status="gift-selected", creditSource="gift")
                    if receipt.get("modelIdentity"):
                        gift_plan["modelIdentity"] = receipt["modelIdentity"]
                    return finish(review_constraints(gift_plan, args.task))
                reason = safe_reason(receipt.get("reason")) if isinstance(receipt, dict) else None
                if reason in {"qoder-gift-credits-exhausted", "gift-slot-not-authorized", "qoder-gift-not-authorized"}:
                    break
    # Approved personal plans are an ordered post-free/post-gift priority. The
    # grant supplies the order; catalog tiers and provider endpoints remain hard limits.
    plan_key = key if key in set(getattr(CATALOG, "plan_keys", ())) else None
    legacy_key = getattr(CATALOG, "legacy_plan_key", None)
    if policy.get("rule") and plan_key:
        prefix = "step-plan" if plan_key == legacy_key else "personal-plan"
        if args.task == "review":
            return {"action": "blocked", "reason": prefix + "-not-authorized-for-review"}
        if args.pool == "paid":
            return {"action": "blocked", "reason": prefix + "-not-authorized-for-paid-pool"}
    if (policy.get("rule") and (args.model is None or plan_key)
            and args.pool == "auto" and args.task != "review"):
        details = dispatch_grants.plan_grant_details(work_item=args.work_item, cwd=args.cwd)
        approved, kind = approved_plan_keys(details)
        if plan_key:
            approved = [candidate for candidate in approved if candidate == plan_key]
        if args.tier is not None:
            approved = [candidate for candidate in approved if CATALOG.rank.get(candidate) == args.tier]
        if approved:
            legacy = kind == "step-plan-v1"
            stage = "step-plan" if legacy else "personal-plan"
            priority = "step-plan" if legacy else "personal-plan"
            unavailable = "step-plan-not-available" if legacy else "personal-plan-not-available"
            last_plan = None
            for candidate in approved:
                spec = CATALOG.spec(candidate)
                if args.tier is not None and CATALOG.rank.get(candidate) != args.tier:
                    trace.setdefault("candidates", []).append(
                        {"stage": stage, "model": spec, "skipped": "model-not-authorized-for-tier"})
                    continue
                last_plan = prepare([spec], providers(), models,
                                    args.thinking or CATALOG.tasks[args.task]["thinking"],
                                    bool(args.thinking), False)
                if note_plan(stage, last_plan):
                    last_plan.update(scope="workspace", tier=CATALOG.rank.get(candidate),
                                     priority=priority, grantTrigger="post-free")
                    workspace_id = details.get("workspace_id")
                    if workspace_id:
                        last_plan["stepPlanWorkspaceId" if legacy else "planWorkspaceId"] = workspace_id
                    if args.work_item:
                        last_plan["workItem"] = args.work_item
                    trace.update(status=stage + "-selected", grantTrigger="post-free",
                                 priority=priority, tier=last_plan["tier"],
                                 provider=last_plan["provider"])
                    return finish(review_constraints(last_plan, args.task))
                if not last_plan.get("skipped"):
                    trace.setdefault("candidates", []).append(
                        {"stage": stage, "model": spec, "skipped": unavailable})
            # A named v2 plan is a hard selection: incompatibility cannot buy another subscription.
            if args.model and not legacy:
                return finish(last_plan or {"action": "unavailable", "reason": unavailable})
    if args.pool == "free" or explicit_free:
        result = {"action":"unavailable","reason":"no-eligible-free-model"}
        result = dict(result, creditSource="gift") if explicit_gift else result
        return finish(result)
    # The receipt of a paid fallback still carries the free and gift attempts.
    trace["status"] = "paid-fallback" if allowed_free else trace["status"]
    return finish(resolve(policy, args.task, providers, models, tier=args.tier, thinking=args.thinking,
                   only=args.model, parent_provider=args.parent_provider or detect_parent(),
                   authorize_provider=args.authorize_provider, work_item=args.work_item, cwd=args.cwd))
