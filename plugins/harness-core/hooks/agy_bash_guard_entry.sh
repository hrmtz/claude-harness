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

guard="$(dirname "$0")/bash_command_guard.sh"
exec 4<&0
# The guard's answer comes through a pipe, never a file: a write that fails
# (for example on a full disk) must not turn a deny into an empty "allow".
# Its exit status follows as the last line.
# The guard refuses on its own after 3s; the 3.5s backstop and the 4s read
# stay under agy's 5s hook kill, which would allow.
exec 3< <(
    set -m
    bash "$guard" <&4 &
    g=$!
    ( /bin/sleep 3.5; kill -KILL -- "-$g" ) >/dev/null 2>&1 &
    w=$!
    set +m
    wait "$g" 2>/dev/null
    rc=$?
    kill -KILL -- "-$w" 2>/dev/null
    printf '\n%s' "$rc"
)
exec 4<&-
IFS= read -r -d '' -t 4 reply <&3
[ $? -le 128 ] || deny "Bash guard timed out."
rc=${reply##*$'\n'}
answer=${reply%$'\n'*}
[ "$rc" = 0 ] || deny "Bash guard failed or timed out (status $rc)."
[ -z "$answer" ] && exit 0
answer=${answer%$'\n'}
# Exactly one deny object on one line, as lib.sh emit_deny writes it with jq -c.
re='^\{"decision":"deny","reason":"([^"\\]|\\.)+"\}$'
[[ $answer != *$'\n'* && $answer =~ $re ]] || deny "Bash guard gave no agy decision."
printf '%s\n' "$answer"
