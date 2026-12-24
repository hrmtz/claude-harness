#!/usr/bin/env bash
# A DONE stays pending until its parent acknowledges it (#274), and the
# parent-side stream reports it with a dead worker relay (#273).
# Every command runs in a real pane on a private tmux server.
set -Eeuo pipefail
trap 'echo "FAIL: test_done_ack line $LINENO" >&2; tail -n 5 "$FIXTURE"/*.out "$FIXTURE"/follow* >&2 || true' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
FIXTURE="$(mktemp -d)"
source "$HERE/shell_fixture.sh" "$FIXTURE"
unset FORMATION_SELF FORMATION_PARENT FORMATION_PARENT_PANE FORMATION_MAILBOX \
  FORMATION_REGISTRY FORMATION_REQUEST_DIR FORMATION_REQUEST_LOG FORMATION_SESSION_ID \
  MAILBOX_IDENTITY_NOTE CODEX_SESSION_ID CODEX_THREAD_ID
export FORMATION_HOME="$FIXTURE/home" FORMATION_TEST_FIXTURE=1
export FORMATION_INBOX_FOLLOW_INTERVAL=1
export BIN="$HERE/../bin/formation" FIXTURE
SOCK="$FIXTURE/sock"
cleanup() {
  tmux -S "$SOCK" kill-server 2>/dev/null || true
  rm -r "$FIXTURE"
}
trap cleanup EXIT

# One long-lived shell per pane, so a background follow survives later commands.
cat >"$FIXTURE/agent.sh" <<'AGENT'
name="$1"
while :; do
  if [[ -e "$FIXTURE/$name.cmd" ]]; then
    mv "$FIXTURE/$name.cmd" "$FIXTURE/$name.run"
    rc=0
    { . "$FIXTURE/$name.run"; } >"$FIXTURE/$name.out" 2>&1 || rc=$?
    echo "$rc" >"$FIXTURE/$name.rc.tmp"
    mv "$FIXTURE/$name.rc.tmp" "$FIXTURE/$name.rc"
  fi
  sleep 0.05
done
AGENT
run() { # <pane name> <expected rc> <command>
  local name="$1" want="$2" i
  rm -f "$FIXTURE/$name.rc"
  printf '%s\n' "$3" >"$FIXTURE/$name.cmd.tmp"
  mv "$FIXTURE/$name.cmd.tmp" "$FIXTURE/$name.cmd"
  for i in {1..300}; do [[ -e "$FIXTURE/$name.rc" ]] && break; sleep 0.05; done
  [[ "$(cat "$FIXTURE/$name.rc")" == "$want" ]]
}
has() { grep -Fq -- "$2" "$FIXTURE/$1"; }
wait_for() { local i; for i in {1..100}; do has "$1" "$2" && return 0; sleep 0.1; done; return 1; }
follow() { # <output name>
  : >"$FIXTURE/$1.err"
  run lead 0 "\"\$BIN\" inbox --follow >\"\$FIXTURE/$1\" 2>\"\$FIXTURE/$1.err\" & echo \$! >\"\$FIXTURE/follow.pid\""
  wait_for "$1.err" 'follow: watching'
}
stop_follow() { kill "$(cat "$FIXTURE/follow.pid")"; }

tmux -S "$SOCK" -f /dev/null new-session -d -s done -x 120 -y 32 "bash '$FIXTURE/agent.sh' lead"
export TMUX="$(tmux -S "$SOCK" display-message -p '#{socket_path},#{pid},0')"
lead="$(tmux display-message -p '#{pane_id}')"
tmux set-option -p -t "$lead" @formation_identity_locked lead
source "$BIN"
registry_init
mailbox_init
for name in worker-a worker-b; do
  pane="$(tmux new-window -d -P -F '#{pane_id}' \
    -e "FORMATION_SELF=$name" -e "FORMATION_SESSION_ID=sid-$name" -e FORMATION_PARENT=lead -e "FORMATION_PARENT_PANE=$lead" \
    "bash '$FIXTURE/agent.sh' $name")"
  tmux set-option -p -t "$pane" @formation_identity_locked "$name"
  tmux set-option -p -t "$pane" @formation_parent_id lead
  tmux set-option -p -t "$pane" @formation_parent_pane "$lead"
  registry_add "$name" "$pane" fixture brief "sid-$name" codex task goal 0 lead "$lead" DEAD
done

# #273: no relay is alive, yet the parent's own stream shows the DONE once.
follow follow1.txt
run worker-a 0 '"$BIN" done "secret-looking summary text"'
wait_for follow1.txt 'mailbox seq=1 from=worker-a'
has follow1.txt 'kind=DONE'
run lead 0 '"$BIN" status'
has lead.out 'relay=DEAD'
id="$(sed -n 's/^!! DONE_UNACKED id=\([^ ]*\) worker=worker-a .*/\1/p' "$FIXTURE/lead.out")"
[[ "$id" =~ ^done-1-[0-9]+$ ]]

# #274: reading moves the cursor and clears the badge, but not the DONE.
run lead 0 '"$BIN" inbox'
has lead.out 'secret-looking summary text'
[[ "$(cat "$MAILBOX_CURSOR_DIR/lead.txt")" == 1 ]]
[[ -z "$(tmux show-options -pqv -t "$lead" @formation_mail_pending)" ]]
run lead 0 '"$BIN" inbox --count'
has lead.out '0 0 -'
run lead 0 '"$BIN" inbox'
has lead.out "$id"

# Newer mail from the same worker and a second worker's DONE leave it pending.
run worker-a 0 '"$BIN" report "newer report"'
run worker-b 0 '"$BIN" done "other work"'
run lead 0 '"$BIN" inbox; "$BIN" status'
has lead.out "!! DONE_UNACKED id=$id "
other="$(sed -n 's/^!! DONE_UNACKED id=\([^ ]*\) worker=worker-b .*/\1/p' "$FIXTURE/lead.out" | head -n1)"
[[ "$other" == done-3-* ]]

# A restarted stream reports DONEs that were read but not acknowledged.
stop_follow
follow follow2.txt
has follow2.txt 'mailbox pending=0 at follow start, unacked DONE=2'
[[ "$(wc -l <"$FIXTURE/follow2.txt")" -eq 1 ]]
if grep -Eq 'secret-looking|other work' "$FIXTURE"/follow?.txt; then exit 1; fi

# Only the parent closes it, only by exact id, and a repeat changes nothing.
run worker-a 5 "\"\$BIN\" ack-done $id"
run lead 2 "\"\$BIN\" ack $id"
run lead 2 '"$BIN" ack-done done-1-1'
rows="$(wc -l <"$MAILBOX_LOG")"
run lead 0 "\"\$BIN\" ack-done $id"
has lead.out 'changed=true'
events="$(wc -l <"$FORMATION_REQUEST_LOG")"
run lead 0 "\"\$BIN\" ack-done $id"
has lead.out 'changed=false'
[[ "$(wc -l <"$FORMATION_REQUEST_LOG")" == "$events" && "$(wc -l <"$MAILBOX_LOG")" == "$rows" ]]
run lead 0 '"$BIN" status'
if has lead.out "$id"; then exit 1; fi
has lead.out "$other"

# Opening the same row again (a remote retry) cannot reopen a closed DONE.
row="$(mailbox_done_row 1 worker-a)"
request_open_done "$row"
[[ "$(wc -l <"$FORMATION_REQUEST_LOG")" == "$events" ]]
[[ -z "$(request_unresolved)" ]]
# Neither can a body that a later read decodes differently, nor a compaction.
request_open_done "$(jq -c '.body += "\ufffd"' <<<"$row")"
request_compact 0 >/dev/null
request_open_done "$row"
[[ -z "$(request_unacked_done lead worker-a)" ]]
# The same seq, sender and text for another parent or session is another DONE.
request_open_done "$(jq -c '.to = "lead-z"' <<<"$row")"
request_open_done "$(jq -c '.session_id = "sid-old" | .from = "worker-b"' <<<"$row")"
[[ "$(request_unacked_done | wc -l)" -eq 3 ]]
old="$(request_unacked_done lead worker-b | jq -r 'select(.session_id == "sid-old") | .request_id')"

# Two DONEs in two mailboxes in the same second share seq, ts, sender, parent
# and session. They are still two DONEs, and acking one leaves the other.
pair=()
for box in m1 m2; do
  pair+=("$(FORMATION_MAILBOX="$FIXTURE/$box/log.jsonl" FORMATION_SESSION_ID=sid-m bash -c '
      source "$BIN"
      seq="$(mailbox_append worker-m lead-m "[DONE] $1" "" 0 "" done)"
      mailbox_done_row "$seq" worker-m' _ "$box")")
done
pair[1]="$(jq -c --arg ts "$(jq -r .ts <<<"${pair[0]}")" '.ts = $ts' <<<"${pair[1]}")"
request_open_done "${pair[0]}"
request_open_done "${pair[1]}"
request_open_done "${pair[1]}"
[[ "$(request_unacked_done lead-m | wc -l)" -eq 2 ]]
a="$(request_unacked_done lead-m | jq -r 'select(.question == "[DONE] m1") | .request_id')"
request_transition "$a" ack-done lead-m test >/dev/null
request_transition "$a" ack-done lead-m test >/dev/null
[[ "$(request_unacked_done lead-m | jq -r .question)" == '[DONE] m2' ]]
request_transition "$(request_unacked_done lead-m | jq -r .request_id)" ack-done lead-m test >/dev/null

# A torn last line cannot swallow an ack, and a failed write is not an ack.
printf '{' >>"$FORMATION_REQUEST_LOG"
z="$(request_unacked_done lead-z | jq -r .request_id)"
request_transition "$z" ack-done lead-z test | jq -e ._transitioned >/dev/null
[[ -z "$(request_unacked_done lead-z)" ]]
chmod 400 "$FORMATION_REQUEST_LOG"
run lead 1 "\"\$BIN\" ack-done $other"
if has lead.out 'changed='; then exit 1; fi

# The sender could not record its DONE: the parent's inbox must not consume it.
run worker-a 0 '"$BIN" done "log was read-only"'
has worker-a.out 'Do not resend'
cursor="$(cat "$MAILBOX_CURSOR_DIR/lead.txt")"
run lead 1 '"$BIN" inbox'
has lead.out 'log was read-only'
[[ "$(cat "$MAILBOX_CURSOR_DIR/lead.txt")" == "$cursor" ]]
chmod 600 "$FORMATION_REQUEST_LOG"
run lead 0 '"$BIN" inbox'
[[ "$(cat "$MAILBOX_CURSOR_DIR/lead.txt")" -gt "$cursor" ]]
healed="$(request_unacked_done lead worker-a | jq -r .request_id)"
run lead 0 "\"\$BIN\" inbox; \"\$BIN\" ack-done $healed"
has lead.out "id=$healed "

# A torn last mailbox line cannot swallow a DONE either.
printf '{"seq": ' >>"$MAILBOX_LOG"
run worker-a 0 '"$BIN" done "after a torn line"'
if has worker-a.out 'warn:'; then exit 1; fi
run lead 0 '"$BIN" inbox'
has lead.out 'after a torn line'
torn="$(request_unacked_done lead worker-a | jq -r .request_id)"
run lead 0 "\"\$BIN\" ack-done $torn"
has lead.out 'changed=true'

# A pane that dies without a reap reaches the stream once, and status marks it.
stop_follow
follow follow3.txt
sleep 3
if has follow3.txt 'pane closed'; then exit 1; fi
stop_follow
tmux kill-pane -t "$(registry_get worker-b | jq -r .pane_id)"
follow follow4.txt
wait_for follow4.txt 'worker pane closed without reap: worker-b '
sleep 3
[[ "$(grep -c 'pane closed' "$FIXTURE/follow4.txt")" == 1 ]]
run lead 0 '"$BIN" status'
grep -Eq '^worker-b .*\[PANE CLOSED\] \[DONE\] other work' "$FIXTURE/lead.out"
if grep -Eq '^worker-a .*PANE CLOSED' "$FIXTURE/lead.out"; then exit 1; fi

# The parent's reap is a completion transition and names what it closed.
run lead 0 '"$BIN" reap worker-b'
has lead.out "acked $other (reaped by parent)"
if has lead.out "$old"; then exit 1; fi
run lead 0 "\"\$BIN\" ack-done $old; \"\$BIN\" inbox"
has lead.out '(empty)'
stop_follow
echo 'PASS: test_done_ack'
