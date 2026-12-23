#!/bin/bash
# agy-only entry for the Bash guard (#495).
#
# agy reads any nonzero exit, timeout or invalid JSON from a PreToolUse hook as
# allow, so this always exits 0: silent for a clean guard allow, the deny JSON
# for a guard deny, and a fixed deny for anything else. agy_bash_guard_entry.py
# runs the guard and judges its answer; this wrapper denies when that check is
# missing, fails, hangs or prints anything but its one-line verdict.
# Only agy's registration reaches this file: the plugin's root hooks.json,
# which agy loads because of .antigravity-plugin/plugin.json. Claude, Codex,
# Kimi and Grok read hooks/hooks.json. So it never reads
# ANTIGRAVITY_CONVERSATION_ID or HARNESS_CHASSIS, and it needs neither jq nor
# the harness-hook dispatcher.

deny() {
    printf '{"decision":"deny","reason":"%s"}\n' "$1"
    exit 0
}

exec 4<&0
# A pipe, never a file: a failed write must not leave an empty "allow".
# The check's exit status follows as the last line. The 4 s read stays under
# agy's 5 s hook kill; the check bounds the guard at 3.5 s itself.
exec 3< <(python3 -IBS "$(dirname "$0")/agy_bash_guard_entry.py" <&4; printf '\n%s' "$?")
exec 4<&-
IFS= read -r -d '' -t 4 reply <&3
[ $? -le 128 ] || deny "Bash guard timed out."
[ "${reply##*$'\n'}" = 0 ] || deny "Bash guard check failed."
reply=${reply%$'\n'*}
reply=${reply%$'\n'}
case "$reply" in
    *$'\n'*) deny "Bash guard check gave no verdict." ;;
    allow) exit 0 ;;
    "deny {"*"}") printf '%s\n' "${reply#deny }" ;;
    *) deny "Bash guard check gave no verdict." ;;
esac
