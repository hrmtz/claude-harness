#!/usr/bin/env bash
# formation_suggest.sh — UserPromptSubmit hook
#
# Detects natural-language triggers in user prompts that imply a long-running
# peer-pane worker pattern, and injects a single keyword (`formation skill`) into
# Claude's context as a hint to invoke the formation skill.
#
# Trigger keywords are high-confidence worker-spawn phrasing such as
# "裏のお前", "裏のclaude", "裏でやって", etc.
#
# Modes:
#   FORMATION_SUGGEST_MODE=active  (default) — log + inject `formation skill`
#   FORMATION_SUGGEST_MODE=shadow            — log match only, no inject

set -uo pipefail

# Plugin caches install each plugin under its own versioned directory, so a
# source-tree-relative path into the sibling harness-core plugin does not exist
# at runtime. Keep the two small UserPromptSubmit helpers local: formation must
# remain independently installable and must not depend on another plugin's
# cache layout.
parse_prompt() {
  printf '%s' "${HOOK_INPUT:-}" \
    | jq -r '.prompt // .userPrompt // .user_prompt // .input // .content // .message // empty' \
      2>/dev/null \
    | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'
}

emit_context() {
  local event="$1" content="$2"
  jq -n --arg ctx "$content" --arg ev "$event" '{
    "hookSpecificOutput": {
      "hookEventName": $ev,
      "additionalContext": $ctx
    }
  }'
}

# Payload-sized variables must never be exported: an exported prompt over the
# 128 KiB per-string env limit makes every child fail with E2BIG (#418). lib
# helpers read the shell variable and pipe it to children on stdin.
set +a
export -n HOOK_INPUT 2>/dev/null || true
HOOK_INPUT=$(cat)

PROMPT="$(parse_prompt)"
[ -z "$PROMPT" ] && PROMPT="$HOOK_INPUT"
MODE="${FORMATION_SUGGEST_MODE:-active}"
LOG="${FORMATION_SUGGEST_LOG:-$HOME/.local/log/formation_suggest.log}"
mkdir -p "$(dirname "$LOG")"

# High-confidence triggers (mined from real user prompts):
#   group 1: 裏の/他の/別の/違う/もう一人の + claude/おまえ/お前/キミ/君
#   group 2: 裏で + やる/走らせる
#   group 3: 並行/並列 + claude/task/やる/走らせ
#   group 4: 別セッション/別 pane + claude/統合
#   group 5: direct keyword (formation skill / spawn worker)
TRIGGERS='(裏の|他の|別の|違う|もう一人の)(claude|おまえ|お前|キミ|君)|裏で(やっ|や[らり]|走らせ)|並[行列](で|して|に).*(claude|task|やる|走らせ)|別(セッション|pane).*(claude|統合)|formation skill|spawn.*worker'

if grep -qiE "$TRIGGERS" <<<"$PROMPT"; then
  ts="$(date '+%Y-%m-%d %H:%M:%S')"
  matched_phrase="$(grep -oiE "$TRIGGERS" <<<"$PROMPT" | sed -n 1p)"  # not head: no SIGPIPE (#664)
  printf '%s\tmode=%s\tmatched=%q\tprompt_excerpt=%q\n' \
    "$ts" "$MODE" "$matched_phrase" "${PROMPT:0:120}" >> "$LOG"

  if [[ "$MODE" == "active" ]]; then
    # Single-keyword inject. Claude sees it as additional context and triggers
    # the formation skill.
    emit_context "UserPromptSubmit" "formation skill"
  fi
fi

exit 0
