#!/usr/bin/env bash
set -euo pipefail

timer=rift-unattended.timer
service=rift-unattended.service
config_home=${XDG_CONFIG_HOME:-$HOME/.config}
units="$config_home/systemd/user"

usage() {
    printf '%s\n' 'Usage: install-timer.sh [--dry-run | --install | --check | --stop]'
}

die() {
    printf 'rift-unattended: %s\n' "$*" >&2
    exit 1
}

mode=${1:---dry-run}
[[ $# -le 1 ]] || { usage >&2; exit 2; }
case "$mode" in
    --help|-h) usage; exit 0 ;;
    --dry-run|--install|--check|--stop) ;;
    *) usage >&2; exit 2 ;;
esac
[[ $(uname -s) == Linux ]] || die 'The timer requires Linux systemd.'
[[ "$config_home" == /* ]] || die 'XDG_CONFIG_HOME must be an absolute path.'

quote_unit() {
    local value=$1
    [[ "$value" != *$'\n'* && "$value" != *$'\r'* ]] || die 'Unit paths cannot contain line breaks.'
    value=${value//\\/\\\\}
    value=${value//\"/\\\"}
    value=${value//%/%%}
    printf '"%s"' "$value"
}

render_timer() {
    cat <<EOF
# Managed by rift-unattended/scripts/install-timer.sh
[Unit]
Description=Check enrolled Rift unattended tasks every five minutes

[Timer]
OnCalendar=*-*-* *:0/5:00
AccuracySec=1s
Unit=$service

[Install]
WantedBy=timers.target
EOF
}

render_service() {
    local watch python paseo volta_home service_path exec_python exec_watch unit_path unit_volta
    watch="$(dirname -- "$(realpath -- "${BASH_SOURCE[0]}")")/watch.py"
    [[ -f "$watch" && -r "$watch" ]] || die "Cannot read $watch"
    python=$(type -P python3) || die 'python3 is unavailable.'
    volta_home=${VOLTA_HOME:-$HOME/.volta}
    paseo=$(type -P paseo || true)
    if [[ -z "$paseo" && -x "$volta_home/bin/paseo" ]]; then
        paseo="$volta_home/bin/paseo"
    fi
    [[ "$paseo" == /* && -x "$paseo" ]] || die 'Add the actual Paseo executable directory to PATH.'
    [[ "$python" == /* && -x "$python" ]] || die 'Add the actual Python executable directory to PATH.'
    service_path="$(dirname -- "$paseo"):/usr/local/bin:/usr/bin:/bin"
    exec_python=$(quote_unit "${python//\$/\$\$}") || exit 1
    exec_watch=$(quote_unit "${watch//\$/\$\$}") || exit 1
    unit_path=$(quote_unit "PATH=$service_path") || exit 1
    unit_volta=$(quote_unit "VOLTA_HOME=$volta_home") || exit 1
    cat <<EOF
# Managed by rift-unattended/scripts/install-timer.sh
[Unit]
Description=Check enrolled Rift unattended tasks and deliver alerts

[Service]
Type=oneshot
Environment=$unit_path
Environment=$unit_volta
ExecStart=$exec_python $exec_watch check --deliver
EOF
}

match_file() {
    local unit_path=$1 expected=$2
    if [[ -e "$unit_path" || -L "$unit_path" ]]; then
        [[ -f "$unit_path" && ! -L "$unit_path" ]] &&
            cmp -s -- "$unit_path" <(printf '%s\n' "$expected") ||
            die "Existing unit differs or is not a regular file: $unit_path"
    fi
}

check_effective_unit() {
    local unit=$1 allow_missing=$2 properties line fragment='' dropins=''
    local fragment_seen=false dropins_seen=false
    # Some systemctl versions return nonzero for a unit with no fragment.
    properties=$(systemctl --user show --all --property=FragmentPath --property=DropInPaths "$unit") || true
    while IFS= read -r line; do
        case "$line" in
            FragmentPath=*) fragment=${line#FragmentPath=}; fragment_seen=true ;;
            DropInPaths=*) dropins=${line#DropInPaths=}; dropins_seen=true ;;
        esac
    done <<< "$properties"
    [[ "$fragment_seen" == true && "$dropins_seen" == true ]] ||
        die "Could not read effective unit: $unit"
    [[ -z "$dropins" ]] || die "Existing drop-in for $unit: $dropins"
    if [[ -n "$fragment" ]]; then
        [[ "$fragment" == "$units/$unit" || "$fragment" -ef "$units/$unit" ]] ||
            die "Existing effective unit for $unit: $fragment"
    else
        [[ "$allow_missing" == true ]] || die "No effective unit loaded: $unit"
    fi
}

write_unit() {
    local unit=$1 content=$2
    [[ ! -e "$units/$unit" ]] || return 0
    printf '%s\n' "$content" > "$stage/$unit"
    ln -T -- "$stage/$unit" "$units/$unit"
}

readback() {
    local enabled active next
    enabled=$(systemctl --user is-enabled "$timer") || die "$timer is not enabled."
    active=$(systemctl --user is-active "$timer") || die "$timer is not active."
    [[ "$enabled" == enabled && "$active" == active ]] ||
        die "Unexpected timer state: $enabled / $active"
    next=$(systemctl --user show --property=NextElapseUSecRealtime --value "$timer")
    case "$next" in
        ''|n/a|N/A|0|'-'|infinity) die "$timer has no next trigger." ;;
    esac
    printf '%s\n' "$timer enabled active" "Next trigger: $next"
}

timer_text=$(render_timer)
if [[ "$mode" != --stop ]]; then
    service_text=$(render_service) || exit 1
fi
match_file "$units/$timer" "$timer_text"

if [[ "$mode" == --stop ]]; then
    [[ -f "$units/$timer" ]] || die "No owned timer at $units/$timer"
    check_effective_unit "$timer" false
    systemctl --user disable --now "$timer"
    printf '%s\n' "$timer disabled and stopped"
    exit 0
fi

match_file "$units/$service" "$service_text"
if [[ "$mode" == --dry-run ]]; then
    printf '%s\n\n' "$units/$service" "$service_text" "$units/$timer" "$timer_text"
    exit 0
fi

if [[ "$mode" == --install ]]; then
    check_effective_unit "$service" true
    check_effective_unit "$timer" true
    mkdir -p -- "$units"
    exec 9<"$units"
    flock -x 9
    match_file "$units/$service" "$service_text"
    match_file "$units/$timer" "$timer_text"
    if [[ ! -e "$units/$service" || ! -e "$units/$timer" ]]; then
        stage=$(mktemp -d -- "$units/.rift-unattended.XXXXXXXX")
        trap 'rm -f -- "$stage/$service" "$stage/$timer"; rmdir -- "$stage"' EXIT
        write_unit "$service" "$service_text"
        write_unit "$timer" "$timer_text"
    fi
    systemctl --user daemon-reload
    check_effective_unit "$service" false
    check_effective_unit "$timer" false
    if [[ $(systemctl --user is-enabled "$timer" 2>/dev/null || true) != enabled ||
          $(systemctl --user is-active "$timer" 2>/dev/null || true) != active ]]; then
        systemctl --user enable --now "$timer"
    fi
else
    [[ -f "$units/$service" && -f "$units/$timer" ]] || die "Unit files missing in $units"
    check_effective_unit "$service" false
    check_effective_unit "$timer" false
fi
readback
