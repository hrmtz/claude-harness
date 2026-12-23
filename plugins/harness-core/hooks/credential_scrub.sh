#!/bin/bash
# Unified credential scrubber (= revision after dual-magi round 1)
# Handles PostToolUse and PostToolUseFailure. Sources lib.sh for
# canonical hook semantics (transcript_path, parse_tool_output, hook_log).
#
# Operational kill switch: touch ~/.claude/hooks/credential_scrub.disabled
# JSON manifests need only Python's standard library. YAML and blake3 are optional.
# A failed scan warns the caller and writes a log entry without blocking the CLI.

# NOTE: no `set -e` — we want fail-safe semantics, not error propagation.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ----------------------------------------------------------------------------
# Operational kill switch
# ----------------------------------------------------------------------------
if [ -f "$HOME/.claude/hooks/credential_scrub.disabled" ]; then
    exit 0
fi

# Payload-sized variables must never be exported: an inherited export attribute
# (or set -a) would put them back into every child env and hit E2BIG.
set +a
export -n HOOK_INPUT TOOL_OUTPUT input 2>/dev/null || true

# Read stdin once into HOOK_INPUT (lib.sh helpers prefer this over re-reading stdin)
HOOK_INPUT=$(cat)

# Python, jq or lib.sh itself may be unavailable. Keep this fallback self-contained.
scan_failed() {
    local state="$HOME/.claude/state/credential_scrub" logs="$HOME/.claude/state/hook_logs"
    local event=PostToolUse msg="credential_scrub: scan FAILED. A credential may remain in the transcript."
    [ -f "$state/salt.bin" ] || exit 0
    compgen -G "$state/manifest/*.scrub.json" >/dev/null ||
        compgen -G "$state/manifest/*.scrub.yaml" >/dev/null || exit 0
    (umask 077; mkdir -p "$logs"; printf '[credential_scrub] scan FAILED: %s\n' "$1" >> "$logs/hooks.log")
    if [[ -n "${ANTIGRAVITY_CONVERSATION_ID:-}" || "$HOOK_INPUT" == *'"toolCall"'* ]]; then
        printf '{"overwriteResult":"%s"}\n' "$msg"
    else
        [[ "$HOOK_INPUT" =~ \"hook_event_name\"[[:space:]]*:[[:space:]]*\"PostToolUseFailure\" ]] &&
            event=PostToolUseFailure
        printf '{"hookSpecificOutput":{"hookEventName":"%s","additionalContext":"%s"}}\n' "$event" "$msg"
    fi
    exit 0
}

command -v python3 >/dev/null && command -v jq >/dev/null || scan_failed "missing python3 or jq"
# shellcheck source=/dev/null
source "$HERE/lib.sh" || scan_failed "missing lib.sh"
normalize_hook_surrogates

# Resolve canonical inputs via lib.sh
TRANSCRIPT_PATH=$(active_jsonl)
TOOL_OUTPUT=$(parse_tool_output) || scan_failed "cannot parse tool output"

if [ -z "$TRANSCRIPT_PATH" ] || [ ! -f "$TRANSCRIPT_PATH" ]; then
    [ -z "$TOOL_OUTPUT" ] || scan_failed "no transcript"
    hook_log "credential_scrub" "no transcript_path resolved; skip"
    exit 0
fi

export CREDENTIAL_SCRUB_TRANSCRIPT="$TRANSCRIPT_PATH"
if is_agy_hook; then
    # Only the error is available. A file write or the error itself can
    # exceed the per-variable environment limit.
    [ -n "$TOOL_OUTPUT" ] || exit 0
    CREDENTIAL_SCRUB_RAW_INPUT=$(_hook_input | jq -c '{conversationId,hookEventName}')
    export CREDENTIAL_SCRUB_RAW_INPUT
    printf '%s' "$TOOL_OUTPUT" | python3 "$HERE/credential_scrub.py" --stdin || scan_failed "python3 failed"
    exit 0
fi

# H8 (round 2): lib.sh's parse_tool_output emits .tool_response.content as raw
# JSON when content is an array (= multi-part assistant message). Pass the raw
# HOOK_INPUT to Python so it can do its own deep-text extraction (recursive
# .content[].text walk) without modifying lib.sh which is shared across hooks.
# Pass both through pipes, not the environment: one env string is capped at
# 128 KiB on Linux, and a large Read (image, big file) made exec fail with
# E2BIG so the scan silently failed open.
python3 "$HERE/credential_scrub.py" --fds \
    3< <(printf '%s' "$HOOK_INPUT") 4< <(printf '%s' "$TOOL_OUTPUT") || scan_failed "python3 failed"
