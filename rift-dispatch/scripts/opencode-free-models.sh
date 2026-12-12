#!/usr/bin/env bash
# Keep the old list format for callers that will run the ID on OpenCode.
set -eu
dir=$(cd "$(dirname "$0")" && pwd)
if [[ $# -gt 1 || ( $# == 1 && $1 != --plain && $1 != json ) ]]; then
  echo '用法：opencode-free-models.sh [--plain]' >&2
  exit 2
fi
mode=${1:-json}
if receipt=$(python3 "$dir/dispatch_control.py" free-pool --provider opencode); then
  printf '%s\n' "$receipt" | python3 -c '
import json, sys
receipt = json.load(sys.stdin)
model = receipt.get("model")
if receipt.get("eligible") is not True or receipt.get("provider") != "opencode" or not model:
    sys.exit(2)
if sys.argv[1] == "--plain":
    print(model)
else:
    print(json.dumps({"ok": True, "count": 1, "models": [{"id": model, "name": model}]}))
' "$mode"
else
  rc=$?
  echo '当前免费池未准入 OpenCode 模型。跨 provider 查询可运行 python3 scripts/dispatch_control.py free-pool。' >&2
  if [[ $mode != --plain ]]; then
    echo '{"ok":false,"count":0,"models":[],"reason":"no-eligible-opencode-model"}'
  fi
  exit "$rc"
fi
