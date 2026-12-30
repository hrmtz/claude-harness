#!/usr/bin/env bash
# Verify the single text-injection primitive uses delayed double Enter.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
LOG="$(mktemp)"
PAYLOAD_LOG="$(mktemp)"
trap 'rm -f "$LOG" "$PAYLOAD_LOG"' EXIT

export TMUX="$LOG.socket,4242,0"
tmux() {
  [[ "$1" == -S && "$2" == "$LOG.socket" ]] || return 99
  shift 2
  printf 'tmux %s\n' "$*" >> "$LOG"
  case "${1:-}" in
    display-message) printf '0\n' ;;
    load-buffer) cat >"$PAYLOAD_LOG" ;;
    paste-buffer) [[ "${FAIL_PASTE:-0}" != "1" ]] ;;
    send-keys) [[ "${FAIL_ENTER:-0}" != "1" ]] ;;
  esac
}
sleep() { printf 'sleep %s\n' "$1" >> "$LOG"; }

# shellcheck source=/dev/null
source "$HERE/../lib/wake.sh"

assert_submit_contract() {
  local label="$1"
  local expected actual
  expected=$'sleep 0.4\ntmux send-keys -t %42 Enter\nsleep 0.5\ntmux send-keys -t %42 Enter'
  # The nudge reads pane state around the submit (#809); only keystrokes count.
  actual="$(grep -v -e " show-options " -e " capture-pane " "$LOG" | tail -n 4)"
  if [[ "$actual" != "$expected" ]]; then
    echo "FAIL: $label did not end with delayed double-submit" >&2
    printf 'actual:\n%s\n' "$actual" >&2
    exit 1
  fi
}

: > "$LOG"
tmux_send_submit %42 "mailbox message"
assert_submit_contract tmux_send_submit
[[ "$(cat "$PAYLOAD_LOG")" == "mailbox message" ]] || {
  echo "FAIL: raw submit payload changed" >&2
  exit 1
}

: >"$LOG"
tmux_send_nudge %42 parent-a 17 "pull with formation inbox"
assert_submit_contract tmux_send_nudge
[[ "$(cat "$PAYLOAD_LOG")" == \
  "[FORMATION-NUDGE from=parent-a seq=17] pull with formation inbox" ]] || {
  echo "FAIL: nudge lacks machine-readable parent attribution" >&2
  exit 1
}

: >"$LOG"
tmux_send_nudge %42 $'bad parent\nspoof' not-a-seq "pull"
[[ "$(cat "$PAYLOAD_LOG")" == \
  "[FORMATION-NUDGE from=badparentspoof seq=0] pull" ]] || {
  echo "FAIL: nudge attribution was not sanitized" >&2
  exit 1
}

if FAIL_PASTE=1 tmux_send_submit %42 "paste failure"; then
  echo "FAIL: tmux_send_submit hid a paste-buffer failure" >&2
  exit 1
else
  paste_failure_rc=$?
fi
[[ "$paste_failure_rc" -eq "$TMUX_SUBMIT_NOT_PASTED" ]] || {
  echo "FAIL: pre-paste failure was misclassified as non-retryable" >&2
  exit 1
}
grep -Fq 'tmux delete-buffer -b ' "$LOG" || {
  echo "FAIL: failed paste left its tmux buffer allocated" >&2
  exit 1
}

if FAIL_ENTER=1 tmux_send_submit %42 "submit failure"; then
  echo "FAIL: tmux_send_submit hid a post-paste submit failure" >&2
  exit 1
else
  submit_failure_rc=$?
fi
[[ "$submit_failure_rc" -eq "$TMUX_SUBMIT_PASTED_UNCONFIRMED" ]] || {
  echo "FAIL: post-paste submit failure was not classified as non-retryable" >&2
  exit 1
}

if declare -F wake_pane >/dev/null || declare -F wake_paste >/dev/null; then
  echo "FAIL: legacy raw/paste wake entrypoints are still exported" >&2
  exit 1
fi
if grep -Eq '^[[:space:]]*tmux send-keys -l' "$HERE/../lib/wake.sh"; then
  echo "FAIL: wake.sh still contains raw prompt text injection" >&2
  exit 1
fi

echo "test_wake_submit: 8/8 passed"

# Advance the bounded wait without sleeping. A single glyph is also a shell prompt.
sleep() { SECONDS=$((SECONDS + 10)); }
prompt=$'──────────\n❯\302\240 \n──────────'
dialog=$'❯ No, exit\n  Yes, I trust this folder\nenter to confirm · esc to cancel'
# This empty-editor hint looks like a draft. Suppress it in the launch settings.
suggestion=$'───── formation-x ─\n❯ Try "how does <filepath> work?"\n─────'
formation_tmux() {
  echo "$1" >>"$LOG"
  case "$1" in
    load-buffer) cat >/dev/null ;;
    capture-pane)
      if [[ "$(grep -c '^capture-pane$' "$LOG")" == "$block_at" ]]; then
        printf '%s\n' "$dialog"
      else
        printf '%s\n' "$shown"
      fi ;;
  esac
}
block_at=0
for shown in "$prompt" '│ >' $'│ > Try "help"   │'; do
  tmux_wait_prompt %42 claude || { echo 'FAIL: missed editor' >&2; exit 1; }
done
for shown in '❯' '❯ Trust and continue' "$dialog" "$suggestion" "$prompt"$'\nDo you want to proceed?\n❯ 1. Yes' \
             "$prompt"$'\nenter to confirm · esc to cancel' "$prompt"$'\nEnter to select' \
             $'│ >\nThis tool requires approval' $'│ >\nApproval required' 'starting'; do
  if tmux_wait_prompt %42 claude; then echo 'FAIL: unsafe editor match' >&2; exit 1; fi
done
shown="$prompt"
if tmux_wait_prompt %42 kimi; then echo 'FAIL: Claude prompt matched Kimi' >&2; exit 1; fi
echo 'PASS: 3/3 input boxes, 11/11 dialogs and unrelated screens'

# The screen can change during copy-mode cancellation, paste or either delay.
for block_at in 1 2 3; do
  : >"$LOG"
  rc=0
  tmux_send_submit %42 'Formation bootstrap. test' claude || rc=$?
  [[ "$rc" == "$((block_at == 1 ? 10 : 11))" &&
     "$(grep -c '^paste-buffer$' "$LOG")" == "$((block_at > 1))" &&
     "$(grep -c '^send-keys$' "$LOG")" == "$((block_at == 3))" ]] || {
    echo "FAIL: unsafe bootstrap at capture $block_at" >&2
    exit 1
  }
done
echo 'PASS: 3/3 dialogs opening just before paste or Enter stopped input'

# #809 (A): a nudge pasted while a Claude Code turn runs is folded into that
# turn as a queued message and never starts its own turn. (B): on chichibu a
# paste into an idle pane once vanished. Synthetic pane captures.
idle_screen=$'● done\n\n────────\n❯\302\240\n────────\n  ⏵⏵ bypass permissions on (shift+tab to cycle)'
busy_screen=$'✻ Working… (12s)\n────────\n❯\302\240\n────────\n  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt'
queued_screen=$'────────\n❯\302\240Press up to edit queued messages\n────────\n  ⏵⏵ bypass permissions on (shift+tab to cycle)'
draft_screen=$'────────\n❯\302\240[FORMATION-NUDGE from=parent-a seq=17] pull\n────────\n  ⏵⏵ bypass permissions on (shift+tab to cycle)'
other_draft=$'────────\n❯\302\240[FORMATION-NUDGE from=parent-a seq=16] pull\n────────\n  ⏵⏵ bypass permissions on (shift+tab to cycle)'
# Quoted transcript text far above the footer is not a running turn.
old_text=$'the footer said esc to interrupt\n1\n2\n3\n4\n5\n6\n7\n8\n'"$idle_screen"
sleep() { SECONDS=$((SECONDS + 1)); }
formation_tmux() {
  echo "$1" >>"$LOG"
  case "$1" in
    load-buffer) cat >/dev/null ;;
    show-options) printf '%s\n' "$fake_cli" ;;
    capture-pane)
      local pastes captures
      pastes="$(grep -c '^paste-buffer$' "$LOG")"
      captures="$(grep -c '^capture-pane$' "$LOG")"
      local since; since="$(sed -n '/^paste-buffer$/,$p' "$LOG" | grep -c '^capture-pane$')"
      if (( pastes >= 2 )); then printf '%s\n' "${second:-$landed}"
      elif (( pastes == 1 && since <= ${slow:-0} )); then printf '%s\n' "$idle_screen"
      elif (( pastes == 1 )); then printf '%s\n' "$landed"
      elif (( captures <= busy_for )); then printf '%s\n' "$busy"
      else printf '%s\n' "$idle_screen"; fi ;;
  esac
}
nudge_case() {  # <label> <want-rc> <want-pastes>
  : >"$LOG"
  local rc=0
  tmux_send_nudge %42 parent-a 17 "pull" || rc=$?
  [[ "$rc" == "$2" && "$(grep -c '^paste-buffer$' "$LOG")" == "$3" ]] || {
    echo "FAIL: $1 (rc=$rc pastes=$(grep -c '^paste-buffer$' "$LOG"))" >&2
    exit 1
  }
}
fake_cli=claude busy="$busy_screen" landed="$busy_screen" second=""
busy_for=3 nudge_case 'claude nudge waits out a running turn' 0 1
[[ "$(grep -n '^paste-buffer$' "$LOG" | cut -d: -f1)" -gt "$(grep -n '^capture-pane$' "$LOG" | sed -n 5p | cut -d: -f1)" ]] || {
  echo 'FAIL: pasted before two idle captures' >&2; exit 1; }
busy_for=99 nudge_case 'pane busy past the wait' "$TMUX_SUBMIT_BUSY" 0
grep -q '^load-buffer$' "$LOG" && { echo 'FAIL: busy pane got a buffer' >&2; exit 1; }
busy_for=99 FORMATION_INJECT_IDLE_WAIT_S=0 nudge_case 'busy pane with no wait' "$TMUX_SUBMIT_BUSY" 0
# One poll reads the pane twice (dialog check, footer check); no second poll.
[[ "$(grep -c '^capture-pane$' "$LOG")" -le 2 ]] || { echo 'FAIL: a sweep waited on a busy pane' >&2; exit 1; }
busy="$queued_screen" busy_for=99 nudge_case 'queued-message banner is busy' "$TMUX_SUBMIT_BUSY" 0
fake_cli=codex busy=$'› \n  esc to interrupt' busy_for=99 nudge_case 'busy codex pane' "$TMUX_SUBMIT_BUSY" 0
fake_cli=kimi busy="$busy_screen" busy_for=99 landed="$idle_screen" nudge_case 'kimi keeps the old behavior' 0 1
fake_cli=claude busy="$old_text" busy_for=99 nudge_case 'old text above the footer' 0 1
fake_cli=claude busy_for=0
# Landed: a turn started, or the text shows (draft or submitted). Never resend.
landed="$busy_screen" nudge_case 'turn started' 0 1
landed="$draft_screen" nudge_case 'text left as a draft' 0 1
landed=$'❯ [FORMATION-NUDGE from=parent-a seq=17] pull\n\n● Reading the inbox\n'"$idle_screen" nudge_case 'submitted text above the prompt' 0 1
landed=$'────────\n❯\302\240[Pasted text #1 +3 lines]\n────────' nudge_case 'collapsed paste' 0 1
# A loaded host can take seconds to draw the paste: wait, do not resend.
slow=3 landed="$busy_screen" nudge_case 'slow pane draws the turn late' 0 1
landed="$idle_screen" second="$busy_screen" nudge_case 'vanished once, second landed' 0 2
landed="$idle_screen" second="" nudge_case 'vanished twice' "$TMUX_SUBMIT_NOT_LANDED" 2
landed="$other_draft" second="" nudge_case 'another seq on screen is not this nudge' "$TMUX_SUBMIT_NOT_LANDED" 2
fake_cli=kimi landed="$idle_screen" nudge_case 'unknown screen counts as landed' 0 1
# An Enter would answer an approval dialog: never paste or resend into one.
approval=$'Do you want to proceed?\n❯ 1. Yes\n  2. No\n\nEsc to cancel'
fake_cli=claude busy="$approval" busy_for=99 nudge_case 'dialog before the paste' "$TMUX_SUBMIT_BUSY" 0
fake_cli=codex busy="$approval" busy_for=99 nudge_case 'codex dialog before the paste' "$TMUX_SUBMIT_BUSY" 0
fake_cli=claude busy_for=0 landed="$approval" second="" nudge_case 'dialog after the paste is not resent' 0 1
echo 'PASS: 20/20 busy, idle, slow, dialog and landed panes (#809)'

# A peer may press Enter again only on its own complete, single-line draft.
binding='4242|%42|0|0|worker|codex'
nudge='[FORMATION-NUDGE from=peer seq=12] read formation inbox'
formation_tmux() {
  [[ "$1" == display-message && "$*" == *'capture-pane -p -e '* ]] || return 1
  printf '%s|%s\n%s\n%s%s\n%s\n%s\n' "$binding" "$fake_cursor" "$top" "$prefix" "$editor" "$bottom" "$footer"
}
fake_cursor='1|2|1' top='────────' bottom='────────' prefix='› '
peer_state() {
  local editor="$1" footer="$2"
  [[ "$(_claude_seed_state %42 "$nudge" "$binding")" == "$3" ]] || {
    echo "FAIL: expected peer editor state $3" >&2
    exit 1
  }
}
peer_state "" "" empty
peer_state "$nudge" "" draft
peer_state "$nudge!" "" non-empty
peer_state "$nudge"$'\n  more' "" unknown
peer_state "$nudge" "enter to confirm" dialog
peer_state "" "esc to interrupt" submitted
echo 'PASS: 6/6 peer editor checks on Codex'

# Same SGR and cursor positions as idle Codex and Claude, synthetic text.
hint=$'\033[2mExample hint\033[0m'
top=$'\033[38;2;128;128;128m────────'
bottom="$top"
prefix=$'\033[1m\033[39m›\033[0m '
peer_state "$hint" "" empty
peer_state "Example hint" "" non-empty
peer_state "$nudge" "" draft
binding='4242|%42|0|0|worker|claude'
top=$'\033[38;5;244m───── example ─'
bottom=$'\033[38;5;244m────────'
prefix=$'\033[39m❯\302\240'
peer_state "$hint" "" empty
peer_state "Example hint" "" non-empty
peer_state "draft$hint" "" non-empty
peer_state "${hint}draft" "" non-empty
peer_state $'\033[38;5;244mExample hint\033[0m' "" non-empty
fake_cursor='0|2|1' peer_state "$hint" "" non-empty
fake_cursor='1|3|1' peer_state "$hint" "" non-empty
fake_cursor='1|2|2' peer_state "$hint" "" non-empty
peer_state "$hint" $'enter to \033[1mconfirm\033[0m' dialog
peer_state "$hint" $'esc to \033[1minterrupt\033[0m' submitted
dim_nudge=$'\033[2m'"$nudge"$'\033[0m'
peer_state "$dim_nudge" "" unknown
fake_cursor='1|12|1' peer_state "$dim_nudge" "" unknown
fake_cursor='0|2|1' peer_state "$dim_nudge" "" unknown
echo 'PASS: idle hints require a fully dim row at the first input cell'
