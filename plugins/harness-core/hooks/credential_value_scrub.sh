#!/bin/bash
# PostToolUse shape scrub, independent of the known-value HMAC manifest.
HERE=$(cd "$(dirname "$0")" && pwd)
source "$HERE/lib.sh"

# Keep the unbounded tool payload out of the subprocess environment (E2BIG).
HOOK_INPUT=$(cat)
export -n HOOK_INPUT
JSONL=$(active_jsonl)
[ -f "$JSONL" ] || exit 0

RESULT=$(printf '%s' "$HOOK_INPUT" | python3 "$HERE/credential_value_scrub.py" "$JSONL") || {
    hook_log "credential_value_scrub" "shape scan incomplete"
    emit_context "PostToolUse" "Credential shape scan incomplete. Review this tool output."
    exit 0
}
[ -n "$RESULT" ] || exit 0
LEAK_REPLACED=$(jq -r '.replaced' <<<"$RESULT")
LEAK_SUMMARY=$(jq -r '.kinds | join(", ")' <<<"$RESULT")
LEAK_PG_ROLES=$(jq -r '.roles[]' <<<"$RESULT")
hook_log "credential_value_scrub" "shape matches ($LEAK_SUMMARY), replacements=$LEAK_REPLACED"
if [ "$LEAK_REPLACED" -eq 0 ]; then
    emit_context "PostToolUse" "Credential-shaped output detected. No transcript replacement was confirmed."
    exit 0
fi

# Step 2 (issue) — fire the follow-up DETACHED so gh latency never blocks this
# hook. setsid + </dev/null + redirected fds = fully decoupled from the hook
# process group; it self-dedups and is fail-safe. We do NOT wait on it.
SESSION_ID=$(printf '%s' "$HOOK_INPUT" | jq -r '.session_id // .sessionId // empty' 2>/dev/null)
FOLLOWUP="$(dirname "$0")/credential_leak_followup.sh"
if [ -f "$FOLLOWUP" ]; then
    LEAK_SOURCE="value_scrub" \
    LEAK_DETAIL="$LEAK_SUMMARY" \
    LEAK_REPLACED="$LEAK_REPLACED" \
    LEAK_TRANSCRIPT="$(jq -r '.transcript' <<<"$RESULT")" \
    LEAK_SESSION_ID="$SESSION_ID" \
        setsid bash "$FOLLOWUP" </dev/null >/dev/null 2>&1 &
fi

# Step 4 (rotate) — SOURCE-TRUST gated (gh #41 refine, supersedes the blanket
# human-ack which killed autonomous response). The self-DoS root is not "auto"
# but the TRIGGER SOURCE: a DSN-shaped string in attacker-controllable output
# (curl/WebFetch/MCP response, peer mailbox body, transcript) must never auto-
# rotate the configured backend. We classify the PRODUCING COMMAND's trust here and pass
# it to autorotate, which hard-blocks untrusted sources, auto-rotates trusted
# ones, and falls back to a human-ack only for ambiguous sources.
# Source-trust classification (gh #41, shared lib fn). AUTO requires a
# positively-identified trusted-op (allowlist); untrusted/ambiguous never auto
# without a human ack — so a denylist-evading external fetch cannot reach auto.
CMD_TEXT=$(printf '%s' "$HOOK_INPUT" | jq -r '.tool_input.command // .toolInput.command // empty' 2>/dev/null)
# Only shell tools can vouch for the producing command. Other tool inputs
# may contain arbitrary fields named "command".
case "$(parse_tool_name)" in
    Bash|Shell|exec_command|functions.exec_command|run_terminal_command)
        LEAK_TRUST=$(classify_leak_trust "$CMD_TEXT") ;;
    *) LEAK_TRUST=untrusted ;;
esac
AUTOROTATE="$(dirname "$0")/autorotate_leaked_cred.sh"
if [ -f "$AUTOROTATE" ]; then
    for r in $(printf '%s' "$LEAK_PG_ROLES" | tr ' ' '\n' | sort -u); do
        [ -z "$r" ] && continue
        LEAK_ROLE="$r" LEAK_CLASS="pg_dsn" LEAK_SESSION_ID="$SESSION_ID" \
        LEAK_TRUST="$LEAK_TRUST" \
            setsid bash "$AUTOROTATE" </dev/null >/dev/null 2>&1 &
    done
fi

# Step 3 (resume) — terse context: the leak is ALREADY neutralized + logged,
# so Claude should keep going rather than stop to do manual cleanup.
LOCAL_ISSUE_REPO_FILE="$HOME/.claude/config/credential-leak-issue-repo"
LOCAL_ISSUE_REPO=""
if [ -f "$LOCAL_ISSUE_REPO_FILE" ] && [ ! -L "$LOCAL_ISSUE_REPO_FILE" ]; then
    # 行末の違いで判定が割れないよう、他 2 つの reader と同じ扱いにする。
    # read は改行なし EOF で値を入れたうえで非ゼロを返すため、戻り値で分岐すると
    # 読めた値を捨ててしまう。判定は slug の regex に任せる。
    IFS= read -r LOCAL_ISSUE_REPO < "$LOCAL_ISSUE_REPO_FILE" || :
    LOCAL_ISSUE_REPO="${LOCAL_ISSUE_REPO%$'\r'}"
    printf '%s' "$LOCAL_ISSUE_REPO" | grep -qE '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$' || LOCAL_ISSUE_REPO=""
fi
ISSUE_REPO=""
if [ "${HARNESS_CREDENTIAL_LEAK_ISSUES:-0}" = "1" ] && [ -n "${CREDENTIAL_LEAK_ISSUE_REPO:-}" ]; then
    ISSUE_REPO="$CREDENTIAL_LEAK_ISSUE_REPO"
elif [ -n "$LOCAL_ISSUE_REPO" ]; then
    ISSUE_REPO="$LOCAL_ISSUE_REPO"
fi
if [ -n "$ISSUE_REPO" ]; then
    LAST_ISSUE_REF=$(cat "$HOME/.claude/state/credential_scrub/last_issue" 2>/dev/null)
    ISSUE_REF=""
    case "$LAST_ISSUE_REF" in
        "${ISSUE_REPO}#"*) ISSUE_REF=" (tracked in ${LAST_ISSUE_REF})" ;;
    esac
    INCIDENT_STATUS="incident recorded locally; incident issue filing is enabled${ISSUE_REF}"
else
    INCIDENT_STATUS="incident recorded in the local append-only log; incident issue filing is disabled"
fi
if [ -n "${HARNESS_AUTOROTATE_SCRIPT:-}" ] && [ -f "${HARNESS_AUTOROTATE_SCRIPT:-}" ]; then
    ROTATION_STATUS="rotation is SOURCE-TRUST gated — a trusted-source leak auto-rotates, an untrusted-source one (external fetch / mailbox / transcript) is REFUSED, an ambiguous one awaits a human ack"
else
    ROTATION_STATUS="autorotation is disabled; set HARNESS_AUTOROTATE_SCRIPT to an audited runbook to enable SOURCE-TRUST-gated rotation"
fi
MSG="⚠️  credential leak detected: transcript sanitized in-place; ${INCIDENT_STATUS}. Transcript is safe to continue. NOTE: ${ROTATION_STATUS}."
if [ "$(jq -r '.complete' <<<"$RESULT")" != true ]; then
    MSG="Credential-shaped output detected. Some replacements were confirmed, but other output matches could not be located in the transcript. Review this tool output."
fi
emit_context "PostToolUse" "$MSG"
