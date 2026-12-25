#!/usr/bin/env bash
# formation wake / formation peek (#832). Private tmux servers and a temp home.
# Wake types only the fixed nudge. A dialog and a stale server get no input.
set -Eeuo pipefail
trap 'echo "FAIL: test_wake_peek line $LINENO" >&2' ERR

HERE="$(cd "$(dirname "$0")" && pwd)"
command -v tmux >/dev/null || { echo 'SKIP: test_wake_peek needs tmux'; exit 0; }
command -v jq >/dev/null || { echo 'SKIP: test_wake_peek needs jq'; exit 0; }
command -v python3 >/dev/null || { echo 'SKIP: test_wake_peek needs python3'; exit 0; }

FIXTURE="$(mktemp -d)"
# shellcheck source=/dev/null
source "$HERE/shell_fixture.sh" "$FIXTURE"
unset FORMATION_SELF FORMATION_PARENT FORMATION_PARENT_PANE FORMATION_MAILBOX \
  FORMATION_REGISTRY FORMATION_SESSION_ID FORMATION_REMOTE_DIR FORMATION_REMOTE_TOKEN \
  FORMATION_REMOTE_SSH MAILBOX_IDENTITY_NOTE
export FORMATION_HOME="$FIXTURE/home" FORMATION_TEST_FIXTURE=1
export FORMATION_SUBMIT_SETTLE_S=0.05 FORMATION_SUBMIT_RETRY_S=0.05
export FORMATION_SUBMIT_CONFIRM_S=2 FORMATION_SUBMIT_CONFIRM_POLL_S=0.05
export FORMATION_INJECT_IDLE_POLL_S=0.05 FORMATION_INJECT_IDLE_WAIT_S=3
export FORMATION_NUDGE_LAND_S=2
export BIN="$HERE/../bin/formation" FIXTURE
MUX="$(command -v tmux)"
SOCK="$FIXTURE/sock"
B="$FIXTURE/b"
DATA="$B/.formation-remote"
cleanup() {
  [[ -n "${FIXTURE:-}" && -n "${MUX:-}" && -n "${SOCK:-}" && -n "${B:-}" ]] || return 0
  "$MUX" -S "$SOCK" kill-server 2>/dev/null || true
  "$MUX" -S "$FIXTURE/sec.sock" kill-server 2>/dev/null || true
  # Name the socket. With TMUX_TMPDIR on a missing directory tmux falls back to
  # /tmp and this would stop the live server; cleanup runs twice after a failure.
  "$MUX" -S "$B/tmux-$(id -u)/default" kill-server 2>/dev/null || true
  rm -rf -- "${FIXTURE:?}"
}
on_err() {
  echo "FAIL: test_wake_peek line $1" >&2
  if [[ -n "${FIXTURE:-}" ]]; then
    echo '--- lead.out ---' >&2
    cat "$FIXTURE/lead.out" >&2 2>/dev/null || true
    echo '--- lead.err ---' >&2
    cat "$FIXTURE/lead.err" >&2 2>/dev/null || true
  fi
  cleanup
}
trap 'on_err $LINENO' ERR
trap cleanup EXIT

cat >"$FIXTURE/tui.py" <<'PY'
import os, select, sys, termios, time, tty
log, mode = sys.argv[1], sys.argv[2]
start, end = b"\x1b[200~", b"\x1b[201~"
fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
sys.stdout.write("\x1b[?2004h")

def draw(*lines):
    sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(lines) + "\r\n")
    sys.stdout.flush()

def note(chunk):
    with open(log, "ab") as fh:
        fh.write(chunk)

idle_at = time.monotonic() + 1 if mode == "wait" else None
draw("working", "esc to interrupt") if mode in ("busy", "wait") else None
if mode == "dialog":
    draw("Do you want to proceed?", "enter to confirm")
elif mode == "idle":
    draw("fake claude", "│ >")
buf = b""
draft = None
try:
    while True:
        if idle_at is not None and time.monotonic() >= idle_at:
            draw("fake claude", "│ >")
            idle_at = None
        ready, _, _ = select.select([fd], [], [], 0.05)
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        note(chunk)
        if mode in ("dialog", "busy"):
            continue
        buf += chunk
        while buf:
            if buf.startswith(start):
                cut = buf.find(end)
                if cut < 0:
                    break
                draft = buf[len(start):cut]
                buf = buf[cut + len(end):]
                draw("fake claude", "│ > " + draft.decode("utf-8", "replace"))
            elif buf[:1] in (b"\r", b"\n"):
                buf = buf[1:]
                if draft is not None:
                    with open(log, "a") as fh:
                        fh.write("\nsubmitted\n")
                    draft = None
                    draw("fake claude", "esc to interrupt")
            elif start.startswith(buf):
                break
            else:
                buf = buf[1:]
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
PY

cat >"$FIXTURE/agent.sh" <<'AGENT'
name="$1"
while :; do
  if [[ -e "$FIXTURE/$name.cmd" ]]; then
    mv "$FIXTURE/$name.cmd" "$FIXTURE/$name.run"
    rc=0
    { . "$FIXTURE/$name.run"; } >"$FIXTURE/$name.out" 2>"$FIXTURE/$name.err" || rc=$?
    echo "$rc" >"$FIXTURE/$name.rc.tmp"
    mv "$FIXTURE/$name.rc.tmp" "$FIXTURE/$name.rc"
  fi
  sleep 0.05
done
AGENT
run() { # <expected rc> <command>
  rm -f "$FIXTURE/lead.rc"
  printf '%s\n' "$2" >"$FIXTURE/lead.cmd.tmp"
  mv "$FIXTURE/lead.cmd.tmp" "$FIXTURE/lead.cmd"
  local i
  for i in {1..400}; do [[ -e "$FIXTURE/lead.rc" ]] && break; sleep 0.05; done
  [[ "$(cat "$FIXTURE/lead.rc")" == "$1" ]]
}

"$MUX" -S "$SOCK" -f /dev/null new-session -d -s wake -x 100 -y 30 \
  "bash '$FIXTURE/agent.sh' lead"
export TMUX="$("$MUX" -S "$SOCK" display-message -p '#{socket_path},#{pid},0')"
LEAD="$("$MUX" display-message -p '#{pane_id}')"
SERVER_PID="$("$MUX" display-message -p '#{pid}')"
SOCKET="$("$MUX" display-message -p '#{socket_path}')"
"$MUX" set-option -p -t "$LEAD" @formation_identity_locked lead

uuid() { python3 -c 'import uuid; print(uuid.uuid4())'; }
add_row() { # <id> <pane> <sid> <parent> [socket] [pid]
  jq -cn --arg id "$1" --arg pane "$2" --arg sid "$3" --arg parent "$4" \
    --arg route "$LEAD" --arg socket "${5:-$SOCKET}" --argjson pid "${6:-$SERVER_PID}" \
    '{id:$id,pane_id:$pane,session_name:$id,session_id:$sid,cli:"claude",
      parent_id:$parent,parent_pane:$route,tmux_socket:$socket,tmux_server_pid:$pid}' \
    >>"$FORMATION_HOME/formation/registry.jsonl"
}
open_child() { # <id> <mode> -> prints pane sid
  local id="$1" mode="$2" pane sid
  sid="$(uuid)"
  pane="$("$MUX" new-window -d -P -F '#{pane_id}' \
    "python3 -I '$FIXTURE/tui.py' '$FIXTURE/$id.log' '$mode'")"
  "$MUX" set-option -p -t "$pane" @formation_spawn_id "$sid"
  "$MUX" set-option -p -t "$pane" @formation_cli claude
  "$MUX" set-option -p -t "$pane" @formation_identity_locked "$id"
  : >"$FIXTURE/$id.log"
  printf '%s %s\n' "$pane" "$sid"
}
wait_screen() { # <pane> <text>
  local i
  for i in {1..50}; do
    "$MUX" capture-pane -p -t "$1" | grep -F -q -- "$2" && return 0
    sleep 0.05
  done
  return 1
}

mkdir -p "$FORMATION_HOME/formation" "$FORMATION_HOME/mailbox"
: >"$FORMATION_HOME/formation/registry.jsonl"
# shellcheck source=/dev/null
source "$BIN"
registry_init

read -r IDLE_PANE IDLE_SID < <(open_child idle idle)
wait_screen "$IDLE_PANE" "fake claude"
add_row idle "$IDLE_PANE" "$IDLE_SID" lead
read -r DIALOG_PANE DIALOG_SID < <(open_child dialog dialog)
wait_screen "$DIALOG_PANE" "enter to confirm"
add_row dialog "$DIALOG_PANE" "$DIALOG_SID" lead
read -r BUSY_PANE BUSY_SID < <(open_child busy busy)
wait_screen "$BUSY_PANE" "esc to interrupt"
add_row busy "$BUSY_PANE" "$BUSY_SID" lead
read -r WAIT_PANE WAIT_SID < <(open_child waited wait)
add_row waited "$WAIT_PANE" "$WAIT_SID" lead
read -r OTHER_PANE OTHER_SID < <(open_child other idle)
add_row other "$OTHER_PANE" "$OTHER_SID" someone-else
STALE_SID="$(uuid)"
add_row stale '%99' "$STALE_SID" lead "$FIXTURE/dead.sock" 99999

run 0 "\"\$BIN\" peek idle"
grep -Fq 'UNTRUSTED PANE CAPTURE' "$FIXTURE/lead.out"
grep -Fq '  | fake claude' "$FIXTURE/lead.out"
# The capture is data. A line of the screen is not a bare instruction.
if grep -Fxq 'fake claude' "$FIXTURE/lead.out"; then
  echo 'FAIL: peek showed an unframed screen line' >&2
  exit 1
fi

run 0 "\"\$BIN\" wake idle"
grep -Fq 'wake idle result=landed' "$FIXTURE/lead.out"
grep -Fq 'read formation inbox' "$FIXTURE/idle.log"
grep -Fq 'submitted' "$FIXTURE/idle.log"
[[ "$(grep -c '^submitted$' "$FIXTURE/idle.log")" == 1 ]]

run 13 "FORMATION_INJECT_IDLE_WAIT_S=0 \"\$BIN\" wake dialog"
grep -Fq 'wake dialog result=busy' "$FIXTURE/lead.out"
[[ ! -s "$FIXTURE/dialog.log" ]]

run 13 "FORMATION_INJECT_IDLE_WAIT_S=0 \"\$BIN\" wake busy"
grep -Fq 'wake busy result=busy' "$FIXTURE/lead.out"
[[ ! -s "$FIXTURE/busy.log" ]]

run 0 "\"\$BIN\" wake waited"
grep -Fq 'wake waited result=landed' "$FIXTURE/lead.out"
grep -Fq 'submitted' "$FIXTURE/waited.log"

run 8 "\"\$BIN\" wake other"
grep -Fq 'REFUSED' "$FIXTURE/lead.err"
[[ ! -s "$FIXTURE/other.log" ]]

run 8 "\"\$BIN\" wake stale"
grep -Fq 'socket absent' "$FIXTURE/lead.err"
[[ ! -e "$FIXTURE/dead.sock" ]]
[[ "$(grep -c '^submitted$' "$FIXTURE/idle.log")" == 1 ]]

# #867. formation register stores session_id null. Wake and peek accept that
# row when the socket, server pid and pane match and the caller is the parent.
# No spawn option is set. A wrong pid or another parent types nothing.
HAND_PANE="$("$MUX" new-window -d -P -F '#{pane_id}' \
  "python3 -I '$FIXTURE/tui.py' '$FIXTURE/hand.log' idle")"
"$MUX" set-option -p -t "$HAND_PANE" @formation_cli claude
: >"$FIXTURE/hand.log"
wait_screen "$HAND_PANE" "fake claude"
hand_row() { # <id> <parent> [pid] [session-id-json]
  jq -cn --arg id "$1" --arg pane "$HAND_PANE" --arg parent "$2" \
    --arg route "$LEAD" --arg socket "$SOCKET" --argjson pid "${3:-$SERVER_PID}" \
    --arg sid "${4:-}" \
    '{id:$id,pane_id:$pane,session_name:$id,cli:"claude",
      parent_id:$parent,parent_pane:$route,tmux_socket:$socket,tmux_server_pid:$pid}
     + (if $sid == "" then {session_id:null} else {session_id:$sid} end)'
}
hand_row hand lead >>"$FORMATION_HOME/formation/registry.jsonl"
run 0 "\"\$BIN\" wake hand"
grep -Fq 'wake hand result=landed' "$FIXTURE/lead.out"
grep -Fq 'read formation inbox' "$FIXTURE/hand.log"
grep -Fq 'submitted' "$FIXTURE/hand.log"
[[ "$(grep -c '^submitted$' "$FIXTURE/hand.log")" == 1 ]]
run 0 "\"\$BIN\" peek hand"
grep -Fq 'UNTRUSTED PANE CAPTURE' "$FIXTURE/lead.out"
grep -Fq '  | fake claude' "$FIXTURE/lead.out"
echo '7 PASS hand-registered local child: wake lands, peek reads'

hand_row hand lead 99999 >>"$FORMATION_HOME/formation/registry.jsonl"
run 8 "\"\$BIN\" wake hand"
grep -Fq 'server pid differs' "$FIXTURE/lead.err"
run 8 "\"\$BIN\" peek hand"
grep -Fq 'server pid differs' "$FIXTURE/lead.err"
[[ "$(grep -c '^submitted$' "$FIXTURE/hand.log")" == 1 ]]
echo '8 PASS wrong server pid: wake and peek refused, nothing typed'

hand_row hand-other someone-else >>"$FORMATION_HOME/formation/registry.jsonl"
run 8 "\"\$BIN\" wake hand-other"
grep -Fq 'another parent' "$FIXTURE/lead.err"
run 8 "\"\$BIN\" peek hand-other"
grep -Fq 'another parent' "$FIXTURE/lead.err"
[[ "$(grep -c '^submitted$' "$FIXTURE/hand.log")" == 1 ]]
echo '9 PASS caller is not the parent: refused, nothing typed'

hand_row hand-bad lead "$SERVER_PID" 'not-a-uuid' >>"$FORMATION_HOME/formation/registry.jsonl"
run 8 "\"\$BIN\" wake hand-bad"
grep -Fq 'row has no session id' "$FIXTURE/lead.err"
run 8 "\"\$BIN\" peek hand-bad"
grep -Fq 'row has no session id' "$FIXTURE/lead.err"
[[ "$(grep -c '^submitted$' "$FIXTURE/hand.log")" == 1 ]]
echo '10 PASS malformed session id refused, nothing typed'

jq -c '.pane_id = "%99"' <<<"$(hand_row ghost lead)" >>"$FORMATION_HOME/formation/registry.jsonl"
run 8 "\"\$BIN\" wake ghost"
grep -Fq 'pane absent' "$FIXTURE/lead.err"
[[ "$(grep -c '^submitted$' "$FIXTURE/hand.log")" == 1 ]]
echo '11 PASS missing pane refused, nothing typed'

run 2 "\"\$BIN\" wake"
run 0 "\"\$BIN\" peek idle 5"
grep -Fq 'UNTRUSTED PANE CAPTURE' "$FIXTURE/lead.out"

# Remote child on a second server. SSH is the same stub shape as spawn --host.
mkdir -p "$B/bin" "$B/tmp" "$DATA/w" "$DATA/s" "$DATA/b"
printf '%s\n' "$MUX" >"$B/real-mux"
cat >"$B/mux" <<'SH'
#!/bin/bash
exec "$(<"$HOME/real-mux")" "$@"
SH
chmod +x "$B/mux"
cat >"$FIXTURE/ssh" <<'SH'
#!/bin/bash
set +x +a
set -eu
[[ "$FORMATION_TEST_FIXTURE" == 1 ]]
[[ "${*:1:15}" == '-T -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o ControlMaster=no -o ControlPath=none -- fixture' ]]
shift 15
[[ "$1" == /bin/bash && $# -ge 5 ]]
echo "$5" >>"$HOME/calls"
b="${HOME%/home}/b"
# A non-zero helper still prints its refusal. Keep that stdout, then exit with it.
# shellcheck disable=SC2086
rc=0
result="$(env -i HOME="$b" TMUX_TMPDIR="$b" TMPDIR="$b/tmp" PATH="/usr/bin:/bin:$b/bin" \
  FORMATION_TEST_FIXTURE=1 \
  FORMATION_SUBMIT_SETTLE_S=0.05 FORMATION_SUBMIT_RETRY_S=0.05 \
  FORMATION_SUBMIT_CONFIRM_S=2 FORMATION_SUBMIT_CONFIRM_POLL_S=0.05 \
  FORMATION_INJECT_IDLE_POLL_S=0.05 FORMATION_INJECT_IDLE_WAIT_S=3 \
  FORMATION_NUDGE_LAND_S=2 \
  /bin/bash -fc "$*")" || rc=$?
printf '%s\n' "$result"
exit "$rc"
SH
chmod +x "$FIXTURE/ssh"
jq -cn --arg helper "$HERE/../bin/formation-remote-pane.sh" --arg tmux "$B/mux" --arg cli "$BIN" \
  '{fixture:{ssh:"fixture",back:"fixture",helper:$helper,client:$cli,tmux:$tmux,ingest:$cli}}' \
  >"$FORMATION_HOME/formation/remote_hosts.json"
: >"$FIXTURE/calls"
export FORMATION_REMOTE_SSH="$FIXTURE/ssh"

# The driver exports TMUX for the lead server. A bare TMUX_TMPDIR does not
# select a second server while that variable is set.
remote_mux() { [[ -d "$B" ]] || return 1; env -u TMUX -u TMUX_PANE TMUX_TMPDIR="$B" "$MUX" "$@"; }
remote_mux -f /dev/null new-session -d -s remote -x 100 -y 30 \
  "python3 -I '$FIXTURE/tui.py' '$FIXTURE/remote.log' idle"
REMOTE_PID="$(remote_mux display-message -p '#{pid}')"
REMOTE_PANE="$(remote_mux display-message -p '#{pane_id}')"
REMOTE_SID="$(uuid)"
remote_mux set-option -p -t "$REMOTE_PANE" @formation_spawn_id "$REMOTE_SID"
remote_mux set-option -p -t "$REMOTE_PANE" @formation_cli claude
remote_mux set-option -p -t "$REMOTE_PANE" @harness_chassis claude
printf '%s\n' "$REMOTE_SID" >"$DATA/w/remote-child"
mkdir -p "$DATA/s/$REMOTE_SID"
printf '%s %s\n' "$REMOTE_PID" "$REMOTE_PANE" >"$DATA/s/$REMOTE_SID/pane"
: >"$DATA/s/$REMOTE_SID/started"
: >"$FIXTURE/remote.log"
for _ in {1..50}; do
  remote_mux capture-pane -p -t "$REMOTE_PANE" | grep -F -q 'fake claude' && break
  sleep 0.05
done
jq -cn --arg pane "$REMOTE_PANE" --arg sid "$REMOTE_SID" --arg parent lead \
  --arg route "$LEAD" '{id:"remote-child",host:"fixture",pane_id:$pane,parent_id:$parent,
    parent_pane:$route,session_id:$sid,cli:"claude",state:"active",origin:"spawn"}' \
  >>"$FORMATION_HOME/formation/remote_registry.jsonl"
jq -cn --arg pane '%7' --arg sid "$(uuid)" \
  '{id:"remote-other",host:"fixture",pane_id:$pane,parent_id:"someone-else",
    parent_pane:"%1",session_id:$sid,cli:"claude",state:"active",origin:"spawn"}' \
  >>"$FORMATION_HOME/formation/remote_registry.jsonl"

calls_before="$(wc -l <"$FIXTURE/calls" | tr -d ' ')"
run 8 "\"\$BIN\" wake remote-other"
[[ "$(wc -l <"$FIXTURE/calls" | tr -d ' ')" == "$calls_before" ]]

run 0 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" wake remote-child"
grep -Fq 'wake remote-child result=landed' "$FIXTURE/lead.out"
grep -Fq 'wake' "$FIXTURE/calls"
grep -Fq 'read formation inbox' "$FIXTURE/remote.log"
# The ssh command carries the verb, not a message body.
if grep -Fq 'read formation inbox' "$FIXTURE/calls"; then
  echo 'FAIL: wake put the nudge text on the ssh command line' >&2
  exit 1
fi

run 0 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" peek remote-child"
grep -Fq 'UNTRUSTED PANE CAPTURE' "$FIXTURE/lead.out"
grep -Fq 'peek' "$FIXTURE/calls"

# #841. A hand-registered row has no spawn claim. Wake and peek accept it only
# when the live pane, server pid and session id match the row (#834 / --kill).
call_lines() { wc -l <"$FIXTURE/calls" | tr -d ' '; }
calls_since() { tail -n +"$(( $1 + 1 ))" "$FIXTURE/calls"; }
manual_row() {
  jq -sc 'map(select(.id == "remote-manual")) | last' \
    "$FORMATION_HOME/formation/remote_registry.jsonl"
}

MANUAL_PANE="$(remote_mux new-window -d -t remote -P -F '#{pane_id}' \
  "python3 -I '$FIXTURE/tui.py' '$FIXTURE/manual.log' idle")"
read -r MANUAL_PID MANUAL_SESS < <(remote_mux display-message -p -t "$MANUAL_PANE" '#{pid} #{session_id}')
for _ in {1..50}; do
  remote_mux capture-pane -p -t "$MANUAL_PANE" | grep -F -q 'fake claude' && break
  sleep 0.05
done
remote_mux capture-pane -p -t "$MANUAL_PANE" | grep -F -q 'fake claude'
# No @formation_spawn_id and no ~/.formation-remote claim. Spawn wake cannot bind this pane.
jq -cn --arg pane "$MANUAL_PANE" --arg sid "$(uuid)" --arg parent lead \
  --arg route "$LEAD" --arg session "$MANUAL_SESS" --argjson pid "$MANUAL_PID" \
  '{id:"remote-manual",host:"fixture",pane_id:$pane,parent_id:$parent,
    parent_pane:$route,session_id:$sid,cli:"claude",state:"active",
    remote_server_pid:$pid,remote_session_id:$session}' \
  >>"$FORMATION_HOME/formation/remote_registry.jsonl"

jq -c '.remote_session_id = "$999"' <(manual_row) \
  >>"$FORMATION_HOME/formation/remote_registry.jsonl"
mark="$(call_lines)"
run 8 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" wake remote-manual"
grep -Fq 'do not match' "$FIXTURE/lead.err"
[[ "$(calls_since "$mark")" == probe ]]
run 8 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" peek remote-manual"
grep -Fq 'do not match' "$FIXTURE/lead.err"
[[ ! -s "$FIXTURE/manual.log" ]]
echo '12 PASS reused session id: wake and peek refused, nothing typed'

SEC_SOCK="$FIXTURE/sec.sock"
SEC_PANE="$("$MUX" -S "$SEC_SOCK" -f /dev/null new-session -d -s other -P -F '#{pane_id}' 'sleep 900')"
SEC_PID="$("$MUX" -S "$SEC_SOCK" display-message -p '#{pid}')"
jq -c --argjson pid "$SEC_PID" --arg session "$MANUAL_SESS" \
  '.remote_server_pid = $pid | .remote_session_id = $session' \
  <(manual_row) >>"$FORMATION_HOME/formation/remote_registry.jsonl"
mark="$(call_lines)"
run 8 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" wake remote-manual"
grep -Fq 'do not match' "$FIXTURE/lead.err"
[[ "$(calls_since "$mark")" == probe ]]
[[ "$("$MUX" -S "$SEC_SOCK" display-message -p -t "$SEC_PANE" '#{pane_dead}')" == 0 ]]
run 8 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" peek remote-manual"
grep -Fq 'do not match' "$FIXTURE/lead.err"
[[ ! -s "$FIXTURE/manual.log" ]]
echo '13 PASS other server pid: wake and peek refused, nothing typed'

jq -c --argjson pid "$MANUAL_PID" --arg session "$MANUAL_SESS" \
  '.remote_server_pid = $pid | .remote_session_id = $session' \
  <(manual_row) >>"$FORMATION_HOME/formation/remote_registry.jsonl"
mark="$(call_lines)"
run 0 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" wake remote-manual"
grep -Fq 'wake remote-manual result=landed' "$FIXTURE/lead.out"
grep -Fq 'read formation inbox' "$FIXTURE/manual.log"
grep -Fq 'submitted' "$FIXTURE/manual.log"
[[ "$(calls_since "$mark")" == $'probe\nmanual_wake' ]]
if grep -Fq 'read formation inbox' "$FIXTURE/calls"; then
  echo 'FAIL: wake put the nudge text on the ssh command line' >&2
  exit 1
fi
mark="$(call_lines)"
run 0 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" peek remote-manual"
grep -Fq 'UNTRUSTED PANE CAPTURE' "$FIXTURE/lead.out"
grep -Fq '  | fake claude' "$FIXTURE/lead.out"
[[ "$(calls_since "$mark")" == $'probe\nmanual_peek' ]]
[[ "$(grep -c '^submitted$' "$FIXTURE/manual.log")" == 1 ]]
echo '14 PASS matching manual pane: wake lands, peek reads'

# Legacy row: no recorded server or session. Wake stays refused. Peek follows
# the --kill clock rule (server already running at registered).
now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
jq -c --arg now "$now" 'del(.remote_server_pid, .remote_session_id) | .registered = $now' \
  <(manual_row) >>"$FORMATION_HOME/formation/remote_registry.jsonl"
mark="$(call_lines)"
run 8 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" wake remote-manual"
grep -Fq 'recorded server and session' "$FIXTURE/lead.err"
[[ -z "$(calls_since "$mark")" ]]
[[ "$(grep -c '^submitted$' "$FIXTURE/manual.log")" == 1 ]]
mark="$(call_lines)"
run 0 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" peek remote-manual"
grep -Fq 'UNTRUSTED PANE CAPTURE' "$FIXTURE/lead.out"
[[ "$(calls_since "$mark")" == $'probe\nmanual_peek' ]]
[[ "$(grep -c '^submitted$' "$FIXTURE/manual.log")" == 1 ]]
echo '15 PASS legacy row: wake refused, peek allowed while the server predates registered'

jq -c 'del(.remote_server_pid, .remote_session_id) | .registered = "2000-01-01T00:00:00Z"' \
  <(manual_row) >>"$FORMATION_HOME/formation/remote_registry.jsonl"
mark="$(call_lines)"
run 8 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" peek remote-manual"
grep -Fq 'do not match' "$FIXTURE/lead.err"
[[ "$(calls_since "$mark")" == probe ]]
run 8 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" wake remote-manual"
grep -Fq 'recorded server and session' "$FIXTURE/lead.err"
[[ "$(grep -c '^submitted$' "$FIXTURE/manual.log")" == 1 ]]
echo '16 PASS legacy row: server that started later is refused for peek and wake'

echo 'test_wake_peek: passed'
