#!/usr/bin/env bash
# Keep the legacy CodeBuddy scope. Admit a single model using the current free pool.
set -eu
dir=$(cd "$(dirname "$0")" && pwd)
if [[ $# == 0 ]] || [[ $# == 1 && ( $1 == --all || $1 == --free ) ]]; then
  exec python3 "$dir/dispatch_control.py" free-pool --provider codebuddy
fi
if [[ $# != 1 || $1 == -* || -z $1 ]]; then
  echo '用法：cb-probe.sh [--all | --free | model]' >&2
  exit 2
fi
exec bash "$dir/probe-models.sh" "codebuddy/$1"
