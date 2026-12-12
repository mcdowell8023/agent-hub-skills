#!/usr/bin/env bash
# Compatibility entry point for registered provider accounts.
set -eu
agent=codebuddy
apply=0
stamp=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --agent) agent="${2:?}"; shift 2 ;;
        --apply) apply=1; shift ;;
        --stamp) stamp="${2:?}"; shift 2 ;;
        --model) shift 2 ;; # Selection is validated by free-pool after recovery.
        *) echo "unknown option" >&2; exit 64 ;;
    esac
done
helper="$(dirname "$0")/dispatch_accounts.py"
if [ "$apply" -eq 0 ]; then exec python3 "$helper" --agent "$agent" --status; fi
exec python3 "$helper" --agent "$agent" --apply --stamp "$stamp"
