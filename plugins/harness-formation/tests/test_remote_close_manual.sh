#!/bin/bash
# #834. remote-close must not treat a live manual pane as closed.
# Private tmux servers, temp FORMATION_HOME, stubbed ssh (remote_fixture.sh).
set +x +a
set -Eeuo pipefail
trap 'echo "FAIL: remote-close manual line $LINENO" >&2' ERR
export HISTFILE=/dev/null
# shellcheck source-path=SCRIPTDIR
# shellcheck source=remote_fixture.sh
source "$(dirname "$0")/remote_fixture.sh"

alive() {
  [[ "$(other_mux display-message -p -t "$1" '#{pane_dead} #{pane_id}' 2>/dev/null || true)" == "0 $1" ]]
}
proof() {
  latest "$1" | jq -e --argjson pid "$2" --arg sid "$3" \
    '.state == "active" and .remote_server_pid == $pid and .remote_session_id == $sid' >/dev/null
}
still() {
  local id="$1" pane="$2"
  [[ "$(<"$out")" == "kept=$id pane=still-running host=fixture pane_id=$pane" ]]
  alive "$pane"
  latest "$id" | jq -e '.state == "active"' >/dev/null
  [[ -f "$FORMATION_HOME/remote-tokens/$id.token" ]]
}

# Spawn rows keep the existing close, including the host-2 pane.
spawn 0 spawned --cli claude
sid="$(<"$data/w/spawned")"
read -r _ spawn_pane <"$data/s/$sid/pane"
close_worker spawned
! alive "$spawn_pane"
latest spawned | jq -e '.state == "closed" and .origin == "spawn"' >/dev/null
! grep -q still-running "$out" "$err"
echo '1 PASS spawn close unchanged'

worker_pane="$(other_mux new-session -d -s manualwork -P -F '#{pane_id}' 'sleep 900')"
read -r server_pid tmux_session < <(other_mux display-message -p -t "$worker_pane" '#{pid} #{session_id}')
session_pane="$(other_mux new-window -d -t manualwork -P -F '#{pane_id}' 'sleep 900')"
server_pane="$(other_mux new-window -d -t manualwork -P -F '#{pane_id}' 'sleep 900')"
old_pane="$(other_mux new-window -d -t manualwork -P -F '#{pane_id}' 'sleep 900')"
sec_sock="$b/tmux-$UID/second"
sec_pane="$("$mux" -S "$sec_sock" -f /dev/null new-session -d -s other -P -F '#{pane_id}' 'sleep 900')"
sec_pid="$("$mux" -S "$sec_sock" display-message -p '#{pid}')"

expect 0 "$cli" remote-register live --host fixture --pane "$worker_pane" --cli claude
expect 2 "$cli" remote-close live
grep -Fq 'pane still running; rerun with --kill' "$err"
still live "$worker_pane"
proof live "$server_pid" "$tmux_session"
echo '2 PASS live manual pane reported, not closed, not killed'

expect 0 "$cli" remote-register sess --host fixture --pane "$session_pane" --cli claude
expect 0 "$cli" remote-register srv --host fixture --pane "$server_pane" --cli claude
expect 0 "$cli" remote-register old --host fixture --pane "$old_pane" --cli claude
proof sess "$server_pid" "$(other_mux display-message -p -t "$session_pane" '#{session_id}')"

jq -c '.remote_session_id = "$999"' <(latest sess) >>"$registry"
expect 2 "$cli" remote-close --kill sess
grep -Fq 'refusing to kill' "$err"
still sess "$session_pane"
echo '3 PASS --kill refuses a different session id'

jq -c --argjson pid "$sec_pid" '.remote_server_pid = $pid' <(latest srv) >>"$registry"
expect 2 "$cli" remote-close --kill srv
grep -Fq 'refusing to kill' "$err"
still srv "$server_pane"
alive "$sec_pane"
echo '4 PASS --kill refuses another server pid and kills neither pane'

jq -c 'del(.remote_server_pid, .remote_session_id) | .registered = "2000-01-01T00:00:00Z"' \
  <(latest old) >>"$registry"
expect 2 "$cli" remote-close --kill old
grep -Fq 'refusing to kill' "$err"
still old "$old_pane"
echo '5 PASS --kill refuses a server that started after registration'

expect 0 "$cli" remote-close --kill live
[[ "$(<"$out")" == "closed=live" ]]
! alive "$worker_pane"
latest live | jq -e '.state == "closed"' >/dev/null
[[ ! -e "$FORMATION_HOME/remote-tokens/live.token" ]]
alive "$session_pane"
alive "$server_pane"
echo '6 PASS --kill matching pane closes the row and leaves the others'

other_mux kill-pane -t "$session_pane"
expect 0 "$cli" remote-close sess
[[ "$(<"$out")" == "closed=sess" ]]
latest sess | jq -e '.state == "closed"' >/dev/null
[[ ! -e "$FORMATION_HOME/remote-tokens/sess.token" ]]
echo '7 PASS a manual pane that is already gone closes without --kill'

unchanged() {
  local id="$1" pane="$2"
  [[ ! -s "$out" && "$(<"$a/calls")" == probe ]]
  grep -Fq 'cannot tell whether the remote pane is still running' "$err"
  alive "$pane"
  latest "$id" | jq -e '.state == "active"' >/dev/null
  [[ -f "$FORMATION_HOME/remote-tokens/$id.token" ]]
}

touch "$b/fail-list-panes"
expect 2 "$cli" remote-close old
unchanged old "$old_pane"
rm -f "$b/fail-list-panes"
echo '8 PASS a failing tmux keeps the row and the token'

touch "$b/hang-list-panes"
expect 2 "$cli" remote-close srv
unchanged srv "$server_pane"
rm -f "$b/hang-list-panes"
echo '9 PASS a timed-out tmux keeps the row and the token'

touch "$b/noserver-list-panes"
expect 0 "$cli" remote-close srv
[[ "$(<"$out")" == "closed=srv" && "$(<"$a/calls")" == probe ]]
latest srv | jq -e '.state == "closed"' >/dev/null
[[ ! -e "$FORMATION_HOME/remote-tokens/srv.token" ]]
alive "$server_pane"
rm -f "$b/noserver-list-panes"
echo '10 PASS no running server closes the row and kills nothing'

jq 'del(.fixture)' "$hosts" >"$a/hosts-unchecked.json"
mv "$a/hosts-unchecked.json" "$hosts"
expect 0 "$cli" remote-close old
grep -Fq 'pane was not checked' "$err"
[[ "$(<"$out")" == "closed=old" && ! -s "$a/calls" ]]
latest old | jq -e '.state == "closed"' >/dev/null
[[ ! -e "$FORMATION_HOME/remote-tokens/old.token" ]]
alive "$old_pane"
echo '11 PASS a missing host entry closes the row without checking the pane'
