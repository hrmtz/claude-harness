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
REMOTE_SOCK="$B/tmux-$(id -u)/default"
cleanup() {
  [[ -n "${FIXTURE:-}" && -n "${MUX:-}" && -n "${SOCK:-}" && -n "${B:-}" ]] || return 0
  "$MUX" -S "$SOCK" kill-server 2>/dev/null || true
  "$MUX" -S "$FIXTURE/sec.sock" kill-server 2>/dev/null || true
  "$MUX" -S "${REMOTE_SOCK:?}" kill-server 2>/dev/null || true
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

def editor(text="", *footer):
    if mode == "peer-hint" and not text:
        text = "\x1b[2mExample hint\x1b[0m"
    draw("fake claude", "─" * 90, "❯\u00a0" + text, "─" * 90, *footer)
    if mode in ("peer-hint", "peer-draft"):
        # A human can move back to exactly the same cell as the idle cursor.
        sys.stdout.write("\x1b[3;3H")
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
elif mode.startswith("peer"):
    editor("human draft" if mode == "peer-draft" else "")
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
                if mode == "peer-lost":
                    editor()
                elif mode.startswith("peer"):
                    editor(draft.decode() + ("\r\n  human edit" if mode == "peer-edit" else ""))
                else:
                    draw("fake claude", "│ > " + draft.decode("utf-8", "replace"))
            elif buf[:1] in (b"\r", b"\n"):
                buf = buf[1:]
                if mode == "peer-swallow":
                    continue
                if mode == "peer-dialog":
                    editor(draft.decode(), "enter to confirm")
                    continue
                if draft is not None:
                    with open(log, "a") as fh:
                        fh.write("\nsubmitted\n")
                    draft = None
                    if mode.startswith("peer"):
                        editor("", "esc to interrupt")
                    else:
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
LEAD="$("$MUX" -S "$SOCK" display-message -p '#{pane_id}')"
SERVER_PID="$("$MUX" -S "$SOCK" display-message -p '#{pid}')"
SOCKET="$("$MUX" -S "$SOCK" display-message -p '#{socket_path}')"
"$MUX" -S "$SOCK" set-option -p -t "$LEAD" @formation_identity_locked lead

uuid() { python3 -c 'import uuid; print(uuid.uuid4())'; }
add_row() { # <id> <pane> <sid> <parent> [socket] [pid]
  jq -cn --arg id "$1" --arg pane "$2" --arg sid "$3" --arg parent "$4" \
    --arg route "$LEAD" --arg socket "${5:-$SOCKET}" --argjson pid "${6:-$SERVER_PID}" \
    '{id:$id,pane_id:$pane,session_name:$id,session_id:(if $sid == "" then null else $sid end),cli:"claude",
      parent_id:$parent,parent_pane:$route,tmux_socket:$socket,tmux_server_pid:$pid}' \
    >>"$FORMATION_HOME/formation/registry.jsonl"
}
open_child() { # <id> <mode> -> prints pane sid
  local id="$1" mode="$2" pane sid
  sid="$(uuid)"
  pane="$("$MUX" -S "$SOCK" new-window -d -P -F '#{pane_id}' \
    "python3 -I '$FIXTURE/tui.py' '$FIXTURE/$id.log' '$mode'")"
  "$MUX" -S "$SOCK" set-option -p -t "$pane" @formation_spawn_id "$sid"
  "$MUX" -S "$SOCK" set-option -p -t "$pane" @formation_cli claude
  "$MUX" -S "$SOCK" set-option -p -t "$pane" @formation_identity_locked "$id"
  : >"$FIXTURE/$id.log"
  printf '%s %s\n' "$pane" "$sid"
}
wait_screen() { # <pane> <text>
  local i
  for i in {1..50}; do
    "$MUX" -S "$SOCK" capture-pane -p -t "$1" | grep -F -q -- "$2" && return 0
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
HAND_PANE="$("$MUX" -S "$SOCK" new-window -d -P -F '#{pane_id}' \
  "python3 -I '$FIXTURE/tui.py' '$FIXTURE/hand.log' idle")"
"$MUX" -S "$SOCK" set-option -p -t "$HAND_PANE" @formation_cli claude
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
mkdir -p "$B/bin" "$B/tmp" "$DATA/w" "$DATA/s" "$DATA/b" "${REMOTE_SOCK%/*}"
printf '%s\n' "$MUX" >"$B/real-mux"
cat >"$B/mux" <<'SH'
#!/bin/bash
exec "$(<"$HOME/real-mux")" -S "$HOME/tmux-$(id -u)/default" "$@"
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

# The helper checks the default socket under the fake host's private home.
remote_mux() { env -u TMUX -u TMUX_PANE "$MUX" -S "$REMOTE_SOCK" "$@"; }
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

# A locked but unregistered pane can be a parent. It cannot wake a peer.
peer() {
  local pane sid
  read -r pane sid < <(open_child "$1" "$2")
  wait_screen "$pane" "$3"
  add_row "$1" "$pane" "$sid" someone-else
}
peer swallowed peer-swallow "fake claude"
seq="$(mailbox_append lead swallowed 'synthetic body')"
run 8 '"$BIN" wake swallowed'
grep -Fq 'registered caller' "$FIXTURE/lead.err"
[[ ! -s "$FIXTURE/swallowed.log" ]]
add_row lead "$LEAD" "" boss
run 8 '"$BIN" peek swallowed'
grep -Fq 'another parent' "$FIXTURE/lead.err"
mark="$(call_lines)"
run 8 "FORMATION_REMOTE_SSH='$FIXTURE/ssh' \"\$BIN\" wake remote-other"
grep -Fq 'remote recipient' "$FIXTURE/lead.err"
[[ "$(call_lines)" == "$mark" ]]
echo '17 PASS unregistered sender, peer peek and remote peer refused'

peer ready peer "fake claude"
mailbox_append lead ready 'already read' >/dev/null
mailbox_mark_read ready
mailbox_append stranger ready 'different sender' >/dev/null
run 8 '"$BIN" wake ready'
grep -Fq 'no unread mail from lead' "$FIXTURE/lead.err"
[[ ! -s "$FIXTURE/ready.log" ]]
run 0 '"$BIN" msg ready "synthetic body"'
grep -Fq 'inject=skipped' "$FIXTURE/lead.out"
run 0 '"$BIN" wake ready'
grep -Fxq 'wake ready result=turn started' "$FIXTURE/lead.out"
[[ "$(grep -c '^submitted$' "$FIXTURE/ready.log")" == 1 ]]
echo '18 PASS only unread mail from this caller permits a peer wake'

run 11 '"$BIN" wake swallowed'
grep -Fxq 'wake swallowed result=typed-not-submitted' "$FIXTURE/lead.out"
mailbox_append stranger swallowed 'unrelated new mail' >/dev/null
run 8 '"$BIN" wake swallowed'
grep -Fq 'already woken' "$FIXTURE/lead.err"
python3 -I - "$FIXTURE/swallowed.log" "$seq" <<'PY'
from pathlib import Path
import sys
expected = f"[FORMATION-NUDGE from=lead seq={sys.argv[2]}] read formation inbox".encode()
assert Path(sys.argv[1]).read_bytes() == b"\x1b[200~" + expected + b"\x1b[201~\r\r"
PY
echo '19 PASS two swallowed Enters, one attributed paste, no repeat for the same mail'

peer occupied peer-draft 'human draft'
peer blocked dialog 'enter to confirm'
peer working busy 'esc to interrupt'
for id in occupied blocked working; do
  mailbox_append lead "$id" 'synthetic' >/dev/null
  run 8 "FORMATION_INJECT_IDLE_WAIT_S=0 \"\$BIN\" wake $id"
  [[ ! -s "$FIXTURE/$id.log" ]]
  case "$id" in
    occupied) grep -Fq 'non-empty' "$FIXTURE/lead.err" ;;
    blocked) grep -Fq 'dialog' "$FIXTURE/lead.err" ;;
    working) grep -Fq 'running turn' "$FIXTURE/lead.err" ;;
  esac
done
echo '20 PASS draft, dialog and running turn receive no input'

peer edited peer-edit 'fake claude'
peer vanished peer-lost 'fake claude'
peer interrupted peer-dialog 'fake claude'
for id in edited vanished interrupted; do
  mailbox_append lead "$id" 'synthetic' >/dev/null
  run 11 "\"\$BIN\" wake $id"
  grep -Fxq "wake $id result=unknown" "$FIXTURE/lead.out"
  python3 -I - "$FIXTURE/$id.log" "$id" <<'PY'
from pathlib import Path
import sys
data = Path(sys.argv[1]).read_bytes()
assert data.count(b"\x1b[200~") == 1
assert data.count(b"\r") == (1 if sys.argv[2] == "interrupted" else 0)
PY
done
echo '21 PASS no Enter after an edit, a vanished paste or a dialog, no second paste'

# The vanished paste left an empty box. Another attempt still needs new mail.
run 8 '"$BIN" wake vanished'
grep -Fq 'already woken' "$FIXTURE/lead.err"
mailbox_append lead vanished 'new mail' >/dev/null
run 0 '"$BIN" wake vanished & first=$!
  "$BIN" wake vanished & second=$!
  wait "$first"; echo "$?"
  wait "$second"; echo "$?"'
grep -Fxq 8 "$FIXTURE/lead.out"
grep -Fxq 11 "$FIXTURE/lead.out"
[[ "$(grep -oF 'read formation inbox' "$FIXTURE/vanished.log" | wc -l)" -eq 2 ]]
echo '22 PASS one more paste for new mail even with two concurrent callers'

read -r pane sid < <(open_child registered peer)
wait_screen "$pane" 'fake claude'
add_row registered "$pane" "$sid" someone-else
mailbox_append lead registered 'synthetic' >/dev/null
"$MUX" -S "$SOCK" set-option -p -t "$pane" @formation_spawn_id "$(uuid)"
run 8 '"$BIN" wake registered'
grep -Fq 'session id is not on the pane' "$FIXTURE/lead.err"
"$MUX" -S "$SOCK" set-option -pu -t "$pane" @formation_spawn_id
add_row registered "$pane" "" someone-else
"$MUX" -S "$SOCK" set-option -p -t "$pane" @formation_identity_locked replacement
run 8 '"$BIN" wake registered'
grep -Fq 'binding' "$FIXTURE/lead.err"
"$MUX" -S "$SOCK" set-option -p -t "$pane" @formation_identity_locked registered
printf 'invalid\n' >"$MAILBOX_CURSOR_DIR/registered.txt"
run 8 '"$BIN" wake registered'
grep -Fq 'cannot read peer mail' "$FIXTURE/lead.err"
[[ ! -s "$FIXTURE/registered.log" ]]
printf '0\n' >"$MAILBOX_CURSOR_DIR/registered.txt"
run 0 '"$BIN" wake registered'
grep -Fxq 'wake registered result=turn started' "$FIXTURE/lead.out"
echo '23 PASS session, live owner and unread cursor checked before a manual peer wake'

peer hinted peer-hint 'Example hint'
mailbox_append lead hinted 'synthetic' >/dev/null
run 0 '"$BIN" wake hinted'
grep -Fxq 'wake hinted result=turn started' "$FIXTURE/lead.out"
run 8 '"$BIN" wake hinted'
grep -Fq 'already woken' "$FIXTURE/lead.err"
[[ "$(grep -c '^submitted$' "$FIXTURE/hinted.log")" == 1 ]]
[[ "$(grep -oF 'read formation inbox' "$FIXTURE/hinted.log" | wc -l)" -eq 1 ]]
echo '24 PASS dim hint at the first input cell permits one paste and one submit'

echo 'test_wake_peek: passed'
