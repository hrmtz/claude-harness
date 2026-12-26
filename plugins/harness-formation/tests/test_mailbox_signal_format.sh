#!/bin/bash
# A sender name must not reach tmux as a format (#915): display-message expands
# #(...) and runs it. tmux may kill that job at once, so whether it ran is a
# race. Check the argument that tmux receives instead.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
export FORMATION_HOME="$T/home" MAILBOX_DIR="$T/home/mailbox"
mkdir -p "$MAILBOX_DIR"

# shellcheck source=/dev/null
source "$ROOT/lib/mailbox_notify.sh"
h_flock() { :; }
formation_tmux() {
  case "$1" in
    show-options) ;;                       # no badge yet
    set-option) printf 'badge=%s\n' "${!#}" >>"$T/calls" ;;
    display-message) printf 'message=%s\n' "${!#}" >>"$T/calls" ;;
    *) echo "FAIL: unexpected tmux $1"; exit 1 ;;
  esac
}

expect() { # name shown
  : >"$T/calls"
  mailbox_signal_pane %1 7 "$1" || { echo "FAIL: signal refused for '$1'"; exit 1; }
  [[ "$(<"$T/calls")" == "badge=7
message=✉ mail seq=7 from=$2 — formation inbox / mailbox pull" ]] || {
    echo "FAIL: '$1' gave:"; cat "$T/calls"; exit 1; }
}
for name in '#(id)' 'ok#(id)' '#{pane_id}' '#[fg=red]x' 'a b' '' '-x' $'a\nb' '$(id)' '%H'; do
  expect "$name" unknown
done
expect worker-1.a_b worker-1.a_b

for seq in '9#(id)' '' '-1' 'x'; do
  : >"$T/calls"
  if mailbox_signal_pane %1 "$seq" worker; then echo "FAIL: accepted seq '$seq'"; exit 1; fi
  [[ ! -s "$T/calls" ]] || { echo "FAIL: seq '$seq' reached tmux"; exit 1; }
done
echo "PASS: sender names and sequence numbers stay plain text"
