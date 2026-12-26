#!/usr/bin/env bash
# A Claude seed pasted into a TUI that draws it late must still be submitted
# once, and never twice (#818). Uses a private tmux server and a fake TUI.
set -euo pipefail
trap 'echo "FAIL: test_seed_slow_tui line $LINENO" >&2' ERR

HERE="$(cd "$(dirname "$0")" && pwd)"
command -v tmux >/dev/null || { echo 'SKIP: test_seed_slow_tui needs tmux'; exit 0; }
work="$(mktemp -d)"
sock="$work/tmux.sock"
trap 'tmux -S "$sock" kill-server 2>/dev/null || true; rm -rf "$work"' EXIT
tmux -S "$sock" -f /dev/null new-session -d -s idle -x 100 -y 30 'sleep 600'
export TMUX="$sock,$(tmux -S "$sock" display-message -p '#{pid}'),0"
# shellcheck source=/dev/null
source "$HERE/../lib/wake.sh"
seed=$'Formation bootstrap. test seed\nBriefing: /nowhere\nRead it.'

run_case() {  # <label> <paste-delay-s> <want-rc> <want-submits> [ignored-enters]
  local log="$work/$1.log" pane rc=0
  : >"$log"
  pane="$(tmux -S "$sock" new-window -d -P -F '#{pane_id}' \
    "python3 -I '$HERE/fake_slow_paste_tui.py' '$log' $2 ${5:-0}")"
  tmux_wait_prompt "$pane" claude
  tmux_send_submit "$pane" "$seed" claude || rc=$?
  sleep 1
  [[ "$rc" == "$3" && "$(wc -l <"$log" | tr -d ' ')" == "$4" ]] || {
    echo "FAIL: $1 rc=$rc submits=$(wc -l <"$log" | tr -d ' ')" >&2
    exit 1
  }
}

run_case fast 0 0 1
run_case slow 2 0 1
FORMATION_SUBMIT_CONFIRM_S=2 run_case never 999 "$TMUX_SUBMIT_PASTED_UNCONFIRMED" 0
# #920: under a start-up notice both Enters of the double submit are dropped.
# One more Enter on our own draft submits it; a third drop is unconfirmed.
FORMATION_SUBMIT_CONFIRM_S=2 run_case notice 0 0 1 2
FORMATION_SUBMIT_CONFIRM_S=2 run_case deaf 0 "$TMUX_SUBMIT_PASTED_UNCONFIRMED" 0 3
echo 'test_seed_slow_tui: 5/5 passed (seed submitted once or reported unconfirmed, never left as a silent draft)'
