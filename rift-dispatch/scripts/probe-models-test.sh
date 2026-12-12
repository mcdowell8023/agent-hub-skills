#!/usr/bin/env bash
set -eu
dir=$(cd "$(dirname "$0")" && pwd)
if [[ $# == 1 && $1 == --historical ]]; then
  exec bash "$dir/../history/pre-personal-plans/scripts/probe-models-test.sh"
fi
if [[ $# == 0 ]]; then
  exec python3 -m unittest discover -s "$dir" -p test_compat_entries.py
fi
echo '用法：probe-models-test.sh [--historical]' >&2
exit 2
