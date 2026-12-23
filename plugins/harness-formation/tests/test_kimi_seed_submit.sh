#!/usr/bin/env bash
# Verify Kimi bootstrap retries a seed erased during first-session startup.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT

PASTE_COUNT=0
export TMUX="$LOG.socket,4242,0"
tmux() {
  [[ "$1" == -S && "$2" == "$LOG.socket" ]] || return 99
  shift 2
  printf 'tmux %s\n' "$*" >> "$LOG"
  case "${1:-}" in
    display-message) printf '0\n' ;;
    load-buffer) cat >/dev/null ;;
    paste-buffer) PASTE_COUNT=$((PASTE_COUNT + 1)) ;;
    capture-pane)
      if [[ "$PASTE_COUNT" -ge 2 ]]; then
        printf 'Session: session_retry_succeeded\n'
      else
        printf 'Session:\nNo session yet\n│ >\n'
      fi
      ;;
  esac
}
sleep() { :; }

# shellcheck source=/dev/null
source "$HERE/../lib/wake.sh"

FORMATION_KIMI_SEED_ATTEMPTS=3
FORMATION_KIMI_SEED_CONFIRM_CHECKS=1
tmux_send_kimi_bootstrap %42 "Formation bootstrap. test seed"

[[ "$PASTE_COUNT" -eq 2 ]] || {
  echo "FAIL: vanished first seed was not pasted exactly once more" >&2
  exit 1
}
[[ "$(grep -c 'paste-buffer' "$LOG")" -eq 2 ]] || {
  echo "FAIL: unexpected Kimi paste count" >&2
  exit 1
}

# In a small pane the Session line is gone. A draft must not count as submitted.
shown='❯ Formation bootstrap. test seed'
tmux() {
  shift 2
  case "$1" in
    capture-pane) printf '%s\n' "${displayed:-│ >}" ;;
    load-buffer) cat >/dev/null ;;
    paste-buffer) displayed="$shown" ;;
  esac
}
displayed=''
tmux_send_kimi_bootstrap %42 "Formation bootstrap. test seed" || {
  echo "FAIL: submitted message without a Session line was not confirmed" >&2
  exit 1
}
shown='│ > Formation bootstrap. test seed'
displayed=''
if tmux_send_kimi_bootstrap %42 "Formation bootstrap. test seed"; then
  echo "FAIL: unsent draft was confirmed" >&2
  exit 1
fi

# Kimi 2.10.2 draws an indented box. Retry failed captures until it appears.
captures="$(mktemp)"
trap 'rm -f "$LOG" "$captures"' EXIT
tmux() { echo >>"$captures"; [[ "$(wc -l <"$captures")" -ge 3 ]] && printf ' │ >%154s│\n' ''; }
if ! tmux_wait_prompt %42 kimi || [[ "$(wc -l <"$captures")" -ne 3 ]]; then
  echo "FAIL: prompt wait gave up on a failed capture" >&2
  exit 1
fi
tmux() { echo '   ❯ Trust and continue'; }
rc=0
_tmux_bootstrap_ready %42 kimi || rc=$?
[[ "$rc" == 2 ]] || { echo "FAIL: Kimi trust choice was not refused" >&2; exit 1; }

echo "test_kimi_seed_submit: 6/6 passed"
