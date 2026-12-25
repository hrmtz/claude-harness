#!/bin/bash
# Shared S2/S3/S4 fixture. Source from a test with errexit, nounset and pipefail.
umask 077
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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

# Physical path: macOS /tmp is a symlink, and tmux reports the resolved socket path.
fixture="$(mktemp -d /tmp/formation-spawn.XXXXXXXX)"
fixture="$(cd "$fixture" && pwd -P)"
a="$fixture/a" b="$fixture/b"
data="$b/.formation-remote"
unset TMUX TMUX_PANE FORMATION_SELF FORMATION_PARENT FORMATION_PARENT_PANE \
  FORMATION_TEST_OPERATOR FORMATION_MAILBOX FORMATION_REGISTRY FORMATION_SESSION_ID \
  FORMATION_REFUSE_LOG FORMATION_REMOTE_TOKEN FORMATION_REMOTE_DIR FORMATION_REMOTE_SSH \
  FORMATION_REMOTE_SPAWN_TIMEOUT_S MAILBOX_IDENTITY_NOTE "${!FORMATION_REQUEST_@}" "${!FORMATION_REVIEW_@}"
export HOME="$a" FORMATION_HOME="$a/state" TMUX_TMPDIR="$a" FORMATION_TEST_FIXTURE=1 TMPDIR="$a/tmp" LC_ALL=C
registry="$FORMATION_HOME/formation/remote_registry.jsonl"
# shellcheck disable=SC2034 # Used by the tests that source this fixture.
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
  rm -rf -- "$fixture"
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
uuid() { cat /proc/sys/kernel/random/uuid 2>/dev/null || python3 -I -c 'import uuid; print(uuid.uuid4())'; }
# tmux falls back to the live server in /tmp when TMUX_TMPDIR does not exist.
other_mux() { [[ -d "$b" ]] || return 1; TMUX_TMPDIR="$b" PATH="$b/bin" "$mux" "$@"; }
latest() { jq -sce --arg id "$1" 'map(select(.id == $id)) | last' "$registry"; }
no_worker() {
  [[ ! -e "$data/w/$1" && ! -e "$data/s/$2" && ! -e "$data/b/$2.md" ]] || fail "state left for $1"
}
canary=''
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
for tool in cat date mkdir mkfifo mktemp mv od perl ps rm rmdir sh sleep touch tr wc; do
  ln -s "$(command -v "$tool")" "$b/bin/$tool"
done
if session_tool="$(command -v setsid)"; then
  ln -s "$session_tool" "$b/bin/setsid"
else
  # macOS has no setsid(1). Same contract as `setsid -w`: new session, wait, child's status.
  printf '#!/bin/bash\n[[ "$1" != -w ]] || shift\nexec %q -I -c %q "$@"\n' "$(command -v python3)" \
    'import subprocess, sys; sys.exit(subprocess.run(sys.argv[1:], start_new_session=True).returncode)' >"$b/bin/setsid"
  chmod +x "$b/bin/setsid"
fi
[[ ! -e "$b/bin/tmux" ]]
codex_fixture() {
  local tool
  for tool in bash dirname readlink python3; do
    ln -s "$(command -v "$tool")" "$b/bin/$tool"
  done
  ln -s "$(command -v 'timeout' || command -v 'gtimeout')" "$b/bin/timeout"
  mkdir -p "$b/login" "$b/profile/plugins/cache"
  echo '[]' >"$b/profile/plugins/harness-local-inventory.json"
  ln -s "$root/plugins/harness-core/bin/codex-cache-safe" "$b/login/codex-cache-safe"
  printf '%s\n' "$here/test_codex_gate.py" >"$b/codex-fixture"
  echo 'export CODEX_HOME="$HOME/profile" CODEX_REAL_BIN="$HOME/bin/codex"' | tee -a "$b/.zprofile" >>"$b/.bash_profile"
}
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
if [[ -f "$HOME/fail-$1" ]]; then exit 1; fi
if [[ -f "$HOME/noserver-$1" ]]; then echo 'no server running on /fixture' >&2; exit 1; fi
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
case "$fault/$verb" in
  drop-launch/launch|drop-gate/gate|drop-deliver/deliver) exit 255 ;;
  unbound-refusal/deliver) echo 'refused=2 verb=deliver reason=queue_refused'; exit 2 ;;
  double-gate/gate) printf '%s\n' "$result" ;;
  refuse-queue/gate) touch "$b/refuse-queue" ;;
  wrong-host/gate) result="${result/host=fixture/host=elsewhere}" ;;
  wrong-copy/gate) result="${result/briefing=/briefing=\/other}" ;;
  wrong-thread/gate) result="${result%thread=*}thread=00000000-0000-0000-0000-000000000001" ;;
  pause-gate/gate)
    echo ready >"$HOME/paused"
    while [[ ! -e "$HOME/resume" ]]; do sleep 0.025; done ;;
esac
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
IFS= read -r version
IFS= read -r verb
# Keep background ticks off the single request/reply FIFO during unrelated tests.
if [[ "$verb" == verb=heartbeat && ! -e "$HOME/heartbeat-on" ]]; then
  cat >/dev/null
  exit 255
fi
echo sent >>"$HOME/transport"
sleep 0.08
{ printf '%s\n%s\n' "$version" "$verb"; cat; } >"$HOME/in"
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
ingest=("$cli" remote-ingest) ingest_path=/usr/bin:/bin
# shortcut: macOS /bin/bash is 3.2 and the ingest needs bash 5 (#762); use PATH's bash until #762 is fixed.
# macOS sshd's PATH also has /usr/sbin:/sbin, where sha256sum lives.
if [[ "$OSTYPE" == darwin* ]]; then
  ingest=("$(command -v bash)" "${cli%/*}/formation-remote-ingest") ingest_path=/usr/bin:/bin:/usr/sbin:/sbin
fi
relay_loop() {
  local canonical rc reply
  # getpwuid reads the same passwd entry getent does; macOS has no getent (#571).
  canonical="$(python3 -I -c 'import os, pwd; print(pwd.getpwuid(os.getuid()).pw_dir)')/.formation"
  [[ "$FORMATION_HOME" == "$fixture/a/state" && "$FORMATION_HOME" != "$canonical" && -z "${TMUX:-}" ]]
  while :; do
    exec 8<"$b/in"
    rc=0
    reply="$(env -i HOME="$a" PATH="$ingest_path" TMUX_TMPDIR="$a" FORMATION_TEST_FIXTURE=1 \
      FORMATION_TEST_OPERATOR=1 FORMATION_HOME="$FORMATION_HOME" \
      "${ingest[@]}" <&8 8<&- 2>>"$a/ingest.err")" || rc=$?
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
if [[ "${0##*/}" == codex ]]; then
  if [[ "$1" == plugin ]]; then
    [[ ! -e "$HOME/refuse-queue" ]] || exit 1
    echo '{"marketplaces":[]}'
    exit 0
  fi
  if [[ "$1" == queue ]]; then
    [[ $# == 5 && "$2" == --thread && "$4" == --message ]] || exit 1
    id="$(<"$HOME/thread-$3")"
    sid="$(<"$HOME/.formation-remote/w/$id")"
    if [[ "$5" == "Formation hook check "* ]]; then
      python3 -IB "$(<"$HOME/codex-fixture")" --retry "$5" "$3" || exit 1
      echo checked >>"$HOME/$id.retries"
      exit 0
    fi
    [[ "$5" == "Formation bootstrap."*"Briefing copy on host 2: $HOME/.formation-remote/b/$sid.md"* &&
       -s "$HOME/.formation-remote/b/$sid.md" && -f "$HOME/.formation-remote/s/$sid/codex.sending" ]] || exit 1
    printf '%s' "$5" >"$HOME/$id.seed"
    echo "$3" >>"$HOME/$id.deliveries"
    [[ "$id" != uncertain ]] || exit 1
    exit 0
  fi
fi
id="$FORMATION_SELF"
[[ "$FORMATION_TEST_FIXTURE" == 1 && "$HOME" == "$TMUX_TMPDIR" && -z "$FORMATION_REMOTE_TOKEN" ]] || exit 99
[[ "$PATH" == "$HOME/login:$HOME/bin" ]] || exit 99
if command -v tmux >/dev/null; then exit 99; fi
printf '%s\0' "$@" >"$HOME/$id.args"
printf '%s %s\n' "${LANG-unset}" "${LC_ALL-unset}" >"$HOME/$id.locale"
pwd >"$HOME/$id.cwd"
if [[ "${0##*/}" == codex ]]; then
  sid="$(<"$FORMATION_REMOTE_DIR/w/$id")"
  [[ ! -e "$FORMATION_REMOTE_DIR/b/$sid.md" ]] || exit 1
  thread="$(python3 -IB "$(<"$HOME/codex-fixture")" --remote "${!#}" "$sid")" || exit 1
  echo "$id" >"$HOME/thread-$thread"
  exec 9<"$CODEX_HOME/sessions/rollout-fixture-$thread.jsonl"
  if [[ "$id" == review ]]; then
    printf 'Hooks need review PRIVATE-PANE\n'
    while [[ ! -f "$HOME/reviewed" ]]; do sleep 0.05; done
    printf '\033[2J\033[H'
    echo cleared >"$HOME/cleared"
  fi
  while [[ ! -s "$HOME/$id.deliveries" ]]; do sleep 0.1; done
fi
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
# The cache launcher can export errexit via SHELLOPTS. Negative probes need their status.
set +e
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
