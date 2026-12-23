# Shared PreToolUse input and refusal for the two shell preflight gates.
HOOK_INPUT=$(cat)
here=$(dirname "${BASH_SOURCE[0]}")
if [[ -f "$here/../../harness-core/hooks/lib.sh" ]]; then
    source "$here/../../harness-core/hooks/lib.sh"
elif [[ -f "$here/lib.sh" ]]; then
    source "$here/lib.sh"  # flat Claude hook installation
fi

if declare -F is_agy_hook >/dev/null && is_agy_hook; then
    CMD=$(parse_tool_command_strict) || emit_deny "Invalid preflight command."
    parse_tool_cwd || emit_deny "Invalid preflight working directory."
    if [ -n "$CWD" ]; then cd -- "$CWD" || emit_deny "Preflight working directory unavailable."; fi
    refuse_preflight() { emit_deny "$(cat)"; }
else
    # Rails also ships standalone. Keep other hosts' stderr / exit 2 contract.
    if [[ -n "${ANTIGRAVITY_CONVERSATION_ID:-}" ]]; then
        printf '%s\n' '{"decision":"deny","reason":"Install harness-core alongside harness-rails."}'
        exit 0
    fi
    TOOL_NAME=$(echo "$HOOK_INPUT" | jq -r '.tool_name // .toolName // ""' 2>/dev/null || true)
    case "$TOOL_NAME" in Bash|Monitor|monitor|run_terminal_command) ;; *) exit 0 ;; esac
    CMD=$(echo "$HOOK_INPUT" | jq -r '.tool_input.command // .toolInput.command // ""' 2>/dev/null || true)
    refuse_preflight() { cat >&2; exit 2; }
fi
[ -n "$CMD" ] || exit 0
