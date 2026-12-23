#!/bin/bash
# #538. A registered host-2 client keeps the same session across a lead handoff.
set +x +a
set -Eeuo pipefail
trap 'echo "FAIL: remote handoff line $LINENO" >&2' ERR
# shellcheck source-path=SCRIPTDIR
# shellcheck source=remote_fixture.sh
source "$(dirname "$0")/remote_fixture.sh"

mkdir "$b/login"
cat >"$b/login/claude" <<'SH'
#!/bin/bash
[[ "$FORMATION_SELF" == primary ]] || exec sleep 600
while IFS= read -r slot; do
  mapfile -d '' -t args <"$HOME/$slot.args"
  "$FORMATION_REMOTE_CLIENT" "${args[@]}" >"$HOME/$slot.out" 2>"$HOME/$slot.err"
  echo "$?" >"$HOME/$slot.rc"
done <>"$HOME/probe"
SH
cat >"$b/login/ssh" <<'SH'
#!/bin/bash
# Lose the first ASK receipt. Retry with the same msg_id after the handoff.
if [[ -e "$HOME/lose" && ! -e "$HOME/first" ]]; then
  "$HOME/bin/ssh" "$@" >"$HOME/answer" || exit "$?"
  echo ready >"$HOME/first"
  while [[ ! -e "$HOME/resume" ]]; do sleep .03; done
  exit 255
fi
exec "$HOME/bin/ssh" "$@"
SH
chmod +x "$b/login/"*
send() {
  local slot="$1"
  shift
  printf '%s\0' "$@" >"$b/$slot.args"
  echo "$slot" >"$b/probe"
}
receive() {
  wait_file "$b/$1.rc"
  [[ "$(<"$b/$1.rc")" == "$2" ]] || fail "$1 expected $2, got $(<"$b/$1.rc")"
}
call() {
  local slot="$1" code="$2"
  shift 2
  send "$slot" "$@"
  receive "$slot" "$code"
}

spawn 0 primary --cli claude
spawn 0 peer --cli claude
expect 0 "$cli" remote-register manual --host fixture --pane %99 --cli claude
successor="$(tmux new-window -dP -F '#{pane_id}' 'sleep 600')"
tmux set-option -p -t "$successor" @formation_identity_locked successor
sid="$(<"$data/w/primary")"
read -r _ pane <"$data/s/$sid/pane"
events="$FORMATION_HOME/requests/events.jsonl"
call before 0 report before
jq -se 'length == 1 and .[0].to == "lead"' "$mailbox" >/dev/null
expect 0 "$cli" inbox
grep -Fq 'from:primary to:lead' "$out"
call unread 0 report unread
call forward 0 msg peer message
call wrong 2 msg lead forbidden
touch "$b/lose"
send lost ask decision
wait_file "$b/first"
req="$(jq -r 'select(.worker_id == "primary") | .request_id' "$events")"
[[ "$req" == req-* ]]
expect 0 "$cli" reparent lead successor primary manual
[[ ! -s "$a/calls" ]]
touch "$b/resume"
receive lost 0
[[ "$(<"$b/lost.out")" == "$req" ]]
jq -se --arg p "$successor" '
  group_by(.id) | all(.[];
    if .[0].id == "peer" then length == 1 and .[0].parent_id == "lead"
    else length == 2 and .[1] == (.[0] + {parent_id:"successor",parent_pane:$p}) end)
' "$registry" >/dev/null
jq -se --arg id "$req" '
  length == 2 and all(.[]; .request_id == $id and .state == "WAITING_PARENT")
  and .[0].parent_id == "lead" and .[1].parent_id == "successor"
' "$events" >/dev/null
jq -se '
  length == 4 and .[0].to == "lead" and .[1].to == "peer"
  and .[2].to == "successor" and .[2].body == "unread"
  and .[3].to == "successor" and .[3].reparented_from.to == "lead"
  and (map(.msg_id) | unique | length) == 4
' "$mailbox" >/dev/null
[[ "$(<"$data/w/primary")" == "$sid" ]]
[[ "$(other_mux show-options -pvt "$pane" @formation_spawn_id)" == "$sid" ]]
[[ "$(other_mux show-options -pvt "$pane" @formation_identity_locked)" == primary ]]
echo 'PASS 3/3 pre-move delivery, unchanged host-2 binding, exactly one retried ASK'

expect 5 "$cli" ack "$req"
expect 5 "$cli" resolve "$req" rejected
expect 8 "$cli" remote-close primary
call old 2 msg lead forbidden
call new 2 msg successor forbidden
call legacy 2 msg manual forbidden
echo 'PASS 6/6 stale ACK, resolve, close and ineligible peer targets refused'

call peer 0 msg peer second
tmux set-option -pu -t "$successor" @formation_mail_pending
call after 0 report after
seq="$(jq -ser 'last | select(.from == "primary" and .to == "successor" and .body == "after") | .seq' "$mailbox")"
[[ -n "$(tmux show-options -pqv -t "$successor" @formation_mail_pending)" ]]
expect 0 "$cli" inbox
! grep -Fq 'from:primary' "$out" || fail "old parent received new delivery"
parent="$successor"
expect 0 "$cli" requests-compact
expect 0 "$cli" inbox
grep -Fq "[$seq]" "$out"
grep -Fq "worker=primary parent=successor" "$out"
expect 0 "$cli" ack "$req"
call reply 0 inbox
[[ "$(grep -Fc "$req" "$b/reply.out")" == 1 ]]
call again 0 inbox
! grep -Fq "$req" "$b/again.out" || fail "duplicate ACK"
call done 0 done finished
jq -se 'last | .kind == "done" and .to == "successor"' "$mailbox" >/dev/null
expect 0 "$cli" status
close_worker primary
[[ "$(latest primary | jq -r .state)" == closed ]]
close_worker manual
echo 'PASS 6/6 peer, report and badge, compacted ASK, one ACK, DONE, close'
