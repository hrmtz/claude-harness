#!/usr/bin/env bash
# check_early_check_timer.sh — PreToolUse Write/Edit hook
#
# Warns when a polling loop (bash or Python) is written WITHOUT a heartbeat call.
# Missing heartbeat = silent stall looks identical to normal progress.
# Root incident: shard2 watcher looped 8h with no alert (2026-06-07).
#
# Warn-only (exit 0): does NOT block. The goal is a nudge, not a gate.
# Blocking is handled by Fix A (check_zsh_reserved_vars.sh) for the zsh crash class.
#
# Detects:
#   bash/sh: while.*do | until.*do | watch -n [0-9]
#   python:  while True: ... time.sleep(N
#
# Heartbeat markers (any one is sufficient):
#   safety-rails-beat | discord_notify | discord-bot | _early_check_timer
#
# Comment-line bypass fix: strips comment lines BEFORE the heartbeat check
# so a comment like `# uses safety-rails-beat` cannot falsely satisfy the check.
#
# Layer: L2 structural (harness-time hook)
# Companion: templates/_watcher_template.sh (primary prevention — use this instead)

set -uo pipefail

source "$(dirname "$0")/lib.sh"

HOOK_INPUT=$(head -c 131072 || true)
tool=$(parse_tool_name)
file_path=$(parse_tool_file_path)

# Scope: Write/Edit or Codex apply_patch only
[[ "$tool" == "Write" || "$tool" == "Edit" || "$tool" == "apply_patch" ]] || exit 0

# Extract content being written/edited
content=$(parse_tool_content)
[[ -n "$content" ]] || exit 0

if [[ "$tool" == "apply_patch" ]]; then
    # awk reads the here-string itself: an early exit cannot SIGPIPE a producer (#664).
    file_path=$(awk '/^\*\*\* (Add|Update) File: / { sub(/^\*\*\* (Add|Update) File: /, ""); print; exit }' \
        <<<"$content")
    content=$(printf '%s\n' "$content" |
        sed -n 's/^+\([^+].*\)$/\1/p')
fi

# ============================================================
# Block A: bash/sh polling loop detection
# ============================================================
if [[ "$file_path" == *.sh || "$file_path" == *.bash ]]; then
    # Strip comment lines before pattern matching.
    # This prevents `# uses safety-rails-beat` from satisfying the heartbeat check.
    clean=$(grep -v '^[[:space:]]*#' <<<"$content")

    # Detect polling loop patterns
    if grep -qE 'while[[:space:]]+.+[[:space:]]do|until[[:space:]]+.+[[:space:]]do|watch[[:space:]]+-n[[:space:]]+[0-9]' <<<"$clean"; then
        # Check for heartbeat (on non-comment lines only)
        if ! grep -qE 'safety-rails-beat|discord_notify|discord-bot|_early_check_timer' <<<"$clean"; then
            if is_agy_hook; then emit_context PreToolUse "Add a heartbeat to the polling loop."; exit 0; fi
            echo "⚠️  polling loop in ${file_path:-<new file>} — add safety-rails-beat call inside the loop"
            echo "   Example: safety-rails-beat \"\$LABEL\" \"\$i\" \"\$TOTAL\" 2>/dev/null || true"
            echo "   See: claude-harness/templates/_watcher_template.sh for a complete starting point"
        fi
    fi
fi

# ============================================================
# Block B: Python polling loop detection
# ============================================================
if [[ "$file_path" == *.py ]]; then
    clean=$(grep -v '^[[:space:]]*#' <<<"$content")

    # Detect: while True: combined with time.sleep(N)
    if grep -qE 'while[[:space:]]+True[[:space:]]*:' <<<"$clean" && \
       grep -qE 'time\.sleep\([0-9]' <<<"$clean"; then
        # Check for heartbeat
        if ! grep -qE '_early_check_timer|safety-rails-beat' <<<"$clean"; then
            if is_agy_hook; then emit_context PreToolUse "Add a heartbeat to the polling loop."; exit 0; fi
            echo "⚠️  Python polling loop in ${file_path:-<new file>} — add _early_check_timer or safety-rails-beat call inside the loop"
            echo "   Example: from _early_check_timer import start_early_check; start_early_check(label)"
        fi
    fi
fi

exit 0
