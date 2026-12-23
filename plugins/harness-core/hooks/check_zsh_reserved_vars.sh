#!/usr/bin/env bash
# check_zsh_reserved_vars.sh — PreToolUse Write/Edit hook
#
# Detects assignments to zsh read-only reserved variables in shell scripts.
# Zsh silently crashes (or exits 1) when these variables are assigned:
#   - status   (= the actual crash culprit; caused 8h idle billing 2026-06-07)
#   - LINENO   (= read-only in zsh)
#   - PPID     (= read-only in zsh; zsh -c 'PPID=$(cmd)' → exit 1)
#   - HISTCMD  (= read-only in zsh)
#
# Safe alternatives: node_status / http_status / api_status / exit_code /
#                    lineno / ppid / hist_cmd etc.
#
# Skip if shebang is #!/bin/bash or #!/usr/bin/env bash (bash files are safe).
# Strip comment lines before pattern match (avoid false-positives from docs).
# Only matches bare assignment start: (^|space|;||&) + varname + =
# Compound names like node_status= or h_status= do NOT match.
#
# Layer: L2 structural (harness-time, AI-bypass-proof)
# Blocks (exit 2): naming a variable 'status=' is always a mistake in zsh context.
# Root incident: vastai watcher status=$(vastai show …) in zsh → silent crash → 8h idle

set -uo pipefail

source "$(dirname "$0")/lib.sh"

GUARD_NAME="zsh reserved-variable check"
READ_CAP=262144
read_write_guard_input "$READ_CAP"
if ! is_agy_hook; then
  tool=$(parse_tool_name_strict) ||
    refuse_tool "$GUARD_NAME could not read the tool name; refusing tool execution"
fi

# Scope: Write/Edit or Codex apply_patch only
[[ "$tool" == "Write" || "$tool" == "Edit" || "$tool" == "apply_patch" ]] || exit 0

# In scope: a path or content that fails to parse must not read as empty (#664).
if ! is_agy_hook; then
  { file_path=$(parse_tool_file_path_strict) && content=$(parse_tool_content_strict); } ||
    refuse_tool "$GUARD_NAME could not read the file path or content; refusing tool execution"
fi

# Scope: shell scripts only (.sh, .bash, .zsh, or no extension for unrecognised shebang)
if [[ -n "$file_path" ]]; then
  [[ "$file_path" =~ \.(sh|bash|zsh)$ ]] || exit 0
fi

[[ -n "$content" ]] || exit 0

if [[ "$tool" == "apply_patch" ]]; then
  # awk reads the here-string itself: an early exit cannot SIGPIPE a producer (#664).
  file_path=$(awk '/^\*\*\* (Add|Update) File: / { sub(/^\*\*\* (Add|Update) File: /, ""); print; exit }' \
    <<<"$content") || refuse_tool "$GUARD_NAME could not read the patch path; refusing tool execution"
  content=$(printf '%s\n' "$content" |
    sed -n 's/^+\([^+].*\)$/\1/p') ||
    refuse_tool "$GUARD_NAME could not read the patch content; refusing tool execution"
  # apply_patch often carries only a hunk, not the file shebang. Keep the
  # blocking zsh rail conservative under Codex to avoid false positives on bash
  # .sh files whose shebang is outside the patch.
  first_lines=$(printf '%s\n' "$content" | sed -n 1,5p) ||
    refuse_tool "$GUARD_NAME could not read the patch head; refusing tool execution"
  if [[ ! "$file_path" =~ \.zsh$ ]] && ! guard_grep "$first_lines" -E '^#!.*zsh'; then
    exit 0
  fi
fi

# Skip if explicit bash shebang (zsh reserved vars don't apply to bash)
first_line=${content%%$'\n'*}
if [[ "$first_line" == "#!/bin/bash"* || "$first_line" == "#!/usr/bin/env bash"* ]]; then
  exit 0
fi

# In scope but over the read cap: too large to check within the hook budget. Refuse
# instead of allowing it unchecked (#661).
if [[ "${HOOK_INPUT_OVER_CAP:-0}" == 1 ]]; then
  if is_agy_hook; then
    emit_deny "Input over $READ_CAP bytes is too large to check for zsh read-only variable assignments. Split the write."
  fi
  echo "🛑 zsh reserved-variable check: input over $READ_CAP bytes is too large to check (#661)."
  echo "   Split the write into smaller parts."
  exit 2
fi

# Strip comment lines before pattern match
# (prevents false-positives from doc comments like "# never use status=")
# grep -v exits 1 when every line is a comment (nothing left to check); 2 or more is an error.
clean=$(printf '%s\n' "$content" | grep -v '^[[:space:]]*#')
[ "$?" -le 1 ] || refuse_tool "$GUARD_NAME could not strip comment lines; refusing tool execution"

# Detect bare assignment to zsh read-only vars.
# Pattern: (start-of-line | whitespace | ; | | | &) followed by varname=
# This ensures compound names like node_status= or h_status= do NOT match.
RESERVED='(^|[[:space:]]|;|\||&&|&)(status|LINENO|PPID|HISTCMD)='
if is_agy_hook || [[ "$tool" == "apply_patch" ]]; then
  if guard_grep "$clean" -E "$RESERVED"; then
    emit_deny "zsh read-only variable assignment detected. Use exit_code, node_status or lineno instead."
  fi
  exit 0
fi
if guard_grep "$clean" -E "$RESERVED"; then
  # sed -n 1,5p reads to the end, unlike head (#664).
  matched=$(printf '%s\n' "$clean" | grep -E "$RESERVED" | sed -n 1,5p)
  echo "⚠️  zsh read-only variable assignment detected in ${file_path:-<content>}"
  echo "   The following variables are read-only in zsh — assigning them causes silent crash:"
  echo "     status, LINENO, PPID, HISTCMD"
  echo ""
  echo "   Matched line(s):"
  echo "$matched" | sed 's/^/     /'
  echo ""
  echo "   Use safe alternatives instead:"
  echo "     node_status=  http_status=  api_status=  exit_code="
  echo "     lineno=       ppid=         hist_cmd="
  echo ""
  echo "   Root incident: status=\$(vastai show …) in zsh watcher → silent crash → 8h idle billing (2026-06-07)"
  exit 2
fi

exit 0
