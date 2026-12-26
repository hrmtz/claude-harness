#!/bin/bash
# After an operator restore lowers the mailbox counter, the mail badge and the
# inbox cursor may move down (#905). Within one generation neither does.
# Uses a private tmux server on its own socket; never touches the live one.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d)"
SOCK="$T/tmux.sock"
cleanup() { tmux -S "$SOCK" kill-server 2>/dev/null || true; rm -rf "${T:?}"; }
trap cleanup EXIT
export FORMATION_HOME="$T/home"
unset FORMATION_MAILBOX MAILBOX_DIR
mkdir -p "$FORMATION_HOME/mailbox/cursor"

# shellcheck source=/dev/null
source "$ROOT/lib/mailbox.sh"
# shellcheck source=/dev/null
source "$ROOT/lib/mailbox_notify.sh"
eval "$(awk '/^clear_mailbox_badge_through\(\) \{/,/^\}/' "$ROOT/bin/formation")"

tmux -S "$SOCK" -f /dev/null new-session -d -s t 'sleep 600'
PANE="$(tmux -S "$SOCK" display-message -p -t t '#{pane_id}')"
TMUX="$SOCK,$(tmux -S "$SOCK" display-message -p '#{pid}'),0"
export TMUX

badge() { formation_tmux show-options -p -v -t "$PANE" @formation_mail_pending 2>/dev/null || true; }
fail() { echo "FAIL: $*" >&2; exit 1; }
# Synthetic rows for worker-a with seq 1..$1; the counter matches the log.
generation() {
  local n
  : >"$MAILBOX_LOG"
  for n in $(seq 1 "$1"); do
    jq -cn --argjson s "$n" '{seq:$s, ts:"2026-01-01T00:00:00Z", from:"peer", to:"worker-a", body:"synthetic"}' >>"$MAILBOX_LOG"
  done
  printf '%s\n' "$1" >"$MAILBOX_SEQ_STATE"
}

generation 20
mailbox_signal_pane "$PANE" 20 peer
mailbox_signal_pane "$PANE" 19 peer
[[ "$(badge)" == 20 ]] || fail "late lower seq moved the badge within one generation: $(badge)"
mailbox_mark_read worker-a 20

# Restore an older mailbox: rows 1..3, then one new row 4.
generation 4
mailbox_signal_pane "$PANE" 4 peer
[[ "$(badge)" == 4 ]] || fail "badge stayed at $(badge) after restore to a lower generation"
mailbox_signal_pane "$PANE" 3 peer
[[ "$(badge)" == 4 ]] || fail "late lower seq moved the badge in the new generation: $(badge)"

# The old cursor (20) must not hide the new generation's rows.
[[ "$(mailbox_read worker-a "" --count)" == "4 4 "* ]] || fail "inbox hid rows: $(mailbox_read worker-a "" --count)"

# A badge left from the old generation is cleared by an inbox read.
formation_tmux set-option -p -t "$PANE" @formation_mail_pending 20
mailbox_mark_read worker-a 4
clear_mailbox_badge_through 4 worker-a "" "$PANE"
[[ -z "$(badge)" ]] || fail "stale badge $(badge) survived an inbox read"

# Without a saved counter there is no proof of a restore: stay monotonic.
rm -f "$MAILBOX_SEQ_STATE"
formation_tmux set-option -p -t "$PANE" @formation_mail_pending 20
mailbox_signal_pane "$PANE" 4 peer
[[ "$(badge)" == 20 ]] || fail "badge moved down without a saved counter: $(badge)"
echo "PASS: test_mailbox_generation_reset"
