"""Validate and resolve the dispatch inventory without contacting providers."""
import argparse
from functools import cache
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


OPENCODE_SELF_ID = re.compile(r"^opencode/[a-z0-9]+(?:[.-][a-z0-9]+)*-free$")
OPENCODE_CURATED_ID = re.compile(
    r"^openrouter-verified/[a-z0-9]+(?:[.-][a-z0-9]+)*/[a-z0-9]+(?:[.-][a-z0-9]+)*:free$")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def names(items, field):
    require(isinstance(items, list) and all(isinstance(s, str) and s.strip() for s in items)
            and len(items) == len(set(items)), f"invalid or duplicate values in {field}")
    return items


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate key: {key}")
        result[key] = value
    return result


class Catalog:
    def __init__(self, data):
        self.data = data
        try:
            self._index(data)
        except (KeyError, AttributeError, TypeError) as exc:
            raise ValueError(f"invalid dispatch catalog field: {exc}") from exc
        self.fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def _index(self, data):
        require(data["version"] == 2, "unsupported catalog version")
        self.providers = data["providers"]
        self.models = data["models"]
        self.tasks = data["tasks"]
        self.free = names(data["freePool"], "freePool")
        self.gift = names(data.get("giftPool", []), "giftPool")
        self.families = {}
        self.by_name = {}
        self.by_id = {}
        local_opencode = data.get("opencodeProviders", {})
        require(isinstance(local_opencode, dict), "invalid opencodeProviders")
        for name, entry in local_opencode.items():
            require(isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]*", name),
                    f"invalid opencode provider name: {name}")
            require(name not in {"opencode", "openrouter-verified"},
                    f"reserved opencode provider: {name}")
            require(isinstance(entry, dict), f"invalid opencode provider config: {name}")
            require(isinstance(entry.get("package"), str) and entry["package"].strip(),
                    f"missing opencode provider package: {name}")
            require("name" not in entry or (isinstance(entry["name"], str) and entry["name"].strip()),
                    f"invalid opencode provider display name: {name}")
            settings = entry.get("settings")
            require(isinstance(settings, dict), f"missing opencode provider settings: {name}")
            base_url = settings.get("baseURL")
            parts = urlsplit(base_url) if isinstance(base_url, str) else None
            require(parts and parts.scheme in {"http", "https"} and parts.hostname
                    and not parts.username and not parts.password,
                    f"invalid opencode provider baseURL: {name}")
            require(isinstance(settings.get("apiKey"), str) and settings["apiKey"].strip(),
                    f"missing opencode provider apiKey: {name}")
        self.opencode_providers = local_opencode
        for provider, info in self.providers.items():
            require(info["billing"] in {"personal", "upstream", "free", "gift"}, f"invalid billing for {provider}")
            hosts = names(self.hosts(provider), "hosts")
            aliases = [*hosts, *names(info["aliases"], "aliases")]
            if provider not in hosts:
                aliases.append(provider)
            if info["billing"] == "personal":
                require(bool(info["wallet"]), f"missing wallet for {provider}")
            if "planNative" in info:
                require(type(info["planNative"]) is bool and not info.get("planEndpoint")
                        and info["billing"] == "personal" and bool(info.get("wallet")),
                        f"invalid native plan provider: {provider}")
            if "planModelPrefix" in info:
                require(isinstance(info["planModelPrefix"], str) and info["planModelPrefix"]
                        and "/" not in info["planModelPrefix"], f"invalid plan model prefix: {provider}")
            if "planEndpoint" in info:
                endpoint = info["planEndpoint"]
                require(info["billing"] == "personal" and isinstance(endpoint["upstream"], str)
                        and endpoint["upstream"], f"invalid plan endpoint for {provider}")
                urls = names(endpoint["baseUrls"], "baseUrls")
                require(bool(urls), f"missing plan endpoint URL for {provider}")
                for url in urls:
                    parts = urlsplit(url)
                    require(parts.scheme == "https" and parts.hostname and not parts.username
                            and not parts.password and not parts.query and not parts.fragment,
                            f"invalid plan endpoint URL for {provider}")
            if "probe" in info:
                probe = info["probe"]
                require(probe["adapter"] in {"codebuddy", "qoder-acp", "opencode"}, "unsupported probe adapter")
                require(isinstance(probe["cli"], str) and probe["cli"] and isinstance(probe["agent"], str)
                        and probe["agent"], f"invalid probe for {provider}")
                aliases.extend({probe["agent"], probe["cli"]} - set(aliases))
            require(len(aliases) == len(set(aliases)), f"duplicate alias for {provider}")
            for alias in aliases:
                require(alias == alias.lower() and alias not in self.families, f"ambiguous provider: {alias}")
                self.families[alias] = provider
            require(info.get("native") in (None, "codex", "claude"), "unsupported native adapter")
            require(isinstance(info["modes"], list) and all(
                isinstance(pair, list) and len(pair) == 2 and all(isinstance(s, str) and s for s in pair)
                for pair in info["modes"]), f"invalid modes for {provider}")
            names([label for label, _ in info["modes"]], "mode labels")
        for key, model in self.models.items():
            provider = model["provider"]
            info = self.providers[provider]
            usage = model["usage"]
            require(isinstance(key, str) and key and "/" not in key, f"invalid key: {key}")
            require(isinstance(model["id"], str) and model["id"], f"invalid id: {key}")
            if provider == "opencode":
                require(usage == "free" and key in self.free,
                        f"opencode model outside free pool: {key}")
                require(model["id"] == "opencode/big-pickle" or OPENCODE_SELF_ID.fullmatch(model["id"])
                        or OPENCODE_CURATED_ID.fullmatch(model["id"])
                        or any(model["id"].startswith(name + "/") and len(model["id"]) > len(name) + 1
                               for name in self.opencode_providers),
                        f"invalid opencode model id: {key}")
                require("publicOnly" in model, f"explicit publicOnly required: {key}")
                if not model["publicOnly"]:
                    require(model.get("retention") == "zero",
                            f"non-public opencode model requires zero retention: {key}")
                if "name" in model:
                    require(isinstance(model["name"], str) and model["name"].strip(),
                            f"invalid opencode display name: {key}")
                if "limit" in model:
                    limit = model["limit"]
                    require(isinstance(limit, dict) and all(
                        type(limit.get(field)) is int and limit[field] > 0 for field in ("context", "output")),
                        f"invalid opencode limit: {key}")
            if "publicOnly" in model:
                require(isinstance(model["publicOnly"], bool), f"invalid publicOnly: {key}")
            require(usage in {"free", "gift", "personal", "upstream"} and (
                (usage in {"free", "gift"} and "probe" in info)
                or (usage not in {"free", "gift"} and usage == info["billing"])),
                f"scope mismatch: {key}")
            if usage == "gift":
                require(model.get("creditSource") == "gift", f"missing gift source: {key}")
            elif "creditSource" in model:
                raise ValueError(f"unexpected gift source: {key}")
            if usage == "personal" and info.get("planEndpoint"):
                require(model["id"].startswith(info["planEndpoint"]["upstream"] + "/"),
                        f"model outside plan endpoint: {key}")
            if usage == "free" and info["probe"]["adapter"] == "qoder-acp":
                require(isinstance(model["cliName"], str) and model["cliName"], f"missing CLI name: {key}")
            for alias in {model["id"], model.get("cliName", model["id"]), model.get("nativeId", model["id"])}:
                require((provider, alias) not in self.by_name, f"ambiguous model: {provider}/{alias}")
                self.by_name[provider, alias] = key
            require(model["id"] not in self.by_id, f"ambiguous model id: {model['id']}")
            self.by_id[model["id"]] = key
            require(set(names(model.get("exceptTasks", []), "exceptTasks")) <= self.tasks.keys(),
                    f"unknown task: {key}")
        for provider, info in self.providers.items():
            if info.get("probe", {}).get("adapter") == "qoder-acp":
                default = self.models[info["sessionDefault"]]
                require(default["provider"] == provider and default.get("cliName")
                        and default["usage"] in {"free", "gift"},
                        f"invalid session default: {provider}")
        for key in self.free:
            row = self.models[key]
            require(row["usage"] == "free", f"strict free pool requires a zero-rate model: {key}")
            probe = self.providers[row["provider"]].get("probe")
            require(probe and (probe["adapter"] != "qoder-acp" or row.get("cliName")),
                    f"free admission adapter and CLI model required: {key}")
        for key in self.gift:
            row = self.models[key]
            probe = self.providers[row["provider"]].get("probe")
            require(row["usage"] == "gift" and row.get("creditSource") == "gift"
                    and probe and probe["adapter"] == "qoder-acp" and row.get("cliName"),
                    f"gift admission adapter and CLI model required: {key}")
        self.tiers = {int(n): names(keys, "tier") for n, keys in data["personalTiers"].items()}
        require(set(self.tiers) == {1, 2, 3} and all(self.tiers.values()), "expected personal tiers 1-3")
        self.rank = {}
        entries = [(key, n) for n, keys in self.tiers.items() for key in keys]
        for key, n in [*entries, *data["personalOptional"].items()]:
            require(key not in self.rank and type(n) is int and n in self.tiers
                    and self.models[key]["usage"] == "personal", f"invalid personal reference: {key}")
            self.rank[key] = n
        self.plan_keys = names(data["plan_keys"], "plan_keys")
        self.legacy_plan_key = data["legacy_plan_key"]
        if self.legacy_plan_key is not None:
            require(isinstance(self.legacy_plan_key, str) and self.legacy_plan_key in self.plan_keys,
                    "invalid legacy plan key")
            require(self.models[self.legacy_plan_key].get("variableModel") is True,
                    "legacy plan key must identify the variable model")
        for key in self.plan_keys:
            require(re.fullmatch(r"[a-z0-9][a-z0-9._-]*", key), f"invalid plan key: {key}")
            model = self.models[key]
            info = self.providers[model["provider"]]
            prefix = info.get("planModelPrefix", "")
            require(model["usage"] == "personal" and info["billing"] == "personal"
                    and bool(info.get("wallet"))
                    and (info.get("planNative") is True or bool(info.get("planEndpoint")))
                    and (not prefix or model["id"].startswith(prefix))
                    and not info.get("probe") and key in self.rank,
                    f"invalid plan candidate: {key}")
        for task, rule in self.tasks.items():
            require(self.models[rule["workspaceModel"]]["usage"] == "upstream", f"invalid workspace model: {task}")
            tier = rule["personalTier"]
            require(type(tier) is int and (tier in self.tiers or (task == "review" and tier == 4))
                    and rule["thinking"] in ("low", "medium", "high", "xhigh", "max")
                    and isinstance(rule["nativeDevelopment"], bool), f"invalid task rule: {task}")
            require(task != "review" or not rule["nativeDevelopment"], "review needs independent session")
            if "preferred" in rule:
                require(rule["preferred"] in self.tiers.get(tier, []), f"invalid preferred model: {task}")

    def hosts(self, provider):
        info = self.providers[provider]
        return [info.get("primaryHost", provider), *names(info["hosts"], "hosts")]

    def family(self, name):
        return self.families.get((name or "").strip().lower())

    def find(self, value, provider=None):
        if provider:
            return self.by_name.get((self.family(provider), value))
        if value in self.models:
            return value
        if value in self.by_id:
            return self.by_id[value]
        host, _, model = (value or "").partition("/")
        return self.by_name.get((self.family(host), model))

    def spec(self, key):
        model = self.models[key]
        return model["provider"] + "/" + model["id"]

    def opencode(self, value):
        """Resolve one full OpenCode free ID without introducing bare aliases."""
        if not isinstance(value, str):
            return None
        key = self.find(value)
        if key not in self.free:
            return None
        row = self.models[key]
        return row if row["provider"] == "opencode" and row["id"] == value else None


def load_catalog(path=None):
    path = path or Path(__file__).resolve().parents[1] / "model-catalog.json"
    return Catalog(json.loads(Path(path).read_bytes(), object_pairs_hook=unique))


def catalog_check(argv):
    parser = argparse.ArgumentParser(description="Validate or display a dispatch catalog offline.")
    parser.add_argument("--file", type=Path)
    parser.add_argument("--list", action="store_true", help="List the resolved models, free order and tiers")
    args = parser.parse_args(argv)
    try:
        catalog = load_catalog(args.file)
        report = {"valid": True, "models": len(catalog.models), "fingerprint": catalog.fingerprint}
        if args.list:
            report.update(models={key: {"provider": row["provider"], "id": row["id"],
                                        "hosts": catalog.hosts(row["provider"])}
                                  for key, row in catalog.models.items()},
                          freePool=catalog.free, giftPool=catalog.gift,
                          plan_keys=catalog.plan_keys,
                          legacy_plan_key=catalog.legacy_plan_key,
                          personalTiers=catalog.tiers,
                          personalOptional=catalog.data["personalOptional"])
        print(json.dumps(report, indent=2 if args.list else None))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"valid": False, "reason": str(exc)}))
        return 2


@cache
def __getattr__(name):
    # Let catalog-check lint a proposed repair even if the installed inventory is invalid.
    if name == "CATALOG":
        return load_catalog()
    raise AttributeError(name)
