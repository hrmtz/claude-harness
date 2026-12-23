#!/usr/bin/env bash
# Exercise the real follow loop with a private registry, tmux server and clock.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
if [[ "${1:-}" != --in-pane ]]; then
  fixture="$(mktemp -d /tmp/formation-follow.XXXXXXXX)"
  unset TMUX TMUX_PANE
  cleanup() {
    tmux -S "$fixture/socket" kill-server 2>/dev/null || true
    rm -r "$fixture"
  }
  trap cleanup EXIT
  env -i PATH="$PATH" SHELL=/bin/bash HOME="$fixture" FORMATION_TEST_FIXTURE=1 \
    tmux -S "$fixture/socket" -f /dev/null new-session -d -s follow \
    "$BASH" "$here/${0##*/}" --in-pane
  for _ in {1..300}; do [[ -s "$fixture/rc" ]] && break; sleep 0.1; done
  cat "$fixture/results"
  [[ -s "$fixture/rc" && "$(<"$fixture/rc")" == 0 ]]
  exit
fi

[[ "${FORMATION_TEST_FIXTURE:-}" == 1 && "$HOME" == /tmp/formation-follow.* ]]
fixture="$HOME"
exec >"$fixture/results" 2>&1
trap 'echo "$?" >"$fixture/rc"' EXIT
export FORMATION_HOME="$fixture/state" FORMATION_INBOX_FOLLOW_FORCE_POLL=1
tmux -S "$fixture/socket" set-option -p -t follow:0.0 @formation_identity_locked lead
source "$here/../bin/formation"
touch "$REGISTRY_LOCK"
unset EPOCHSECONDS
EPOCHSECONDS=1800000000

session() { printf '00000000-0000-4000-8000-%012d' "$1"; }
row() {
  local sid id="$2" host="$3" parent_id="${4:-lead}" pane="%$1" parent_pane=%0 cli=codex digest=fixture
  sid="$(session "$1")"
  remote_active_row "${5:-spawn}" 0 "${6:-30}" >>"$REMOTE_REGISTRY"
}
close_row() {
  remote_latest "$1" | jq -c '.state = "closed"' >>"$REMOTE_REGISTRY"
}
beat() {
  printf '%s %s\n' "$step" "$((EPOCHSECONDS - $2))" >"$FORMATION_DIR/remote-heartbeat.$(session "$1")"
}

out="$fixture/events"
step=0
check() {
  if [[ "$(<"$out")" != "${2:-}" ]]; then
    echo "FAIL $((step - 1)): $1" >&2
    exit 1
  fi
  echo "ok - $1" >&3
  : >"$out"
}

# Fast-forward each poll in the same follower. No test timing knobs in production.
sleep() {
  SECONDS=$((SECONDS + 30))
  step=$((step + 1))
  case "$step" in
    1)
      row 1 solo west
      beat 1 0
      row 2 reaped east; beat 2 200; close_row reaped
      row 3 foreign east other; beat 3 200
      row 4 manual east lead manual; beat 4 200
      row 5 pending east
      ;;
    2) check "fresh, reaped with a late tick, other parent, manual and pending are silent"
       EPOCHSECONDS=$((EPOCHSECONDS + 90)) ;;
    3) check "exactly three intervals is still fresh"
       EPOCHSECONDS=$((EPOCHSECONDS + 110)) ;;
    4) check "one stopped worker" "📬 kind=STALE remote heartbeat stale: solo@west 200s — check formation status" ;;
    5) check "no repeat for the same worker"
       beat 1 0 ;;
    6) check "fresh receipt ends the episode" "📬 kind=RECOVERED remote heartbeat recovered: solo@west"
       EPOCHSECONDS=$((EPOCHSECONDS + 91)) ;;
    7) check "recovery re-arms" "📬 kind=STALE remote heartbeat stale: solo@west 91s — check formation status"
       close_row solo ;;
    8) check "reap during a stale episode is silent"
       row 6 alpha east; beat 6 200
       row 7 beta east; beat 7 200
       row 8 gamma east; beat 8 0 ;;
    9) check "one host line, only this parent's active monitored children count" \
         "📬 kind=OUTAGE HOST OUTAGE? east: 2/4 remote heartbeats stale — check that host's harness checkout" ;;
    10) check "no repeat for the same host"
        beat 6 0 ;;
    11) check "partial recovery does not clear or downgrade an outage"
        beat 7 0 ;;
    12) check "one recovery for the host" "📬 kind=RECOVERED remote heartbeats recovered: east"
        EPOCHSECONDS=$((EPOCHSECONDS + 212))
        beat 7 91; beat 8 0 ;;
    13) check "crossings 121 seconds apart stay separate" \
          $'📬 kind=STALE remote heartbeat stale: beta@east 91s — check formation status\n📬 kind=STALE remote heartbeat stale: alpha@east 212s — check formation status'
        EPOCHSECONDS=$((EPOCHSECONDS + 91)) ;;
    14) check "a new clustered failure escalates once" \
          "📬 kind=OUTAGE HOST OUTAGE? east: 3/4 remote heartbeats stale — check that host's harness checkout"
        row 9 $'bad\nid' $'h/ost\033'; beat 9 200 ;;
    15) check "id and host are single-line metadata" \
          "📬 kind=STALE remote heartbeat stale: bad?id@h?ost? 200s — check formation status"
        row 10 slow mixed lead spawn 60; beat 10 301
        row 11 fast mixed; beat 11 91
        row 12 live mixed; beat 12 0 ;;
    16) check "different intervals, crossings exactly 120 seconds apart" \
          "📬 kind=OUTAGE HOST OUTAGE? mixed: 2/3 remote heartbeats stale — check that host's harness checkout"
        row 13 first all; beat 13 350
        row 14 last all; beat 14 91 ;;
    17) check "all stale despite widely separated crossings" \
          "📬 kind=OUTAGE HOST OUTAGE? all: 2/2 remote heartbeats stale — check that host's harness checkout"
        mv "$REMOTE_REGISTRY" "$fixture/valid"
        printf 'broken\n' >"$REMOTE_REGISTRY" ;;
    18) check "invalid registry does not trigger recovery"
        mv "$fixture/valid" "$REMOTE_REGISTRY" ;;
    19) check "a failed scan does not forget open episodes"
        printf 'broken\n' >"$FORMATION_DIR/remote-heartbeat.$(session 9)" ;;
    20) check "an unreadable tick cannot report recovery"
        beat 9 0 ;;
    21) check "the next valid tick recovers only that worker" \
          "📬 kind=RECOVERED remote heartbeat recovered: bad?id@h?ost?"
        echo "$((step - 1))/20 heartbeat follow checks passed" >&3
        exit 0 ;;
  esac
}
cmd_inbox --follow 3>&1 >>"$out"
exit 1
