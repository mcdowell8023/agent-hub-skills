#!/usr/bin/env bash
# Compatibility entry for the historical quota store.
set -eu
if [[ ${1:-} != --historical ]]; then
  echo '旧冷却记录仅供回放，需传 --historical。当前免费池使用 dispatch_control.py free-pool 的账号和重置时间记录。' >&2
  exit 2
fi
shift
dir=$(cd "$(dirname "$0")" && pwd)
exec bash "$dir/../history/pre-personal-plans/scripts/${0##*/}" "$@"
