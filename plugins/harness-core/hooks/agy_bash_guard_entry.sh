#!/bin/bash
# agy-only entry for the Bash guard (#495).
#
# agy reads any nonzero exit from a PreToolUse hook as allow, so this always
# exits 0: with the guard's own agy decision when it gave one, silent when the
# guard allowed, and with agy's deny for anything else (nonzero exit, timeout,
# a non-agy answer, a missing guard or lib.sh, a broken jq).
# Only agy's registration reaches this file: the plugin's root hooks.json,
# which agy loads because of .antigravity-plugin/plugin.json. Claude, Codex,
# Kimi and Grok read hooks/hooks.json. So it never reads
# ANTIGRAVITY_CONVERSATION_ID or HARNESS_CHASSIS, and it needs neither jq nor
# the harness-hook dispatcher.

deny() {
    printf '{"decision":"deny","reason":"%s"}\n' "$1"
    exit 0
}

out=$(mktemp "${TMPDIR:-/tmp}/agy_bash_guard.XXXXXX") || deny "Bash guard could not start."
trap 'rm -f "$out"' EXIT

# The guard refuses on its own after 3s; this 4s backstop stays under agy's 5s
# hook kill, which would allow. Timers use /bin/sleep, as the guard does.
set -m
bash "$(dirname "$0")/bash_command_guard.sh" <&0 >"$out" &
guard=$!
( /bin/sleep 4; kill -KILL -- "-$guard" ) >/dev/null 2>&1 &
watcher=$!
set +m
wait "$guard" 2>/dev/null
rc=$?
kill -KILL -- "-$watcher" 2>/dev/null

[ "$rc" -eq 0 ] || deny "Bash guard failed or timed out (status $rc)."
[ -s "$out" ] || exit 0
answer=$(<"$out")
# Exactly one deny object as lib.sh emit_deny writes it with jq -c.
re='^\{"decision":"deny","reason":"([^"\\]|\\.)+"\}$'
[[ $answer =~ $re ]] && [ "$(wc -l <"$out")" -eq 1 ] || deny "Bash guard gave no agy decision."
printf '%s\n' "$answer"
