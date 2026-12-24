#!/bin/bash
# uninstall-kimi-hooks.sh — remove the harness-kimi marker block from
# ~/.kimi-code/config.toml. Backs up before editing; validates the result
# parses as TOML before installing it. Honors KIMI_CODE_HOME.
#
# This only removes the native [[hooks]] wiring. The session-log scrubber cron
# (if installed) is a separate layer: plugins/harness-kimi/uninstall-kimi-scrubber.sh.

set -euo pipefail

if (( $# )); then
    usage="Usage: ${0##*/} [-h|--help]"
    if (( $# == 1 )) && [[ $1 == -h || $1 == --help ]]; then
        printf '%s\n' "$usage" \
            'With no arguments, remove the harness-kimi hook block from ~/.kimi-code/config.toml (honors KIMI_CODE_HOME).'
        exit 0
    fi
    printf '%s\n' "$usage" >&2
    exit 64
fi

KIMI_HOME="${KIMI_CODE_HOME:-$HOME/.kimi-code}"
CONFIG="$KIMI_HOME/config.toml"

MARK_BEGIN='# >>> harness-kimi hooks'

if [[ ! -f "$CONFIG" ]]; then
    echo "nothing to do: $CONFIG does not exist."
    exit 0
fi
if ! grep -qF "$MARK_BEGIN" "$CONFIG"; then
    echo "nothing to do: no harness-kimi hook block in $CONFIG."
    exit 0
fi

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")/scripts/lib" && pwd)"
bash "$LIB/kimi_python.sh" "$LIB/render_kimi_hooks.py" uninstall "$CONFIG"
