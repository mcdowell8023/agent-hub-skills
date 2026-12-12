#!/usr/bin/env bash
# Compatibility entry point. Every model request goes through the current admission checks.
set -eu
dir=$(cd "$(dirname "$0")" && pwd)
usage() {
  echo '用法：probe-models.sh [--all | --free | provider/model]。历史探测回放请用 probe-models-test.sh --historical。' >&2
  exit 2
}
if [[ $# == 0 ]] || [[ $# == 1 && ( $1 == --all || $1 == --free ) ]]; then
  exec python3 "$dir/dispatch_control.py" free-pool
fi
[[ $# == 1 && $1 != -* && $1 == ?*/?* ]] || usage
exec python3 "$dir/dispatch_control.py" free-pool --provider "${1%%/*}" --model "${1#*/}"
