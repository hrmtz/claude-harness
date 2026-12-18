#!/bin/bash
# #398 S2. Two private homes and tmux servers. Neither direction uses the network.
set +x +a
set -Eeuo pipefail
trap 'echo "FAIL: test_remote_spawn line $LINENO" >&2' ERR
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
bin="$root/plugins/harness-formation/bin"
cli="$bin/formation"
helper="$bin/formation-remote-pane.sh"
client="$bin/formation-remote.sh"
# shellcheck source=/dev/null
source "$bin/../lib/portable.sh"
mux="$(command -v tmux)"
login_shell="$(command -v zsh || :)"
if [[ -z "$login_shell" ]]; then
  if [[ "${FORMATION_TEST_ALLOW_NO_ZSH:-}" != 1 ]]; then
    echo 'FAIL: test_remote_spawn requires zsh for the SSH login shell' >&2
    exit 1
  fi
  echo 'WARNING: using bash for the SSH login shell (FORMATION_TEST_ALLOW_NO_ZSH=1)' >&2
  login_shell=/bin/bash
fi

fixture="$(mktemp -d /tmp/formation-spawn.XXXXXXXX)"
a="$fixture/a" b="$fixture/b"
data="$b/.formation-remote"
unset TMUX TMUX_PANE FORMATION_SELF FORMATION_PARENT FORMATION_PARENT_PANE \
  FORMATION_TEST_OPERATOR FORMATION_MAILBOX FORMATION_REGISTRY FORMATION_SESSION_ID \
  FORMATION_REFUSE_LOG FORMATION_REMOTE_TOKEN FORMATION_REMOTE_DIR FORMATION_REMOTE_SSH \
  FORMATION_REMOTE_SPAWN_TIMEOUT_S MAILBOX_IDENTITY_NOTE "${!FORMATION_REQUEST_@}"
export HOME="$a" FORMATION_HOME="$a/state" TMUX_TMPDIR="$a" FORMATION_TEST_FIXTURE=1 TMPDIR="$a/tmp" LC_ALL=C
registry="$FORMATION_HOME/formation/remote_registry.jsonl"
lock="$FORMATION_HOME/formation/registry.lock"
hosts="$FORMATION_HOME/formation/remote_hosts.json"
mailbox="$FORMATION_HOME/mailbox/log.jsonl"
brief="$a/brief.md"
out="$a/out" err="$a/err"
relay='' sampler='' stopped=''
cleanup() {
  [[ -z "$stopped" ]] || kill -CONT "$stopped" 2>/dev/null || :
  for child in "$relay" "$sampler"; do
    [[ -z "$child" ]] || kill "$child" 2>/dev/null || :
  done
  for socket in "$a/tmux-$UID/default" "$b/tmux-$UID/default" "$b/tmux-$UID/second"; do
    "$mux" -S "$socket" kill-server >/dev/null 2>&1 || :
  done
  rm -r -- "$fixture"
}
trap cleanup EXIT
fail() { echo "FAIL: $1" >&2; exit 1; }
wait_file() {
  local end=$((SECONDS + 35))
  while [[ ! -s "$1" ]]; do
    (( SECONDS < end )) || fail "waiting for ${1##*/}"
    sleep 0.025
  done
}
uuid() { cat /proc/sys/kernel/random/uuid; }
other_mux() { TMUX_TMPDIR="$b" PATH="$b/bin" "$mux" "$@"; }
latest() { jq -sce --arg id "$1" 'map(select(.id == $id)) | last' "$registry"; }
no_worker() {
  [[ ! -e "$data/w/$1" && ! -e "$data/s/$2" && ! -e "$data/b/$2.md" ]] || fail "state left for $1"
}
no_canary() {
  local rc=0
  grep -aFq -f "$canary" -- "$@" || rc=$?
  [[ "$rc" == 1 ]] || fail 'token present or canary check failed'
}
mkdir -p "$a/bin" "$TMPDIR" "$FORMATION_HOME/formation" "$b"/{bin,tmp,work,bad}
echo 'setopt ERR_EXIT EXTENDED_GLOB MAGIC_EQUAL_SUBST' >"$b/.zshenv"
cat >"$b/.zprofile" <<'SH'
export PATH="$HOME/login:$HOME/bin"
if [[ "$FORMATION_SELF" == slow-profile ]]; then sleep 12; fi
SH
cp "$b/.zprofile" "$b/.bash_profile"
printf '作業内容\n改行も保持\n\n' >"$brief"
printf '%s\n' "$login_shell" >"$a/login"
for tool in cat date mkdir mkfifo mktemp mv od perl ps rm rmdir sh sleep touch tr wc setsid; do
  ln -s "$(command -v "$tool")" "$b/bin/$tool"
done
[[ ! -e "$b/bin/tmux" ]]
# Use an absolute path even for the fault-injecting tmux wrapper.
printf '%s\n' "$mux" >"$b/real-mux"
cat >"$b/mux" <<'SH'
#!/bin/bash
if [[ "$1" == list-panes && "${DEAD_PANE:-}" == 1 ]]; then
  exec "$(<"$HOME/real-mux")" list-panes -a -F '#{pane_id} #{pane_pid} 1'
fi
if [[ -f "$HOME/hang-$1" ]]; then exec sleep 60; fi
if [[ -f "$HOME/noise" ]]; then echo 'fixture tmux diagnostic' >&2; fi
if [[ -f "$HOME/fail-option" && "$1" == set-option && "$*" == *'@formation_spawn_id '* ]]; then exit 1; fi
if [[ -f "$HOME/fail-kill" && "$1" == kill-pane ]]; then exit 1; fi
exec "$(<"$HOME/real-mux")" "$@"
SH
cat >"$b/bad/ps" <<'SH'
#!/bin/bash
if [[ "$2" == sid= ]]; then echo 0; else exec /bin/ps "$@"; fi
SH
cat >"$a/bin/od" <<'SH'
#!/bin/bash
if [[ -f "$HOME/fixed" && "$*" == '-An -v -N32 -tx1 /dev/urandom' ]]; then
  printf '%064d\n' 7
else
  exec /usr/bin/od "$@"
fi
SH
cat >"$a/bin/tmux" <<'SH'
#!/bin/bash
if [[ "$*" == *'#{pane_dead}|#{@formation_identity_locked}'* ]]; then
  if [[ -e "$HOME/slow-scan" ]]; then trap '' TERM; exec sleep 60; fi
  if [[ -e "$HOME/opened" && "$(<"$HOME/mode")" == pause-register ]]; then
    echo ready >"$HOME/paused"
    while [[ ! -e "$HOME/resume" ]]; do sleep 0.025; done
    exit 1
  fi
fi
exec "$(<"${HOME%/a}/b/real-mux")" "$@"
SH

# Host 1 -> host 2. Reparse the remote words exactly once with a login shell.
cat >"$a/ssh" <<'SH'
#!/bin/bash
set +x +a
set -eu
[[ "$FORMATION_TEST_FIXTURE" == 1 && "$FORMATION_HOME" == "$HOME/state" && "$TMUX_TMPDIR" == "$HOME" ]]
[[ "${*:1:15}" == '-T -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o ControlMaster=no -o ControlPath=none -- fixture' ]]
shift 15
[[ "$1" == /bin/bash && $# -ge 5 ]]
b="${HOME%/a}/b"
verb="$5"
echo "$verb" >>"$HOME/calls"
echo "$4" >>"$HOME/waits"
if [[ "$verb" != close ]]; then [[ -p /dev/stdin ]]; fi
fault="$(<"$HOME/mode")"
case "$fault/$verb" in
  slow-open/open|slow-launch/launch) exec sleep 60 ;;
  offline/close) exit 255 ;;
  mismatch/launch) echo 'refused=2 verb=launch reason=motd'; exit 1 ;;
  wrong/launch) echo 'refused=2 verb=open reason=exists'; exit 2 ;;
  refuse/launch) echo 'refused=2 verb=launch reason=test'; exit 2 ;;
  parent/launch) "$FORMATION_BIN" remote-close "$6" >"$HOME/parent-close" ;;
  pause/launch|pause-cleanup/close)
    echo ready >"$HOME/paused"
    while [[ ! -e "$HOME/resume" ]]; do sleep 0.025; done
    echo 'refused=2 verb=launch reason=test'; exit 2 ;;
  noisy/*) printf 'login\nrefused=2 verb=open reason=motd\n\033]0;title\007' ;;
esac
rc=0
result="$(env -i HOME="$b" TMUX_TMPDIR="$b" TMPDIR="$b/tmp" PATH="$b/bin" SHELL=/bin/bash LANG=C.UTF-8 \
  FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$b/state" SHELLOPTS=allexport token= \
  "$(<"$HOME/login")" -fc "$*")" || rc=$?
if [[ "$verb" == open && "$rc" == 0 ]]; then
  printf '%s\n' "$result" >"$HOME/opened"
  case "$fault" in
    race) "$FORMATION_BIN" remote-register race --host fixture --pane %90 --cli codex >"$HOME/raced" ;;
    occupied)
      pane="${result#* pane=}"
      "$FORMATION_BIN" remote-register occupied --host fixture --pane "${pane%% *}" --cli codex >"$HOME/raced" ;;
    lose-open|pause-cleanup) echo 'refused=2 verb=open reason=motd'; exit 1 ;;
    pause-open)
      echo ready >"$HOME/paused"
      while [[ ! -e "$HOME/resume" ]]; do sleep 0.025; done ;;
    noisy) printf 'diagnostic\n' >&2; printf 'hidden %064d\n' 7 >&2 ;;
  esac
fi
printf '%s\n' "$result"
if [[ "$fault" == noisy ]]; then echo 'logout'; fi
exit "$rc"
SH

# Host 2 -> host 1. Only a pipe carries the frame. An independent receiver
# outside the worker process tree runs the real token gate and mailbox append.
mkfifo "$b/in" "$b/reply" "$b/probe"
cat >"$b/bin/ssh" <<'SH'
#!/bin/bash
set +x +a
set -eu
[[ "$FORMATION_TEST_FIXTURE" == 1 && -p /dev/stdin && -z "${FORMATION_REMOTE_TOKEN+x}" ]]
[[ "$*" == "-T -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 fixture $FORMATION_REMOTE_INGEST_CMD remote-ingest" ]]
echo sent >>"$HOME/transport"
sleep 0.08
cat >"$HOME/in"
{
  read -r rc
  if [[ -e "$HOME/drop" ]]; then
    rm "$HOME/drop"
    cat >/dev/null
    exit 255
  fi
  cat
} <"$HOME/reply"
exit "$rc"
SH
relay_loop() {
  local canonical rc reply
  canonical="$(getent passwd "$UID" | cut -d: -f6)/.formation"
  [[ "$FORMATION_HOME" == "$fixture/a/state" && "$FORMATION_HOME" != "$canonical" && -z "${TMUX:-}" ]]
  while :; do
    exec 8<"$b/in"
    rc=0
    reply="$(env -i HOME="$a" PATH=/usr/bin:/bin TMUX_TMPDIR="$a" FORMATION_TEST_FIXTURE=1 \
      FORMATION_TEST_OPERATOR=1 FORMATION_HOME="$FORMATION_HOME" \
      "$cli" remote-ingest <&8 8<&- 2>>"$a/ingest.err")" || rc=$?
    exec 8<&-
    printf '%s\n%s\n' "$rc" "$reply" >"$b/reply"
  done
}
relay_loop &
relay=$!

cat >"$b/bin/claude" <<'SH'
#!/bin/bash
set +x +a
set -u
id="$FORMATION_SELF"
[[ "$FORMATION_TEST_FIXTURE" == 1 && "$HOME" == "$TMUX_TMPDIR" && -z "$FORMATION_REMOTE_TOKEN" ]] || exit 99
[[ "$PATH" == "$HOME/login:$HOME/bin" ]] || exit 99
if command -v tmux >/dev/null; then exit 99; fi
printf '%s\0' "$@" >"$HOME/$id.args"
printf '%s %s\n' "${LANG-unset}" "${LC_ALL-unset}" >"$HOME/$id.locale"
pwd >"$HOME/$id.cwd"
case "$id" in
  early) exit 1 ;;
  slow-profile) sleep 1; exit 1 ;;
  killed) exec sleep 600 ;;
esac
export SHELLOPTS token=''
set -a
"$FORMATION_REMOTE_CLIENT" report ack >"$HOME/$id.report" 2>"$HOME/$id.err"
echo "$?" >"$HOME/$id.ack"
set +a
[[ "$id" == primary ]] || exec sleep 600
session="$(command -v setsid)"
while read -r mode <"$HOME/probe"; do
  case "$mode" in
    one) (unset FORMATION_SELF; TMUX_PANE=%999 "$session" -w "$FORMATION_REMOTE_CLIENT" done '完了') ;;
    two) "$session" -w "$session" -w "$FORMATION_REMOTE_CLIENT" report bad ;;
    zero) PATH="$HOME/bad:$PATH" "$FORMATION_REMOTE_CLIENT" report bad ;;
    wrong) FORMATION_SELF=other "$FORMATION_REMOTE_CLIENT" report bad ;;
    lock) (unset FORMATION_SELF; "$FORMATION_REMOTE_CLIENT" report bad) ;;
    dead) DEAD_PANE=1 "$FORMATION_REMOTE_CLIENT" report bad ;;
    *) "$FORMATION_REMOTE_CLIENT" report bad ;;
  esac >"$HOME/probe.out" 2>"$HOME/probe.err"
  echo "$?" >"$HOME/probe.rc"
done
SH
ln -s claude "$b/bin/codex"
chmod +x "$a/ssh" "$a/bin/"* "$b/mux" "$b/bin/ssh" "$b/bin/claude" "$b/bad/ps"

jq -cn --arg helper "$helper" --arg client "$client" --arg tmux "$b/mux" --arg cli "$cli" --arg cwd "$b/work" \
  '{fixture:{ssh:"fixture",back:"fixture",helper:$helper,client:$client,tmux:$tmux,ingest:$cli,cwd:$cwd}}' >"$a/config"
cp "$a/config" "$hosts"
: >"$a/mode"
env -i HOME="$a" PATH="$a/bin:/usr/bin:/bin" TMUX_TMPDIR="$a" TMPDIR="$TMPDIR" SHELL=/bin/bash \
  FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$FORMATION_HOME" FORMATION_REMOTE_SSH="$a/ssh" \
  FORMATION_BIN="$cli" "$mux" -f /dev/null new-session -d -s fixture 'sleep 900'
[[ "$(tmux display-message -p '#{socket_path}')" == "$a/"* ]]
parent="$(tmux display-message -p '#{pane_id}')"
tmux set-option -p -t "$parent" @formation_identity_locked lead
cat >"$a/driver" <<'SH'
export PATH="$HOME/bin:/usr/bin:/bin"
env SHELLOPTS=allexport token= "$@" >"$HOME/out" 2>"$HOME/err"
echo "$?" >"$HOME/rc"
exec sleep 900
SH
opened_id() {
  local ok verb spawn rest
  read -r ok verb spawn rest <"$a/opened"
  [[ "$ok" == ok && "$verb" == verb=open && -n "$rest" ]]
  printf '%s\n' "${spawn#spawn=}"
}
start() {
  rm -f "$a/rc" "$a/opened"
  : >"$a/calls"
  : >"$a/waits"
  tmux respawn-pane -k -t "$parent" /bin/bash "$a/driver" "$@"
}
finish() {
  wait_file "$a/rc"
  [[ "$(<"$a/rc")" == "$1" ]] || fail "lines ${BASH_LINENO[*]} expected $1, got $(<"$a/rc")"
  if [[ "$1" != 0 && "$(<"$a/calls")" == open* ]]; then
    grep -Eq '(^| )spawn=[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' "$err" || fail 'missing spawn UUID'
    if [[ -s "$a/opened" ]]; then grep -Fq "spawn=$(opened_id)" "$err"; fi
  fi
}
expect() {
  local expected="$1"
  shift
  start "$@"
  finish "$expected"
}
spawn() {
  local code="$1" id="$2"
  shift 2
  expect "$code" "$cli" spawn --host fixture "$@" "$brief" "$id"
}
close_worker() { expect 0 "$cli" remote-close "$1"; }
check_active() {
  local id="$1" family="$2" sid pane
  sid="$(<"$data/w/$id")"
  read -r _ pane <"$data/s/$sid/pane"
  [[ "$(<"$out")" == "spawned remote worker '$id' host=fixture pane=$pane session=formation-$id" ]]
  jq -se --arg id "$id" --arg cli "$family" --arg sid "$sid" --arg parent "$parent" --arg pane "$pane" '
    map(select(.id == $id)) | length == 1 and (.[0] | .host == "fixture" and .origin == "spawn"
      and .session_id == $sid and .pane_id == $pane and .state == "active" and .cli == $cli
      and .parent_id == "lead" and .parent_pane == $parent)' "$registry" >/dev/null
  [[ "$(other_mux show-options -pqv -t "$pane" @harness_chassis)" == "$family" ]]
  [[ "$(other_mux show-options -pqv -t "$pane" @formation_spawn_id)" == "$sid" ]]
  [[ "$(<"$b/$id.cwd")" == "$b/work" ]]
  [[ "$(<"$b/$id.locale")" == 'C.UTF-8 unset' ]] || fail 'helper locale reached CLI'
  cmp "$brief" "$data/b/$sid.md"
  wait_file "$b/$id.ack"
  [[ "$(<"$b/$id.ack")" == 0 ]]
  jq -se --arg id "$id" --arg sid "$sid" 'map(select(.from == $id)) | length == 1 and
    (.[0] | .to == "lead" and .session_id == $sid and .body == "ack")' "$mailbox" >/dev/null
}

# F1, F3, F8. Sample the process trees of both fixture servers and the receiver.
touch "$a/fixed"
echo noisy >"$a/mode"
python3 -IB - "$a" "$b" "$(tmux display-message -p -t "$parent" '#{pid}')" "$relay" <<'PY' &
from pathlib import Path
import stat, sys, time
a, b = map(Path, sys.argv[1:3])
secret = b"7".rjust(64, b"0")
seen = set()
(a / "sampling").write_text("started")
while not (a / "stop").exists():
    pending = sys.argv[3:]
    for pane in (b / ".formation-remote/s").glob("*/pane"):
        pending.extend(pane.read_text().split()[:1])
    while pending:
        pid = pending.pop()
        process = Path("/proc") / pid
        try:
            cmd = (process / "cmdline").read_bytes()
            assert secret not in cmd, "token in argv"
            assert secret not in (process / "environ").read_bytes(), "token in environment"
            for name in (b"/formation\0", b"/bin/codex\0", b"formation-remote.sh\0", b"/bin/ssh\0"):
                if name in cmd:
                    seen.add(name)
            pending.extend((process / "task" / pid / "children").read_text().split())
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            pass
    for file in (b / "tmp").rglob("*"):
        try:
            if stat.S_ISREG(file.stat().st_mode):
                assert secret not in file.read_bytes(), "token in temporary file"
        except FileNotFoundError:
            pass
    time.sleep(0.005)
assert len(seen) == 4, "did not sample spawn, CLI, remote client and SSH"
PY
sampler=$!
wait_file "$a/sampling"
# shellcheck disable=SC2016 # These metacharacters must survive both shells.
model='tier#1 $HOME $(false) * "quoted"'
expect 0 env FORMATION_REMOTE_SPAWN_TIMEOUT_S=1 "$cli" spawn --host fixture --cli codex \
  --model "$model" --effort '=high' "$brief" primary
[[ "$(<"$a/waits")" == $'1\n1' ]]
check_active primary codex
touch "$a/stop"
wait "$sampler"
sampler=''
sid="$(<"$data/w/primary")"
read -r server pane <"$data/s/$sid/pane"
canary="$data/s/$sid/token"
[[ "$(<"$canary")" == "$(printf '%064d' 7)" ]] || fail 'canary generator was bypassed'
[[ -n "$(find "$canary" -perm 0600)" ]]
[[ "$(other_mux display-message -p -t "$pane" '#{socket_path}')" == "$b/"* ]]
for fd in /proc/"$server"/fd/*; do
  [[ "$(readlink "$fd" || :)" != "$data/lock" ]] || fail 'tmux inherited helper lock'
done
other_mux show-environment -g >"$a/global"
other_mux show-environment -t "$pane" >"$a/session"
other_mux show-options -p -t "$pane" >"$a/options"
no_canary "$a/global" "$a/session" "$a/options" "$out" "$err" "/proc/$server/environ"
grep -Fxq diagnostic "$err"
while IFS= read -r -d '' file; do
  [[ "$file" == "$canary" ]] || no_canary "$file"
done < <(find "$a" "$b" -type f -print0)
[[ ! -e "$FORMATION_HOME/remote-tokens" && ! -s "$FORMATION_HOME/formation/registry.jsonl" ]]
mapfile -d '' -t words <"$b/primary.args"
[[ "${#words[@]}" == 7 && "${words[0]}" == --no-daemon && "${words[1]}" == --dangerously-bypass-approvals-and-sandbox &&
   "${words[2]}" == -m && "${words[3]}" == "$model" && "${words[4]}" == -c && "${words[5]}" == model_reasoning_effort==high ]]
seed="${words[6]}"
for part in "'primary'" "'lead'" fixture "$data/b/$sid.md" "$client report" "$client done" 'Exit 4' 'Exit 75' 'do not resend' 'inbox/ask/msg'; do
  [[ "$seed" == *"$part"* ]] || fail 'seed missing required content'
done
rm "$a/fixed"
: >"$a/mode"
echo '1 PASS Codex, Japanese briefing, T=1, noisy SSH, CLI arguments, no inherited lock or token'

# The client must fail locally even with a genuine token in the environment.
base=(env -i HOME="$b" PATH="$b/bin" TMPDIR="$b/tmp" TMUX_TMPDIR="$b" SHELL=/bin/bash LANG=C.UTF-8
  FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$b/state" SHELLOPTS=allexport token=)
proof=(FORMATION_REMOTE_DIR="$data" FORMATION_REMOTE_TMUX="$b/mux" FORMATION_REMOTE_TARGET=fixture
  FORMATION_SELF=primary FORMATION_HOST_LABEL=fixture FORMATION_REMOTE_INGEST_CMD="$cli"
  FORMATION_REMOTE_CLIENT="$client")
cat >"$b/try" <<'SH'
set +x +a
if [[ "$1" == inherited ]]; then
  export FORMATION_REMOTE_TOKEN
  FORMATION_REMOTE_TOKEN="$(<"$FORMATION_REMOTE_DIR/s/$2/token")"
fi
"$FORMATION_REMOTE_CLIENT" report bad >"$HOME/probe.out" 2>"$HOME/probe.err"
echo "$?" >"$HOME/probe.rc"
exec sleep 600
SH
no_send() {
  wait_file "$b/probe.rc"
  [[ "$(<"$b/probe.rc")" == 8 && ! -s "$b/transport" && "$(wc -l <"$mailbox")" == 1 ]] ||
    fail "invalid proof accepted: ${1:-line ${BASH_LINENO[0]}}"
  rm "$b/probe.rc"
}
probe() {
  echo "$1" >"$b/probe"
  no_send "$1"
}
: >"$b/transport"
probe wrong
probe two
probe zero
probe dead
other_mux set-option -p -t "$pane" @formation_identity_locked other
probe lock
other_mux set-option -pu -t "$pane" @formation_identity_locked
other_mux set-option -w -t "$pane" @formation_identity_locked primary
probe window
other_mux set-option -wu -t "$pane" @formation_identity_locked
other_mux set-option -p -t "$pane" @formation_identity_locked primary
mv "$canary" "$data/s/$sid/missing"
probe missing
ln -s missing "$canary"
probe symlink
rm "$canary"
mv "$data/s/$sid/missing" "$canary"
mv "$data/w/primary" "$data/w/saved"
uuid >"$data/w/primary"
probe owner
mv "$data/w/saved" "$data/w/primary"
rc=0
"${base[@]}" "${proof[@]}" TMUX_PANE="$pane" "$client" report bad >"$b/probe.out" 2>"$b/probe.err" || rc=$?
echo "$rc" >"$b/probe.rc"
no_send

other="$(other_mux new-window -dP -F '#{pane_id}' -t formation-primary: /bin/bash "$b/try" plain "$sid")"
no_send
other_mux set-option -p -t "$other" @formation_identity_locked primary
other_mux set-option -p -t "$other" @formation_spawn_id "$sid"
other_mux respawn-pane -k -t "$other" /bin/bash "$b/try" inherited "$sid"
no_send same-server
# Same pane number, pane-only options and environment on a different server.
second="$("${base[@]}" "${proof[@]}" "$mux" -L second -f /dev/null new-session -dP \
  -F '#{pane_id}' -s second 'sleep 600')"
[[ "$second" == "$pane" ]]
other_mux -L second set-option -p -t "$second" @formation_identity_locked primary
other_mux -L second set-option -p -t "$second" @formation_spawn_id "$sid"
other_mux -L second respawn-pane -k -t "$second" /bin/bash "$b/try" plain "$sid"
no_send other-server

# F2. The numeric coercion is essential for Perl's syscall argument type.
if [[ "$(uname -sm)" == 'Linux x86_64' ]]; then
  sessions=()
  for pid in "$(tmux display-message -p -t "$parent" '#{pane_pid}')" \
             "$(other_mux display-message -p -t "$pane" '#{pane_pid}')" \
             "$(other_mux -L second display-message -p -t "$second" '#{pane_pid}')"; do
    session="$(perl -e 'print syscall(124, 0+$ARGV[0])' "$pid")"
    [[ "$session" =~ ^[1-9][0-9]*$ && "$session" == "$(ps -o sid= -p "$pid" | tr -d ' ')" ]]
    sessions+=("$session")
  done
  [[ "$(printf '%s\n' "${sessions[@]}" | sort -u | wc -l)" == 3 ]]
  echo '2 PASS numeric getsid syscall matches ps in three sessions'
fi
echo one >"$b/probe"
wait_file "$b/probe.rc"
[[ "$(<"$b/probe.rc")" == 0 && "$(wc -l <"$b/transport")" == 1 ]]
jq -se 'length == 2 and .[1].body == "[DONE] 完了" and .[1].from == "primary"' "$mailbox" >/dev/null
other_mux -L second kill-server
other_mux kill-pane -t "$other"
echo '3 PASS pane, server, identity, claim, token, session and inherited-token proof controls'

# A3. Substitute the live test pid for a server pid recycled after logout.
other_mux kill-server
printf '%s %s\n' "$$" "$pane" >"$data/s/$sid/pane"
close_worker primary
[[ "$(<"$err")" != *host_cleanup=pending* && "$(<"$a/calls")" == close ]]
no_worker primary "$sid"

# A1/A2. A pre-existing UTF-8 server must not inherit the helper's byte locale.
"${base[@]}" "$mux" -f /dev/null new-session -d -s warm 'sleep 600'
touch "$b/drop"
# A host-1 worker role must not pin a host-1 account onto a remote Claude spawn.
mkdir -p "$a/.config/harness" "$a/acct-w1"
printf '{"accounts":[{"label":"w1","config_dir":"%s"}],"roles":{"worker":"w1"}}\n' "$a/acct-w1" \
  >"$a/.config/harness/claude_accounts.json"
spawn 0 secondary --cli claude --sandbox --model '=sh'
rm -f -- "$a/.config/harness/claude_accounts.json"
[[ "$(<"$a/waits")" == $'17\n17' ]]
check_active secondary claude
grep -q ' dup=1 ' "$b/secondary.report"
[[ "$(wc -l <"$b/transport")" == 3 ]]
mapfile -d '' -t words <"$b/secondary.args"
[[ "${#words[@]}" == 5 && "${words[0]}" == --name && "${words[1]}" == formation-secondary &&
   "${words[2]}" == --model && "${words[3]}" == '=sh' ]]
second_sid="$(<"$data/w/secondary")"
echo offline >"$a/mode"
close_worker secondary
grep -q 'host_cleanup=pending' "$err"
[[ -f "$data/w/secondary" ]]
latest secondary | jq -e '.state == "closed"' >/dev/null
: >"$a/mode"
before="$(wc -l <"$registry")"
foreign="$(tmux new-window -dP -F '#{pane_id}' 'sleep 600')"
tmux set-option -p -t "$foreign" @formation_identity_locked other
parent="$foreign" expect 8 "$cli" remote-close secondary
[[ ! -s "$a/calls" && -s "$data/w/secondary" ]]
tmux kill-pane -t "$foreign"
close_worker secondary
no_worker secondary "$second_sid"
[[ "$(wc -l <"$registry")" == "$before" ]]
other_mux kill-server
spawn 2 primary
[[ ! -s "$a/calls" ]]
echo '4 PASS UTF-8 server, literal =sh, PID reuse, streaming retry, parent-only cleanup retry, reserved id'

call_helper() { "${base[@]}" /bin/bash "$helper" "$b/mux" "$@"; }
open_frame() {
  printf 'FORMATION-PANE 1\nid=%s\nparent=lead\nhost=fixture\ncli=claude\nback=fixture\ningest=%s\nclient=%s\ntmux=%s\ncwd=\nspawn=%s\ntoken=%064d\nblen=3\n\n' \
    "$1" "$cli" "$client" "${4-$b/mux}" "$2" 3
  printf '%b' "${3-abc}"
}
open_worker() { open_frame "$@" | call_helper open; }
refused() {
  local rc=0
  "$@" >"$out" || rc=$?
  [[ "$rc" == 2 && "$(<"$out")" == 'refused=2 verb='* ]] || fail "expected refusal at ${BASH_LINENO[0]}"
}
launch_frame() { printf 'FORMATION-LAUNCH 1\nlen=%s\n\n%b' "$1" "$2"; }

# I11. A new owner may arrive while a duplicate close is waiting.
base+=(LC_ALL=C.UTF-8)
first="$(uuid)" next="$(uuid)"
{ open_worker race-open "$first" || exit $?; } >"$a/first" &
pending=$!
rc=0; open_worker race-open "$next" >"$a/next" || rc=$?
rc2=0; wait "$pending" || rc2=$?
[[ $((rc + rc2)) == 2 ]]
winner="$(<"$data/w/race-open")"
[[ "$winner" == "$first" || "$winner" == "$next" ]]
[[ "$(grep -hxc 'refused=2 verb=open reason=exists' "$a/first" "$a/next" | sort | tr -d '\n')" == 01 ]]
grep -hFq "ok verb=open spawn=$winner " "$a/first" "$a/next"
read -r _ pane <"$data/s/$winner/pane"
[[ "$(other_mux show-environment -g LC_ALL)" == 'LC_ALL=C.UTF-8' ]]
[[ "$(<"$data/b/$winner.md")" == abc && -s "$data/s/$winner/token" ]]
[[ "$(other_mux show-options -pqv -t "$pane" @formation_spawn_id)" == "$winner" ]]
refused open_worker different "$winner"
[[ ! -e "$data/w/different" && "$(<"$data/w/race-open")" == "$winner" ]]
call_helper close race-open "$(uuid)" >/dev/null
[[ -f "$data/s/$winner/token" ]]
operator="$(other_mux split-window -dP -F '#{pane_id}' -t "$pane" 'sleep 600')"
call_helper close race-open "$winner" >"$a/closed" &
pending=$!
call_helper close race-open "$winner" >"$a/duplicate" &
duplicate=$!
wait "$pending"
no_worker race-open "$winner"
[[ "$(other_mux display-message -p -t "$operator" '#{pane_id}')" == "$operator" ]]
[[ -z "$(other_mux display-message -p -t "$pane" '#{pane_id}')" ]]
# The operator still owns the session name.
other_mux rename-session -t =formation-race-open operator
replacement="$(uuid)"
open_worker race-open "$replacement" >"$out"
wait "$duplicate"
call_helper close race-open "$winner" >/dev/null
[[ -s "$data/s/$replacement/token" && "$(<"$data/w/race-open")" == "$replacement" ]]
read -r _ pane <"$data/s/$replacement/pane"
[[ "$(other_mux show-options -pqv -t "$pane" @formation_spawn_id)" == "$replacement" ]]
touch "$b/fail-kill"
refused call_helper close race-open "$replacement"
grep -qx 'refused=2 verb=close reason=busy' "$out"
[[ -f "$data/s/$replacement/token" && -f "$data/w/race-open" ]]
rm "$b/fail-kill"
other_mux set-option -p -t "$pane" @formation_spawn_id "$winner"
call_helper close race-open "$replacement" >/dev/null
no_worker race-open "$replacement"
[[ "$(other_mux display-message -p -t "$pane" '#{pane_id}')" == "$pane" ]] || fail 'killed foreign UUID'
other_mux kill-pane -t "$pane"
echo '5 PASS simultaneous claims, old and duplicate closes, busy pane, foreign UUID and operator retained'

# Header and body errors cannot create state or release a launcher.
for id in ../x a.b; do
  refused call_helper close "$id" "$(uuid)"
  grep -Fxq 'refused=2 verb=close reason=identity' "$out"
done
refused open_worker mismatch-mux "$(uuid)" abc "$mux"
grep -Fxq 'refused=2 verb=open reason=frame' "$out"
for payload in '' ab abcd 'a\0b'; do
  refused open_worker invalid "$(uuid)" "$payload"
  [[ ! -e "$data/w/invalid" ]]
done
sid="$(uuid)"
touch "$b/noise"
open_worker frame "$sid" >"$out" 2>"$err"
[[ ! -s "$err" ]] || fail 'helper forwarded tmux stderr'
rm "$b/noise"
for payload in '' ab abcd 'a\0b' 'a\nb'; do
  launch_frame 3 "$payload" | refused call_helper launch frame "$sid"
  [[ ! -e "$data/s/$sid/go" ]]
done
stale="$(uuid)"
mkdir "$data/s/$stale"
launch_frame 3 abc | refused call_helper launch frame "$stale"
grep -Fxq 'refused=2 verb=launch reason=owner' "$out"
rmdir "$data/s/$stale"
# Even a matching tag on a different server cannot authorize a kill.
read -r _ pane <"$data/s/$sid/pane"
printf '%s %s\n' "$$" "$pane" >"$data/s/$sid/pane"
call_helper close frame "$sid" >/dev/null
no_worker frame "$sid"
[[ "$(other_mux display-message -p -t "$pane" '#{pane_id}')" == "$pane" ]] || fail 'killed pane on another server'
other_mux kill-pane -t "$pane"

# A7. Exercise the real launcher, shortening only the wait in a private copy.
sed 's/SECONDS + 120/SECONDS + 2/' "$helper" >"$b/short"
sid="$(uuid)"
open_frame frame "$sid" | "${base[@]}" /bin/bash "$b/short" "$b/mux" open >"$out"
read -r _ pane <"$data/s/$sid/pane"
[[ -s "$data/s/$sid/token" ]]
for _ in {1..100}; do
  other_mux capture-pane -p -t "$pane" >"$out"
  if grep -Fq 'formation: launch expired' "$out"; then break; fi
  sleep 0.05
done
grep -Fq 'formation: launch expired' "$out"
[[ -f "$data/s/$sid/expired" && ! -e "$data/s/$sid/token" ]] || fail 'expiry marker or token removal'
launch_frame 3 abc | refused call_helper launch frame "$sid"
grep -qx 'refused=2 verb=launch reason=expired' "$out"
[[ ! -e "$data/s/$sid/go" ]]
call_helper close frame "$sid" >/dev/null

# A failed reply write must roll back even though the pane was fully configured.
sid="$(uuid)"
rc=0
open_worker broken-pipe "$sid" | true || rc=$?
no_worker broken-pipe "$sid"
[[ "$rc" == 2 && "$(other_mux list-panes -a -F '#{pane_id}')" == "$operator" ]]

# F5. Failure of the very first pane option still rolls back the exact new pane.
touch "$b/fail-option"
spawn 2 option
grep -qx 'refused=2 verb=open reason=io' "$err"
[[ "$(<"$a/calls")" == open && ! -e "$data/w/option" ]]
[[ "$(other_mux list-panes -a -F '#{pane_id}')" == "$operator" ]]
touch "$b/fail-kill"
spawn 2 rollback
sid="$(<"$data/w/rollback")"
grep -Fxq "refused=2 verb=open reason=rollback_pending spawn=$sid" "$err"
grep -Fxq "host_cleanup=pending spawn=$sid" "$err"
[[ "$(<"$a/calls")" == open ]]
rm "$b/fail-option" "$b/fail-kill"
other_mux kill-pane -t '=formation-rollback:'
call_helper close rollback "$sid" >/dev/null
no_worker rollback "$sid"
echo '6 PASS strict frames, launch owner, expiry, failed reply and option rollback, rollback_pending'

# A6. An orphaned helper must release its lock even when tmux stops answering.
for limit in 0 21; do
  refused call_helper "$limit" close bounds "$(uuid)"
  grep -Fxq 'refused=2 verb=close reason=arguments' "$out"
done
refused call_helper 21 untrusted
grep -Fxq 'refused=2 verb=unknown reason=arguments' "$out"
for op in new-session set-option; do
  touch "$b/hang-$op"
  sid="$(uuid)"
  open_frame stalled "$sid" | refused h_timeout 9 "${base[@]}" /bin/bash "$helper" "$b/mux" open
  grep -Fxq "refused=2 verb=open reason=rollback_pending spawn=$sid" "$out"
  rm "$b/hang-$op"
  if [[ "$op" == set-option ]]; then other_mux kill-pane -t '=formation-stalled:'; fi
  call_helper close stalled "$sid" >/dev/null
  no_worker stalled "$sid"
done
sid="$(uuid)"
open_worker stalled "$sid" >"$out"
# A stopped real server holds descriptors sent by the tmux client, even after it dies.
read -r server pane <"$data/s/$sid/pane"
[[ "$(other_mux display-message -p -t "$pane" '#{pid} #{socket_path}')" == "$server $b/tmux-$UID/default" ]]
stopped="$server"
kill -STOP "$stopped"
refused h_timeout 9 "${base[@]}" /bin/bash "$helper" "$b/mux" close stalled "$sid"
grep -Fxq 'refused=2 verb=close reason=io' "$out"
[[ -s "$data/s/$sid/token" && -s "$data/w/stalled" ]]
kill -CONT "$stopped"
stopped=''
for op in show-options kill-pane; do
  touch "$b/hang-$op"
  refused h_timeout 9 "${base[@]}" /bin/bash "$helper" "$b/mux" close stalled "$sid"
  reason=io
  if [[ "$op" == kill-pane ]]; then reason=busy; fi
  grep -Fxq "refused=2 verb=close reason=$reason" "$out"
  [[ -s "$data/s/$sid/token" && -s "$data/w/stalled" ]]
  rm "$b/hang-$op"
done
call_helper close stalled "$sid" >/dev/null
no_worker stalled "$sid"
# The operator kept the explicitly configured LC_ALL on this server.
other_mux kill-server
echo '6b PASS bounded new-session, set-option, display-message, show-options and kill-pane'

# I8. The slow scan is the tmux call inside the id reservation lock (F9).
before="$(wc -l <"$registry")"
echo slow-open >"$a/mode"
begin="$SECONDS"
expect 2 env FORMATION_REMOTE_SPAWN_TIMEOUT_S=1 "$cli" spawn --host fixture "$brief" slow
(( SECONDS - begin <= 7 ))
[[ "$(<"$a/calls")" == $'open\nclose' && "$(wc -l <"$registry")" == "$before" ]]
: >"$a/mode"
touch "$a/slow-scan"
begin="$SECONDS"
spawn 2 blocked-scan
(( SECONDS - begin >= 4 && SECONDS - begin <= 9 ))
rm "$a/slow-scan"
[[ ! -s "$a/calls" ]]
lock_fd() { python3 -IB -c 'import fcntl; fcntl.flock(202, fcntl.LOCK_EX)'; }
# A real stopped server can keep the scan's stdout open after timeout kills its client.
stopped="$(tmux display-message -p -t "$parent" '#{pid}')"
kill -STOP "$stopped"
rc=0
(
  lock_fd
  # shellcheck disable=SC2016 # The child loads the CLI from its first argument.
  h_timeout 9 /bin/bash -c 'source "$1"; remote_id_available scan' _ "$cli"
) 202>>"$lock" >"$out" 2>"$err" || rc=$?
kill -CONT "$stopped"
stopped=''
[[ "$rc" == 2 ]] || fail 'live-pane scan stuck after client timeout'
if compgen -G "$FORMATION_HOME/formation/panes.*" >/dev/null; then fail 'scan file left behind'; fi
(
  lock_fd
  begin="$SECONDS"
  expect 2 env FORMATION_REMOTE_SPAWN_TIMEOUT_S=5 "$cli" spawn --host fixture "$brief" contention
  grep -Fxq 'refused=2 verb=open reason=lock_timeout' "$err"
  [[ "$(<"$a/calls")" == open && "$(<"$a/waits")" == 2 ]]
  (( SECONDS - begin >= 1 && SECONDS - begin <= 4 ))
  begin="$SECONDS"
  refused h_timeout 24 "${base[@]}" /bin/bash "$helper" "$b/mux" close contention "$(uuid)"
  grep -Fxq 'refused=2 verb=close reason=lock_timeout' "$out"
  (( SECONDS - begin >= 19 && SECONDS - begin <= 22 ))
) 202>>"$data/lock"
expect 0 env FORMATION_REMOTE_SPAWN_TIMEOUT_S=300 "$cli" remote-close secondary
[[ "$(<"$a/waits")" == 20 ]]
(
  lock_fd
  begin="$SECONDS"
  spawn 2 blocked
  (( SECONDS - begin >= 9 && SECONDS - begin <= 15 ))
  [[ ! -s "$a/calls" ]]
  begin="$SECONDS"
  expect 2 "$cli" remote-close secondary
  (( SECONDS - begin >= 9 && SECONDS - begin <= 15 ))
  [[ ! -s "$a/calls" ]]
) 202>>"$lock"
echo slow-launch >"$a/mode"
begin="$SECONDS"
expect 75 env FORMATION_REMOTE_SPAWN_TIMEOUT_S=1 "$cli" spawn --host fixture "$brief" slow-launch
(( SECONDS - begin >= 15 && SECONDS - begin <= 21 ))
grep -Fq 'formation remote-close slow-launch' "$err"
latest slow-launch | jq -e '.state == "active"' >/dev/null
sid="$(<"$data/w/slow-launch")"
[[ ! -e "$data/s/$sid/go" ]]
close_worker slow-launch
no_worker slow-launch "$sid"
: >"$a/mode"
echo '7 PASS open, launch, helper lock, spawn and remote-close registry lock, live-pane scan deadlines'

# I9 and F4/F6. Pause exactly at launch to control what settle sees.
paused_launch() {
  rm -f "$a/paused" "$a/resume"
  echo pause >"$a/mode"
  start "$cli" spawn --host fixture "$brief" "$1"
  wait_file "$a/paused"
  latest "$1" | jq -e '.origin == "spawn" and .state == "active"' >/dev/null
  sid="$(<"$data/w/$1")"
  [[ ! -e "$data/s/$sid/go" && ! -e "$b/$1.args" ]]
}
paused_launch settle
(
  lock_fd
  touch "$a/resume"
  finish 75
) 202>>"$lock"
grep -Fq 'formation remote-close settle' "$err"
latest settle | jq -e '.state == "active"' >/dev/null
close_worker settle
no_worker settle "$sid"
paused_launch damaged
cp "$registry" "$a/intact"
printf '{bad\n' >>"$registry"
touch "$a/resume"
finish 75
grep -Fq 'formation remote-close damaged' "$err"
[[ -s "$data/s/$sid/token" ]]
mv "$a/intact" "$registry"
close_worker damaged
interrupt_spawn() {
  local driver child
  driver="$(tmux display-message -p -t "$parent" '#{pane_pid}')"
  child="$(<"/proc/$driver/task/$driver/children")"
  child="${child% }"
  [[ "$child" =~ ^[1-9][0-9]*$ ]]
  grep -aFq -- "$cli" "/proc/$child/cmdline"
  kill -s "$1" "$child"
  touch "$a/resume"
  finish 75
}
no_row_hint() {
  grep -Fxq "host_cleanup=pending spawn=$1" "$err"
  if grep -Fq remote-close "$err"; then fail 'suggested remote-close without a row'; fi
}
for phase in open register cleanup; do
  rm -f "$a/paused" "$a/resume"
  echo "pause-$phase" >"$a/mode"
  start "$cli" spawn --host fixture "$brief" "int-$phase"
  wait_file "$a/paused"
  sid="$(opened_id)"
  interrupt_spawn INT
  no_row_hint "$sid"
  jq -se --arg sid "$sid" 'all(.[]; .session_id != $sid)' "$registry" >/dev/null
  call_helper close "int-$phase" "$sid" >/dev/null
  no_worker "int-$phase" "$sid"
done
paused_launch interrupted
interrupt_spawn TERM
grep -Fq 'formation remote-close interrupted' "$err"
close_worker interrupted
paused_launch replaced
replacement="$(uuid)"
new_row="$(latest replaced | jq -c --arg sid "$replacement" '.session_id = $sid')"
printf '%s\n' "$new_row" >>"$registry"
touch "$a/resume"
finish 2
grep -q 'closed during spawn' "$err"
latest replaced | jq -e --arg sid "$replacement" '.state == "active" and .session_id == $sid' >/dev/null
no_worker replaced "$sid"
close_worker replaced
echo race >"$a/mode"
spawn 2 race
[[ ! -e "$b/race.args" && "$(<"$a/calls")" == $'open\nclose' ]]
no_worker race "$(opened_id)"
jq -se 'map(select(.id=="race")) | length == 1 and (.[0] | has("origin") | not)' "$registry" >/dev/null
close_worker race
expect 8 "$cli" remote-close race
[[ ! -s "$a/calls" ]]
echo occupied >"$a/mode"
spawn 2 duplicate-pane
no_worker duplicate-pane "$(opened_id)"
[[ ! -e "$b/duplicate-pane.args" ]]
jq -se 'all(.[]; .id != "duplicate-pane")' "$registry" >/dev/null
close_worker occupied
echo parent >"$a/mode"
spawn 2 parent-close
grep -q 'closed during spawn' "$err"
no_worker parent-close "$(opened_id)"
[[ ! -e "$b/parent-close.args" ]]
latest parent-close | jq -e '.state == "closed"' >/dev/null
echo '8 PASS settle lock and parse failure, replacement row, registration loss, pane collision, parent close'

# Model an unsuccessful write before, during or after the bytes reach the file.
cat >"$a/write-fault" <<'SH'
source "$1"
fault="$2"
remote_append_row() {
  case "$fault" in
    absent) return 1 ;;
    torn) printf '{bad\n' >>"$REMOTE_REGISTRY"; return 1 ;;
    present) printf '%s\n' "$1" >>"$REMOTE_REGISTRY"; return 1 ;;
    close-write) [[ "$1" != *'"state":"closed"'* ]] || return 1 ;;
  esac
  printf '%s\n' "$1" >>"$REMOTE_REGISTRY"
}
cmd_spawn --host fixture "$HOME/brief.md" "$fault"
SH
echo refuse >"$a/mode"
expect 2 /bin/bash "$a/write-fault" "$cli" absent
no_worker absent "$(opened_id)"
for fault in present torn close-write; do
  cp "$registry" "$a/intact"
  expect 75 /bin/bash "$a/write-fault" "$cli" "$fault"
  sid="$(opened_id)"
  [[ -f "$data/s/$sid/token" && ! -f "$data/s/$sid/go" ]]
  if [[ "$fault" == torn ]]; then
    no_row_hint "$sid"
    mv "$a/intact" "$registry"
    call_helper close "$fault" "$sid" >/dev/null
  else
    grep -Fq "formation remote-close $fault" "$err"
    latest "$fault" | jq -e '.state == "active"' >/dev/null
    close_worker "$fault"
  fi
done
echo '8b PASS absent, committed and torn registration writes, failed closing append'

# Ambiguous open triggers fenced cleanup. An ambiguous launch keeps the active row.
echo lose-open >"$a/mode"
spawn 2 lost
no_worker lost "$(opened_id)"
[[ "$(<"$a/calls")" == $'open\nclose' ]]
for fault in mismatch wrong; do
  echo "$fault" >"$a/mode"
  spawn 75 "$fault"
  grep -Fq "formation remote-close $fault" "$err"
  latest "$fault" | jq -e '.state == "active"' >/dev/null
  close_worker "$fault"
done
: >"$a/mode"
spawn 2 early --model '=nonexistent'
grep -q reason=cli_exited "$err"
mapfile -d '' -t words <"$b/early.args"
[[ "${words[4]}" == --model && "${words[5]}" == '=nonexistent' ]]
latest early | jq -e '.state == "closed"' >/dev/null
no_worker early "$(opened_id)"
spawn 75 slow-profile
sid="$(opened_id)"
[[ ! -e "$data/s/$sid/started" ]]
grep -Fq 'formation remote-close slow-profile' "$err"
wait_file "$data/s/$sid/exited"
[[ "$(<"$data/s/$sid/exited")" == 1 ]]
close_worker slow-profile
no_worker slow-profile "$sid"
mv "$b/bin/codex" "$b/hidden"
spawn 2 missing --cli codex
grep -q reason=cli_exited "$err"
latest missing | jq -e '.state == "closed"' >/dev/null
no_worker missing "$(opened_id)"
mv "$b/hidden" "$b/bin/codex"
start "$cli" spawn --host fixture "$brief" killed
wait_file "$b/killed.args"
sid="$(opened_id)"
read -r _ pane <"$data/s/$sid/pane"
other_mux kill-pane -t "$pane"
wait_file "$a/rc"
case "$(<"$a/rc")" in
  75) grep -Fq 'formation remote-close killed' "$err"
      latest killed | jq -e '.state == "active"' >/dev/null
      close_worker killed ;;
  2) grep -q reason=cli_exited "$err"
     latest killed | jq -e '.state == "closed"' >/dev/null ;;
  *) fail 'pane killed during grace was not detected' ;;
esac
no_worker killed "$sid"
echo '9 PASS mismatched replies, CLI exit, missing CLI and pane death during grace'

reject() {
  expect 2 "$cli" spawn "$@"
  [[ ! -s "$a/calls" ]] || fail "unexpected SSH at line ${BASH_LINENO[0]}"
}
for family in kimi grok agy; do reject --host fixture --cli "$family" "$brief" invalid; done
reject --host fixture --account worker "$brief" invalid
for flag in --split --orchestrator --exclusive-input; do reject "$flag" --host fixture "$brief" invalid; done
reject --host fixture --split --new-window "$brief" invalid
reject --host fixture --cli codex --sandbox "$brief" invalid
reject --host fixture --memory-mib 8192 "$brief" invalid
reject --host fixture --compact-window 250000 "$brief" invalid
reject --host fixture --task label "$brief" invalid
reject --host fixture --task '' "$brief" invalid
reject --host
reject --host --sandbox "$brief" invalid
reject --host fixture "$brief"
for id in pane-12 unknown formation-relay mail-nudge lead a.b 'a:b' -bad "$(printf '%065d' 1)"; do
  reject --host fixture "$brief" "$id"
done
for label in '' absent -bad 'bad label' 'Bad' 'fixture.'; do reject --host "$label" "$brief" invalid; done
for limit in 0 301 -1 bad; do
  expect 2 env FORMATION_REMOTE_SPAWN_TIMEOUT_S="$limit" "$cli" spawn --host fixture "$brief" invalid
  [[ ! -s "$a/calls" ]]
done
for edit in '.ssh = "-bad"' '.back = "-bad"' '.tmux = "relative"' 'del(.tmux)' \
            '.client = "/bad\n"' '.helper = "/bad path"' '.ingest = 1' '.cwd = null'; do
  jq ".fixture |= ($edit)" "$a/config" >"$hosts"
  reject --host fixture "$brief" invalid
done
cp "$a/config" "$hosts"
printf 'abc\0def' >"$a/invalid"
reject --host fixture "$a/invalid" invalid
: >"$a/invalid"
reject --host fixture "$a/invalid" invalid
printf '%262145s' x >"$a/invalid"
reject --host fixture "$a/invalid" invalid
printf 'fixture_password=%s\n%250000s' synthetic x >"$a/invalid"
expect 3 "$cli" spawn --host fixture "$a/invalid" invalid
[[ ! -s "$a/calls" ]]
expect 8 env FORMATION_MAILBOX="$a/split" "$cli" spawn --host fixture "$brief" invalid
[[ ! -s "$a/calls" ]]
echo '10 PASS option, config, reserved id, briefing and canonical mailbox refusals before SSH'

printf '%262144s' x >"$brief"
spawn 0 boundary
check_active boundary claude
mapfile -d '' -t words <"$b/boundary.args"
[[ "${words[2]}" == --permission-mode && "${words[3]}" == bypassPermissions ]]
close_worker boundary
echo '10b PASS 262144-byte briefing and default Claude permission mode'

grep -Fq 'spawn --host' "$bin/../skills/formation/SKILL.md"
bash "$root/scripts/check_portable_idioms.sh"
probe_root="$fixture/lint"
git init -q "$probe_root"
mkdir -p "$probe_root/scripts" "$probe_root/plugins/harness-formation/bin"
cp "$root"/scripts/{check_portable_idioms.sh,portable_idioms.allowlist} "$probe_root/scripts/"
cp "$helper" "$probe_root/plugins/harness-formation/bin/"
bash "$probe_root/scripts/check_portable_idioms.sh"
printf '\n%s %s\n' readlink '-f fixture' >>"$probe_root/plugins/harness-formation/bin/formation-remote-pane.sh"
rc=0; bash "$probe_root/scripts/check_portable_idioms.sh" 2>"$err" || rc=$?
[[ "$rc" == 1 ]]
grep -q 'bin/formation-remote-pane.sh:' "$err"
for file in "$client" "$helper"; do /bin/bash -n "$file"; done
echo '11 PASS documentation, helper portability scan and syntax'
echo 'test_remote_spawn: PASS'
