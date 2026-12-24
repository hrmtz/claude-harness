#!/bin/bash
# agy-only size gate and watchdog for the nine guards outside the #495 Bash entry.
#
# agy reads any nonzero exit, timeout or invalid JSON from a PreToolUse hook as
# allow, so this always exits 0: silent for a clean guard allow, the deny JSON
# for a guard deny, and a fixed deny for anything else. agy_guard_entry.py
# runs the guard and judges its answer; this wrapper denies when that check is
# missing, fails, hangs or prints anything but its one-line verdict.
# Only agy's registration reaches this file: the plugin's root hooks.json,
# which agy loads because of .antigravity-plugin/plugin.json. Claude, Codex,
# Kimi and Grok read hooks/hooks.json. So it never reads
# ANTIGRAVITY_CONVERSATION_ID or HARNESS_CHASSIS, and it needs neither jq nor
# the harness-hook dispatcher.

# A fixed interpreter: a python3 earlier on PATH does not decide the verdict.
PY=/usr/bin/python3

deny() {
    printf '{"decision":"deny","reason":"%s"}\n' "$1"
    exit 0
}

exec 4<&0
# A pipe, never a file: a failed write must not leave an empty "allow".
# The check runs as a job in its own process group, and the guard stays in
# that group; the check's pid comes first, its exit status last. A watchdog
# kills the group 3.6 s after this fork, interpreter start-up included, so the
# reply ends and nothing outlives the hook even if the check hangs; agy kills
# hooks at 5 s. Nothing in here holds agy's stdout or stderr: only this wrapper
# writes to them, so agy sees EOF when it exits.
exec 3< <(
    exec 2>/dev/null
    set -m
    "$PY" -IBS "$(dirname "$0")/agy_guard_entry.py" "$@" <&4 &
    check=$!
    echo "$check"
    { sleep 3.6; kill -KILL -- "-$check"; } >/dev/null 2>&1 &
    dog=$!
    wait "$check"
    status=$?
    kill -KILL -- "-$dog" 2>/dev/null
    printf '\n%s' "$status"
)
exec 4<&-
IFS= read -r -d '' -t 4 reply <&3
[ $? -le 128 ] && [ -n "$reply" ] || deny "Guard timed out."
kill -KILL -- "-${reply%%$'\n'*}" 2>/dev/null
reply=${reply#*$'\n'}
[ "${reply##*$'\n'}" = 0 ] || deny "Guard check failed."
reply=${reply%$'\n'*}
reply=${reply%$'\n'}
case "$reply" in
    *$'\n'*) deny "Guard check gave no verdict." ;;
    allow) exit 0 ;;
    "deny {"*"}") printf '%s\n' "${reply#deny }" ;;
    *) deny "Guard check gave no verdict." ;;
esac
# agy-guard-entry-end
