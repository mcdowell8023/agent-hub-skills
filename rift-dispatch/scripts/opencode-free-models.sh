#!/usr/bin/env bash
# 列出 Paseo opencode provider 当前的免费模型候选。
# 不写死模型清单 —— 每次调用实时读 Paseo，由主脑按任务选择。
# 输出 JSON；--plain 只输出 id（一行一个）。
set -euo pipefail
MODE="${1:-json}"
command -v paseo >/dev/null || { echo '{"ok":false,"error":"paseo not found"}' >&2; exit 2; }
TMP="$(mktemp "${TMPDIR:-/tmp}/opencode-models.XXXXXX.json")"
trap 'rm -f "$TMP"' EXIT
if ! paseo provider models opencode --json >"$TMP" 2>/dev/null; then
  echo '{"ok":false,"error":"paseo provider models opencode failed"}' >&2
  exit 2
fi
python3 - "$TMP" "$MODE" <<'PY'
import json, sys
raw = json.load(open(sys.argv[1]))
cands = []
for m in raw:
    mid = m.get("id", "")
    # Paseo opencode provider: opencode/* 是 opencode 自家免费档；
    # openrouter/*:free 是 OpenRouter 的免费档。其余 openrouter 模型可能计费，不列入。
    if not (mid.startswith("opencode/") or mid.endswith(":free")):
        continue
    cands.append({
        "id": mid,
        "name": m.get("model", mid),
        "thinkingOptions": m.get("thinkingOptionIds", []),
        "defaultThinking": m.get("defaultThinkingOptionId"),
    })
if sys.argv[2] == "--plain":
    for c in cands:
        print(c["id"])
else:
    print(json.dumps({"ok": True, "count": len(cands), "models": cands}, ensure_ascii=False, indent=2))
PY
