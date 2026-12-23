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
  actual="$(tail -n 4 "$LOG")"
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
