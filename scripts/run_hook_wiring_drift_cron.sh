#!/bin/bash
# Nightly local observer for Claude hook wiring drift (gh #186) and for stale
# agy plugin copies (gh #407). It reports only and never reinstalls anything.

set -u

REPO="${HARNESS_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
CHECKER="${HARNESS_HOOK_DRIFT_CHECKER:-$REPO/scripts/check_hook_wiring_drift.py}"
LOG="${HARNESS_HOOK_DRIFT_LOG:-$HOME/.local/log/hook_wiring_drift.log}"
DISCORD_CHANNEL="${HARNESS_HOOK_DRIFT_DISCORD_CHANNEL:-claude-harness}"
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
# h_timeout: macOS has no timeout(1) on that PATH, and the post must not hang.
source "$(dirname "${BASH_SOURCE[0]}")/../plugins/harness-core/lib/portable.sh"

mkdir -p "$(dirname "$LOG")"
worst=0

run_check() {
    local tag="$1" label="$2" checker="$3" status summary
    printf '%s start=%s\n' "$tag" "$(date -Iseconds)"
    python3 "$checker"
    status=$?
    printf '%s end=%s status=%s\n' "$tag" "$(date -Iseconds)" "$status"
    [ "$status" -le "$worst" ] || worst=$status

    if [ "$status" -ne 0 ] && [ -n "$DISCORD_CHANNEL" ] && command -v discord-bot >/dev/null 2>&1; then
        if [ "$status" -eq 1 ]; then
            summary="$label DRIFT detected"
        else
            summary="$label checker ERROR"
        fi
        h_timeout 15 discord-bot post "$DISCORD_CHANNEL" \
            "⚠️ $summary on $(hostname -s 2>/dev/null || printf host) — run scripts/$(basename "$checker"); see $LOG" \
            >/dev/null 2>&1 || true
    fi
}

run_check hook-wiring-drift "hook wiring" "$CHECKER"
run_check agy-plugin-drift "agy plugin hooks" "$REPO/scripts/check_agy_plugin_drift.py"

exit "$worst"
