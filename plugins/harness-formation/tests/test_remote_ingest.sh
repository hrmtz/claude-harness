#!/bin/bash
# #398 S1. Every server, pane, token and mailbox belongs to this fixture.
set +x
set -Eeuo pipefail
trap 'echo "FAIL: test_remote_ingest line $LINENO" >&2' ERR
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
bin="$root/plugins/harness-formation/bin"
cli="$bin/formation"
client="$bin/formation-remote.sh"
fake="$here/fixtures/fake_ssh.sh"
fixture="$(mktemp -d /tmp/formation-ingest.XXXXXXXX)"
unset TMUX TMUX_PANE FORMATION_SELF FORMATION_PARENT FORMATION_PARENT_PANE \
  FORMATION_TEST_OPERATOR FORMATION_MAILBOX FORMATION_REGISTRY FORMATION_SESSION_ID \
  FORMATION_REMOTE_TOKEN FORMATION_REFUSE_LOG FORMATION_REMOTE_READ_TIMEOUT_S \
  FORMATION_REMOTE_WATCHDOG_S MAILBOX_IDENTITY_NOTE POISON FAULT TOKEN_FILE WORKER \
  LABEL PANE MID "${!FORMATION_REQUEST_@}"
export HOME="$fixture/home" FORMATION_HOME="$fixture/data" TMUX_TMPDIR="$fixture" \
  FORMATION_TEST_FIXTURE=1 TMPDIR="$fixture/tmp" LC_ALL=C
export FORMATION_REMOTE_INGEST_CMD="$cli" FORMATION_REMOTE_SSH="$fake" FORMATION_REMOTE_TARGET='host 1'
mkdir -p "$HOME" "$TMPDIR" "$fixture/stubs"
cleanup() {
  tmux -S "$fixture/tmux-$(id -u)/default" kill-server >/dev/null 2>&1 || :
  rm -rf -- "$fixture"
}
trap cleanup EXIT
# Ingest drops TMUX. The registering parent supplies the socket in its row.
[[ -z "${TMUX+x}${TMUX_PANE+x}" && "$TMUX_TMPDIR" == "$fixture" && "$fixture" != /tmp ]]
socket="$fixture/tmux-$UID/default"
mkdir -m 700 -p "${socket%/*}"
env -i PATH=/usr/bin:/bin HOME="$HOME" SHELL=/bin/bash TMUX_TMPDIR="$TMUX_TMPDIR" \
  FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$FORMATION_HOME" \
  tmux -S "$socket" -f /dev/null new-session -d -s fixture 'sleep 300'
[[ "$(tmux display-message -p '#{socket_path}')" == "$fixture/"* ]]
parent="$(tmux display-message -p '#{pane_id}')"
other="$(tmux new-window -dP -F '#{pane_id}' 'sleep 300')"
plain="$(tmux new-window -dP -F '#{pane_id}' 'sleep 300')"
tmux set-option -p -t "$parent" @formation_identity_locked parent
tmux set-option -p -t "$other" @formation_id legacy
registry="$FORMATION_HOME/formation/registry.jsonl"
remote="$FORMATION_HOME/formation/remote_registry.jsonl"
tokens="$FORMATION_HOME/remote-tokens"
canary="$tokens/worker.token"
out="$fixture/out" err="$fixture/err" raw="$fixture/input"
# shellcheck source=/dev/null
source "$bin/../lib/mailbox.sh"
# shellcheck source=/dev/null
source "$bin/../lib/portable.sh"

fail() { echo "FAIL: $1" >&2; exit 1; }
wait_file() {
  for _ in {1..400}; do [[ ! -s "$1" ]] || return 0; sleep 0.025; done
  fail "fixture timed out"
}
no_canary() {
  local rc=0
  grep -aFq -f "$canary" -- "$@" || rc=$?
  [[ "$rc" == 1 ]] || fail 'token present or canary check failed'
}
expect() {
  local expected="$1" rc=0
  shift
  "$@" >"$out" 2>"$err" || rc=$?
  [[ ! -f "$canary" ]] || no_canary "$out" "$err"
  [[ "$rc" == "$expected" ]] || fail "line ${BASH_LINENO[0]} expected $expected, got $rc"
}
in_pane() {
  local pane="$1" cmd result="$HOME/$1"
  shift
  printf -v cmd '%q ' "$@"
  rm -f "$result.rc"
  tmux respawn-pane -k -t "$pane" \
    "$cmd >'$result.out' 2>'$result.err'; echo \$? >'$result.rc'; sleep 300" || return 99
  wait_file "$result.rc"
  cat "$result.out"
  cat "$result.err" >&2
  return "$(<"$result.rc")"
}
register() {
  in_pane "$parent" env SSH_CONNECTION=fixture "$cli" remote-register "$1" --host fixture --pane %9 --cli codex
}
send() {
  FORMATION_REMOTE_TOKEN="$(<"${TOKEN_FILE:-$canary}")" FORMATION_SELF="${WORKER:-worker}" \
    FORMATION_HOST_LABEL="${LABEL:-fixture}" TMUX_PANE="${PANE:-%9}" "$client" "$@"
}
rows() { wc -l <"$MAILBOX_LOG"; }
badge() { tmux show-options -pqv -t "$1" @formation_mail_pending; }
clear_badge() { tmux set-option -pu -t "$parent" @formation_mail_pending; }
check_attempts() {
  [[ "$(wc -l <"$HOME/attempts")" == "$1" && "$(sort -u "$HOME/attempts" | wc -l)" == 1 ]]
  [[ -z "$(ls -A "$TMPDIR")" ]]
  while read -r pid; do
    if kill -0 "$pid" 2>/dev/null; then fail 'transport still alive'; fi
  done <"$HOME/senders"
  rm -f "$HOME/attempts" "$HOME/senders"
}
frame() {
  local body="$1"
  printf 'FORMATION-REMOTE 1\nverb=report\nworker=worker\nhost=fixture\npane=%%9\nmsg_id=%s\ntoken=%s\nlen=%s\n\n%s' \
    "${MID:-fixed-message-01}" "$(<"$canary")" "${2:-${#body}}" "$body" >"$raw"
}

# 1. A proven parent may itself be attached over SSH. Its route comes from the pane.
expect 0 register worker
jq -se --arg socket "$socket" --argjson pid "$(tmux -S "$socket" display-message -p '#{pid}')" \
  '.[0].tmux_socket == $socket and .[0].tmux_server_pid == $pid' "$remote" >/dev/null
[[ "$(<"$out")" == "id=worker token_file=$canary" && -n "$(find "$canary" -perm 0600)" ]]
[[ "$(<"$canary")" =~ ^[0-9a-f]{64}$ ]]
sid="$(jq -er '.session_id' "$remote")"
jq -se --arg pane "$parent" 'length == 1 and (.[0] | .id == "worker" and .host == "fixture"
  and .pane_id == "%9" and .parent_id == "parent" and .parent_pane == $pane and
  .state == "active" and .cli == "codex" and (.token_sha256 | length == 64))' "$remote" >/dev/null
body=$' \t進捗 \n\\\\ \n\n'
ln -s "$cli" "$fixture/command path"
FORMATION_REMOTE_INGEST_CMD="$fixture/command path" POISON=1 FAULT=noisy expect 0 send report "$body"
[[ "$(<"$out")" == 'ok seq=1 dup=0 signal=sent' && "$(badge "$parent")" == 1 && ! -e "$HOME/bad" ]]
grep -q 'signal=sent-directly' "$err"
check_attempts 1
expect 0 send "done" finished
[[ "$(<"$out")" == 'ok seq=2 dup=0 signal=sent' && "$(badge "$parent")" == 2 ]]
jq -se 'length == 1 and (.[0] | .state == "DONE_UNACKED" and .closed == false and
  .mailbox_seq == 2 and .worker_id == "worker" and .parent_id == "parent")' \
  "$FORMATION_HOME/requests/events.jsonl" >/dev/null
check_attempts 1
jq -se --arg sid "$sid" --arg text "$body" 'length == 2 and
  all(.[]; .from == "worker" and .to == "parent" and .session_id == $sid
    and (.msg_id | length >= 16) and (has("identity_note")|not)) and
  .[0].body == $text and .[1].body == "[DONE] finished"' "$MAILBOX_LOG" >/dev/null
clear_badge
tmux set-option -p -t "$parent" @formation_identity_locked replaced
expect 0 send report rerouted
[[ "$(<"$out")" == 'ok seq=3 dup=0 signal=unavailable' && -z "$(badge "$parent")" ]]
check_attempts 1
tmux set-option -p -t "$parent" @formation_identity_locked parent
notify="$MAILBOX_DIR/notify-locks/_${parent#%}.lock"
mv "$notify" "$fixture/notify"
mkdir "$notify"
expect 4 send report durable
[[ "$(<"$out")" == 'ok seq=4 dup=0 signal=failed' && "$(rows)" == 4 ]]
check_attempts 1
rmdir "$notify"
echo '1 PASS report, done, byte preservation, verified badge and signal failure'

# 2. Lost receipt, stale badge protection and an identical retry frame.
FAULT=drop expect 0 send report once
[[ "$(<"$out")" == 'ok seq=5 dup=1 signal=unavailable' && "$(rows)" == 5 ]]
check_attempts 2
no_canary "$HOME/committed"
clear_badge
MID="$(jq -r .msg_id < <(tail -n1 "$MAILBOX_LOG"))" frame once
# The token gate must wait for a concurrent registry writer to finish its row.
(
  python3 -IB -c 'import fcntl; fcntl.flock(202, fcntl.LOCK_EX)'
  printf '{"id":' >>"$remote"
  "$fake" 202>&- <"$raw" >"$out" 2>"$err" &
  pending=$!
  sleep 0.2
  kill -0 "$pending"
  printf '"unrelated","state":"closed"}\n' >>"$remote"
  exec 202>&-
  wait "$pending"
) 202>"$FORMATION_HOME/formation/registry.lock"
no_canary "$out" "$err"
[[ -z "$(badge "$parent")" && "$(<"$out")" == 'ok seq=5 dup=1 signal=unavailable' ]]
mv "$remote" "$fixture/valid"
{ printf '{"id":\n'; cat "$fixture/valid"; } >"$remote"
# A damaged registry fails closed for ingest, as it does for remote-close.
expect 8 "$fake" <"$raw"
[[ "$(<"$out")" == 'refused=8 reason=identity' ]]
cat "$fixture/valid" >"$remote"
{ printf '{"id":\n'; } >>"$remote"
expect 8 "$fake" <"$raw"
# A non-object row, and a closed row whose id is not a string, are damage too:
# skipping them would revive the earlier active row.
{ cat "$fixture/valid"; printf '"stray"\n'; } >"$remote"
expect 8 "$fake" <"$raw"
{ cat "$fixture/valid"; tail -n1 "$fixture/valid" | jq -c '.state = "closed" | del(.id)'; } >"$remote"
expect 8 "$fake" <"$raw"
expect 2 in_pane "$parent" "$cli" remote-close worker
grep -Fq "$remote is damaged" "$err"
mv "$fixture/valid" "$remote"
echo '2 PASS lost reply, one row, no repeated badge'

# 3. Total deadline includes EOF. Invalid frames never reach the mailbox.
FAULT=truncate expect 2 send report truncated
check_attempts 1
FAULT=trickle FORMATION_REMOTE_READ_TIMEOUT_S=0.35 expect 2 send report slow-stream
check_attempts 1
frame x 3; printf '\0y' >>"$raw"
expect 2 "$fake" <"$raw"
frame x; printf '\0' >>"$raw"
expect 2 "$fake" <"$raw"
frame $'\xed\xa0\x80'
expect 2 "$fake" <"$raw"
printf -v max '%65536s' x
frame "${max}x"
expect 2 "$fake" <"$raw"
[[ "$(<"$out")" == 'refused=2 reason=len' ]]
frame x 0
expect 2 "$fake" <"$raw"
[[ "$(<"$out")" == 'refused=2 reason=len' ]]
frame x; printf 'junk' >>"$raw"
expect 2 "$fake" <"$raw"
frame x
for extra in 'verb=done' 'extra=unknown' 'to=worker' 'to='; do
  { printf 'FORMATION-REMOTE 1\n%s\n' "$extra"; tail -n +2 "$raw"; } >"$fixture/bad"
  expect 2 "$fake" <"$fixture/bad"
done
for field in verb worker host pane msg_id token len; do
  grep -v "^$field=" "$raw" >"$fixture/bad"
  expect 2 "$fake" <"$fixture/bad"
  [[ "$(<"$out")" == "refused=2 reason=$field" ]]
done
printf 'FORMATION-REMOTE 1\n%4096s' x >"$fixture/bad"
expect 2 "$fake" <"$fixture/bad"
{ printf 'FORMATION-REMOTE 1\nve\0rb=report\n'; tail -n +3 "$raw"; } >"$fixture/bad"
expect 2 "$fake" <"$fixture/bad"
{ cat "$raw"; sleep 0.6; } | FORMATION_REMOTE_READ_TIMEOUT_S=0.2 expect 2 "$fake"
[[ "$(<"$out")" == 'refused=2 reason=timeout' && "$(rows)" == 5 ]]
# Each wait is within the budget by itself, the complete frame is not.
{ head -n1 "$raw"; sleep 0.35; tail -n +2 "$raw"; sleep 0.35; } |
  FORMATION_REMOTE_READ_TIMEOUT_S=0.5 expect 2 "$fake"
[[ "$(<"$out")" == 'refused=2 reason=timeout' && "$(rows)" == 5 ]]
expect 0 send report "$max"
check_attempts 1
[[ "$(rows)" == 6 ]]
echo '3 PASS framing, deadline, NUL, trailing bytes and UTF-8'

# 4. One active row must match all claims. A legacy parent is a valid route.
expect 0 in_pane "$other" env FORMATION_SELF=stale TMUX_PANE="$plain" "$cli" \
  remote-register second --host fixture --pane %9 --cli codex
WORKER=second TOKEN_FILE="$tokens/second.token" expect 0 send report legacy
check_attempts 1
[[ "$(badge "$other")" == 7 ]]
tail -n1 "$MAILBOX_LOG" | jq -e '.to == "legacy"' >/dev/null
expect 8 in_pane "$parent" "$cli" remote-close second
[[ -f "$tokens/second.token" ]]
TOKEN_FILE="$tokens/second.token" expect 8 send report wrong-token
PANE=%8 expect 8 send report wrong-pane
LABEL=other expect 8 send report wrong-label
WORKER=second expect 8 send report wrong-worker
tail -n1 "$remote" | jq -c 'del(.state)' >"$fixture/incomplete"
cat "$fixture/incomplete" >>"$remote"
WORKER=second TOKEN_FILE="$tokens/second.token" expect 8 send report missing-state
[[ "$(rows)" == 7 && "$(wc -l <"$HOME/attempts")" == 5 ]]
rm "$HOME/attempts" "$HOME/senders" "$HOME/committed"

# A valid last row without its newline is completed before the next append.
head -c -1 "$remote" >"$fixture/no-eol" && cat "$fixture/no-eol" >"$remote"
expect 0 register closing
jq -Rne '[inputs | fromjson | objects] | length > 1' "$remote" >/dev/null
cp "$tokens/closing.token" "$fixture/closing.token"
closing_send() { WORKER=closing TOKEN_FILE="$fixture/closing.token" send report closing; }
FAULT=drop-close closing_send >"$fixture/lost.out" 2>"$fixture/lost.err" &
pending=$!
wait_file "$HOME/committed"
expect 0 in_pane "$parent" "$cli" remote-close closing
[[ ! -e "$tokens/closing.token" ]]
touch "$HOME/closed"
rc=0; wait "$pending" || rc=$?
[[ "$rc" == 75 && "$(rows)" == 8 ]]
grep -q 'outcome unknown, do not resend' "$fixture/lost.err"
check_attempts 2
expect 8 closing_send
[[ "$(<"$out")" == 'refused=8 reason=identity' && "$(rows)" == 8 ]]
check_attempts 1
echo '4 PASS registration gate, legacy parent, close and unknown outcome after reply loss'

# 5. The remote entry point grants no extra authority to the local CLI.
claim=(env MAILBOX_CALLER_CONTEXT=remote_worker FORMATION_SELF=worker FORMATION_PARENT=parent)
expect 8 "${claim[@]}" "$cli" report forged
expect 8 in_pane "$plain" "${claim[@]}" "$cli" report forged
[[ "$(rows)" == 8 ]]
expect 8 "$cli" remote-close worker
expect 8 "$cli" remote-register outside --host fixture --pane %9 --cli codex
expect 8 in_pane "$plain" env FORMATION_SELF=stale "$cli" remote-register unnamed --host fixture --pane %9 --cli codex
expect 8 in_pane "$parent" env FORMATION_MAILBOX="$HOME/other" "$cli" remote-register split --host fixture --pane %9 --cli codex
[[ ! -e "$tokens/outside.token" && ! -e "$tokens/unnamed.token" && ! -e "$tokens/split.token" ]]
echo '5 PASS local identity gate and canonical parent mailbox'

# 6. Reserve both registries, live locks and aliases, fixed senders and closed ids.
before="$(wc -l <"$remote")"
for id in formation-relay mail-nudge unknown pane-12 parent legacy; do
  expect 2 register "$id"
  [[ ! -e "$tokens/$id.token" ]]
done
printf 'keep\n' >"$tokens/staged.token"
expect 2 register staged
[[ "$(<"$tokens/staged.token")" == keep ]]
expect 2 register worker
expect 2 register closing
[[ "$(wc -l <"$remote")" == "$before" ]]
expect 2 in_pane "$plain" "$cli" register --cli codex worker
expect 2 in_pane "$plain" "$cli" register --cli codex closing
printf 'fixture\n' >"$fixture/brief.md"
expect 2 in_pane "$parent" "$cli" spawn --sandbox "$fixture/brief.md" worker
grep -q 'remote id reserved' "$err"
[[ ! -s "$registry" && "$(tmux list-panes -a | wc -l)" == 3 ]]

# Reserve the name between spawn's first check and setting the new pane's lock.
cat >"$fixture/stubs/tmux" <<'STUB'
#!/bin/bash
PATH=/usr/bin:/bin
action="$1"
if [[ "$1" == -S ]]; then action="$3"; fi
case "$action" in
  new-window)
    "$CLI" remote-register late --host fixture --pane %9 --cli codex >/dev/null || exit 99 ;;
  send-keys) exit 99 ;;
esac
exec tmux "$@"
STUB
chmod +x "$fixture/stubs/tmux"
expect 2 in_pane "$parent" env CLI="$cli" PATH="$fixture/stubs:/usr/bin:/bin" \
  "$cli" spawn --new-window --sandbox "$fixture/brief.md" late
grep -q 'remote id reserved' "$err"
[[ -f "$tokens/late.token" && "$(tmux list-panes -a | wc -l)" == 3 ]]
rm "$fixture/stubs/tmux"
rm "$tokens/late.token"
expect 0 in_pane "$parent" "$cli" remote-close late

unique() { bash -c 'source "$1"; registry_add_unique "$2" %91 fixture brief' _ "$cli" "$1"; }
expect 2 unique worker
expect 0 unique local-only
expect 2 register local-only
[[ ! -e "$tokens/local-only.token" ]]

# A failed read must not be interpreted as an empty file by any writer.
mv "$remote" "$fixture/good"
mkdir "$remote"
expect 2 unique blocked
expect 2 in_pane "$plain" "$cli" register --cli codex blocked
grep -Fq "$remote" "$err"
expect 2 register blocked
rmdir "$remote"
printf '{bad\n' >"$remote"
expect 2 unique blocked
[[ "$(<"$err")" == *"$remote"* && "$(wc -l <"$err")" == 1 ]]
expect 2 in_pane "$parent" "$cli" spawn --sandbox "$fixture/brief.md" blocked
[[ "$(<"$err")" == *"$remote"* && "$(<"$err")" != *jq:* ]]
expect 2 register blocked
mv "$fixture/good" "$remote"
mv "$registry" "$fixture/good"
printf '{bad\n' >"$registry"
expect 2 unique blocked
expect 8 register blocked
mv "$fixture/good" "$registry"
[[ ! -e "$tokens/blocked.token" && "$(wc -l <"$registry")" == 1 ]]

# Race a real local register against a remote register in a different pane.
{ a=0; register racing || a=$?; echo "$a" >"$fixture/a"; } >"$fixture/a.out" 2>"$fixture/a.err" &
pending=$!
b=0; in_pane "$plain" "$cli" register --cli codex racing >"$fixture/b.out" 2>"$fixture/b.err" || b=$?
wait "$pending"
[[ "$(( $(<"$fixture/a") + b ))" == 2 ]]
jq -se '[.[] | select(.id == "racing")] | length == 1' "$registry" "$remote" >/dev/null
expect 0 in_pane "$parent" "$cli" register --cli codex parent
local_pane="$(tmux new-window -dP -F '#{pane_id}' 'sleep 300')"
expect 0 in_pane "$local_pane" env FORMATION_PARENT=parent FORMATION_PARENT_PANE="$parent" \
  "$cli" register --cli codex local-worker
expect 0 in_pane "$local_pane" "${claim[@]}" "$cli" report local
tail -n1 "$MAILBOX_LOG" | jq -e '.from == "local-worker" and (has("msg_id") | not)' >/dev/null
echo '6 PASS fixed senders, live identities, cross-file reservation, race and local worker'

# 7. A reader waiting for more bytes cannot block local delivery.
mkfifo "$fixture/slow"
exec 8<>"$fixture/slow"
"$fake" 8>&- <"$fixture/slow" >"$out" 2>"$err" &
pending=$!
printf 'FORMATION-REMOTE 1\n' >&8
sleep 0.1
# shellcheck disable=SC2016 # Arguments belong to the child shell.
h_timeout 2 bash -c 'source "$1"; mailbox_append local-worker parent concurrent' \
  _ "$bin/../lib/mailbox.sh" >"$fixture/local"
kill -0 "$pending"
exec 8>&-
rc=0; wait "$pending" || rc=$?
[[ "$rc" == 2 && "$(<"$fixture/local")" == 10 ]]
for fault in hang garbled empty 126 127 255; do
  FAULT="$fault" FORMATION_REMOTE_WATCHDOG_S=1 expect 75 send report retry
  grep -Eq '^msg_id=[a-z0-9-]+ outcome unknown, do not resend; parent can check inbox' "$err"
  check_attempts 3
done
FAULT=hang FORMATION_REMOTE_TOKEN="$(<"$canary")" FORMATION_SELF=worker \
  FORMATION_HOST_LABEL=fixture TMUX_PANE=%9 "$client" report interrupted >"$out" 2>"$err" &
pending=$!
wait_file "$HOME/senders"
kill -TERM "$pending"
rc=0; wait "$pending" || rc=$?
[[ "$rc" == 143 && "$(rows)" == 10 ]]
check_attempts 1
echo '7 PASS concurrent local append, watchdog, ambiguous outcomes and interruption cleanup'

# 8. Isolate malformed historical rows from the live parent fixture.
(
  export FORMATION_MAILBOX="$fixture/check/log.jsonl"
  # shellcheck source=/dev/null
  source "$bin/../lib/mailbox.sh"
  # shellcheck disable=SC2317 # Called from the sourced mailbox_append.
  date() { echo '2000-01-01T00:00:00Z'; }
  [[ ! -e "$MAILBOX_SEQ_STATE" ]]
  expect 0 mailbox_append a b 'one'
  [[ ! -s "$err" ]]
  MAILBOX_IDENTITY_NOTE=note mailbox_append c d 'two' sid 0 >>"$out"
  cmp "$out" <(printf '1\n2\n')
  cmp "$MAILBOX_LOG" - <<'ROWS'
{"seq":1,"ts":"2000-01-01T00:00:00Z","from":"a","to":"b","body":"one","session_id":null}
{"seq":2,"ts":"2000-01-01T00:00:00Z","from":"c","to":"d","body":"two","session_id":"sid","identity_note":"note"}
ROWS
  printf '42\n{"seq":' >>"$MAILBOX_LOG"
  mid="fixture-message-01"
  expect 0 mailbox_append a b body sid 0 "$mid"
  [[ "$(<"$out")" == '3 0' && "$(rows)" == 5 ]]
  expect 0 mailbox_append a b body sid 0 "$mid"
  [[ "$(<"$out")" == '3 1' ]]
  expect 2 mailbox_append a other body sid 0 "$mid"
  expect 2 mailbox_append a b $'body\n' sid 0 "$mid"
  tail -n1 "$MAILBOX_LOG" >"$fixture/hit"
  cat "$fixture/hit" >>"$MAILBOX_LOG"
  expect 2 mailbox_append a b body sid 0 "$mid"
  for invalid in '"3"' 0 -1 1.5 null; do
    jq -c --argjson seq "$invalid" '.seq=$seq' "$fixture/hit" >"$MAILBOX_LOG"
    expect 2 mailbox_append a b body sid 0 "$mid"
    [[ "$(rows)" == 1 && ! -s "$out" ]]
  done
  for invalid in '' garbage '12\000'; do
    cp "$fixture/hit" "$MAILBOX_LOG"
    printf '%b' "$invalid" >"$MAILBOX_SEQ_STATE"
    expect 0 mailbox_append a b recovered
    [[ "$(wc -l <"$err")" == 1 && "$(<"$err")" == *warning*"$MAILBOX_SEQ_STATE"* ]]
    [[ "$(<"$out")" == 4 && "$(<"$MAILBOX_SEQ_STATE")" == 4 ]]
    tail -n1 "$MAILBOX_LOG" | jq -e '.seq == 4 and .body == "recovered"' >/dev/null
  done
  # shellcheck disable=SC2317 # Simulate a failed mailbox scan.
  jq() { return 1; }
  expect 2 mailbox_append a b new sid 0 fixture-message-02
  unset -f jq
  printf '%s\n' '#!/bin/bash' 'exit 1' >"$fixture/stubs/flock"
  chmod +x "$fixture/stubs/flock"
  PATH="$fixture/stubs:$PATH" expect 1 mailbox_append a b new sid 0 fixture-message-02
  [[ "$(rows)" == 2 && ! -s "$out" ]]
  # shellcheck disable=SC2317 # Fail after the row has reached the log.
  mv() { return 1; }
  expect 75 mailbox_append a b new sid 0 fixture-message-02
  [[ "$(rows)" == 3 && ! -s "$out" ]]
)
printf '%s\n' '#!/bin/bash' 'exit 1' >"$fixture/stubs/pgrep"
chmod +x "$fixture/stubs/pgrep"
trim() { PATH="$fixture/stubs:/usr/bin:/bin" "$bin/mailbox-retention" --keep-days 0 --keep-tail 0; }
frame $'payload\n'
# #400: the same valid frame and clean SSH environment, without the driver exemption.
receiver=(env -i PATH=/usr/bin:/bin HOME="$HOME" TMUX_TMPDIR="$TMUX_TMPDIR"
  FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$FORMATION_HOME" SSH_CONNECTION=fixture "${claim[@]}")
# shellcheck disable=SC2016 # Arguments belong to the child shell.
expect 8 in_pane "$local_pane" "${receiver[@]}" \
  bash -c 'exec "$1" remote-ingest <"$2"' _ "$cli" "$raw"
[[ "$(<"$out")" == 'refused=8 reason=identity' && "$(rows)" == 10 ]]
# Like sshd, run outside the local tmux process tree even when the suite is in a pane.
# shellcheck disable=SC2016 # Arguments belong to the child shell.
h_detach "${receiver[@]}" bash -c '
  sleep 0.3
  "$1" remote-ingest <"$2" >"$3" 2>"$4"
  echo $? >"$5"
' _ "$cli" "$raw" "$out" "$err" "$fixture/ssh.rc"
wait_file "$fixture/ssh.rc"
no_canary "$out" "$err"
[[ "$(<"$fixture/ssh.rc")" == 0 && "$(<"$out")" == 'ok seq=11 dup=0 signal=sent' ]]
tail -n1 "$MAILBOX_LOG" | jq -e '.from == "worker" and .to == "parent" and .seq == 11' >/dev/null
expect 0 trim
[[ "$(rows)" == 9 ]]
expect 0 "$fake" <"$raw"
[[ "$(<"$out")" == 'ok seq=11 dup=1 signal=unavailable' && "$(rows)" == 9 ]]
frame payload
expect 2 "$fake" <"$raw"
[[ "$(<"$out")" == 'refused=2 reason=msg_id' && "$(rows)" == 9 ]]
# Retain both fresh and nearly 24-hour-old rows, but let older ones expire.
jq -c 'if .seq == 1 then .ts=((now-86340)|todate)
       elif .seq == 2 then .ts=((now-86460)|todate) else . end' "$MAILBOX_LOG" >"$fixture/aged"
mv "$fixture/aged" "$MAILBOX_LOG"
expect 0 trim
jq -se 'length == 8 and any(.[]; .seq == 1) and all(.[]; .seq != 2)' "$MAILBOX_LOG" >/dev/null

# Kill only the writer subshell between log append and seq-state replacement.
rc=0
bash -c 'source "$1"; mv() { kill -KILL "$BASHPID"; }
  mailbox_append worker parent crash sid 0 crashed-message-01' \
  _ "$bin/../lib/mailbox.sh" >"$out" 2>"$err" || rc=$?
[[ "$rc" == 137 && ! -s "$out" && "$(<"$MAILBOX_SEQ_STATE")" == 11 ]]
expect 0 in_pane "$parent" "$cli" inbox
[[ "$(<"$MAILBOX_CURSOR_DIR/parent.txt")" == 12 ]]
jq -c '.ts="2000-01-01T00:00:00Z"' "$MAILBOX_LOG" >"$fixture/expired"
mv "$fixture/expired" "$MAILBOX_LOG"
chmod 000 "$MAILBOX_SEQ_STATE"
if [[ -r "$MAILBOX_SEQ_STATE" ]]; then
  # A privileged test runner can still read mode 000.
  mv "$MAILBOX_SEQ_STATE" "$fixture/state"
  mkdir "$MAILBOX_SEQ_STATE"
fi
expect 1 mailbox_append a parent blocked
expect 1 mailbox_append a parent blocked sid 0 blocked-message-01
expect 2 send report blocked
[[ "$(<"$out")" == 'refused=2 reason=mailbox' ]]
check_attempts 1
expect 2 trim
[[ "$(rows)" == 9 ]]
if [[ -d "$MAILBOX_SEQ_STATE" ]]; then
  rmdir "$MAILBOX_SEQ_STATE"
  mv "$fixture/state" "$MAILBOX_SEQ_STATE"
fi
chmod 600 "$MAILBOX_SEQ_STATE"
mkdir "$MAILBOX_SEQ_STATE.tmp"
expect 2 trim
[[ "$(rows)" == 9 ]]
rmdir "$MAILBOX_SEQ_STATE.tmp"
expect 0 trim
[[ ! -s "$MAILBOX_LOG" && "$(<"$MAILBOX_SEQ_STATE")" == 12 ]]
expect 0 send report unread
check_attempts 1
expect 0 in_pane "$parent" "$cli" inbox --count
[[ "$(<"$out")" == '1 13 '* ]]
MID=concurrent-message frame concurrent
pids=()
for i in {1..6}; do
  "$fake" <"$raw" >"$fixture/race$i.out" 2>"$fixture/race$i.err" &
  pids+=("$!")
done
for pid in "${pids[@]}"; do wait "$pid"; done
[[ "$(rows)" == 2 ]]
[[ "$(grep -hxc 'ok seq=14 dup=0 signal=sent' "$fixture"/race*.out | grep -c '^1$')" == 1 ]]
[[ "$(grep -hxc 'ok seq=14 dup=1 signal=unavailable' "$fixture"/race*.out | grep -c '^1$')" == 5 ]]
no_canary "$fixture"/race*.out "$fixture"/race*.err
FAULT=mismatch expect 75 send report mismatch
grep -q 'outcome unknown, do not resend' "$err"
check_attempts 3
[[ "$(rows)" == 3 ]]
echo '8 PASS byte compatibility, conflicts, torn tail, replay, crash, full trim and unread seq'

# 9. The canary is the random token minted only for this fixture. Sample the
# ingest process tree, never unrelated processes, and pass only paths in argv.
frame "accidental $(<"$canary")"
POISON=1 expect 3 "$fake" <"$raw"
[[ ! -e "$HOME/bad" && "$(<"$out")" == 'refused=3 reason=body' ]]
printf -v forbidden 'fixture_%s=%s' password blocked
FAULT=noisy expect 3 send report "$forbidden"
[[ "$(<"$out")" == 'refused=3 reason=body' ]]
check_attempts 1
[[ "$(rows)" == 3 && "$(wc -l <"$MAILBOX_DIR/refuse.log")" == 2 ]]
if grep -Fq blocked "$MAILBOX_DIR/refuse.log"; then fail 'refusal logged the body'; fi
frame safe
python3 -IB - "$fake" "$raw" "$canary" <<'PY'
from pathlib import Path
import subprocess, sys, time

transport, frame, staged = sys.argv[1:]
canary = Path(staged).read_bytes().strip()
seen = False
with open(frame, "rb") as stream, subprocess.Popen(
        [transport], stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
    while proc.poll() is None:
        pending = [proc.pid]
        while pending:
            pid = pending.pop()
            path = Path("/proc") / str(pid)
            try:
                argv = (path / "cmdline").read_bytes()
                assert canary not in argv, "token in argv"
                seen |= b"formation-remote-ingest" in argv
                children = (path / "task" / str(pid) / "children").read_text()
                pending.extend(map(int, children.split()))
            except (FileNotFoundError, ProcessLookupError):
                pass
        time.sleep(0.001)
    stdout, stderr = proc.communicate()
    assert seen and proc.returncode == 0 and stdout.count(b"\n") == 1
    assert canary not in stdout + stderr, "token in reply or diagnostic"
PY
no_canary "$remote" "$registry" "$MAILBOX_LOG" "$MAILBOX_DIR/refuse.log"
echo '9 PASS token canary absent from replies, diagnostics, registries, mailbox, audit and argv'

# A valid code point may straddle jq -R's 4095-byte read boundary (#529).
check_body() {
  expect 0 send report "$1"
  check_attempts 1
  tail -1 "$MAILBOX_LOG" | jq -j .body | cmp - <(printf '%s' "$1")
}
for n in 300 500 2000 8000; do
  printf -v pad '%*s' "$n" ''
  check_body "${pad// /a}"
  check_body "${pad// /検}"
done
for n in 4092 4093 4094 4095 4100 8000; do
  printf -v pad '%*s' "$n" ''
  check_body "${pad// /a}検"
done
printf -v pad '%5000s' ''
check_body "${pad// /a}"
for n in 1699 1999; do
  printf -v pad '%*s' "$n" ''
  check_body "a${pad// /検}"
done
before="$(rows)"
for broken in $'\xe6\xa4' $'\x80' $'\xf4\x90\x80\x80'; do
  frame "${max:0:4094}$broken"
  expect 2 "$fake" <"$raw"
  [[ "$(<"$out")" == 'refused=2 reason=body' && "$(rows)" == "$before" ]]
done
echo '9b PASS exact ASCII/UTF-8 bodies 17/17, invalid boundary sequences refused 3/3'

# The matching parent lock on the private default is insufficient on its own.
clear_badge
before="$(rows)"
jq -c 'del(.tmux_socket, .tmux_server_pid)' "$remote" >"$fixture/legacy-remote"
mv "$fixture/legacy-remote" "$remote"
expect 4 send report legacy-route
check_attempts 1
[[ "$(rows)" == "$((before + 1))" && -z "$(badge "$parent")" ]]
echo '9c PASS 1/1 legacy SSH report durable without a default-server badge'

# 10. Exercise the real checker and prove the client is inside its scan.
python3 -IB "$here/test_docs_match_dispatch.py" | grep -q 'remote-ingest'
bash "$root/scripts/check_portable_idioms.sh"
probe="$fixture/lint"
git init -q "$probe"
mkdir -p "$probe/scripts" "$probe/plugins/harness-formation/bin"
cp "$root"/scripts/{check_portable_idioms.sh,portable_idioms.allowlist} "$probe/scripts/"
cp "$client" "$probe/plugins/harness-formation/bin/"
git -C "$probe" add -N -- plugins/harness-formation/bin/formation-remote.sh
bash "$probe/scripts/check_portable_idioms.sh"
printf '\n%s %s\n' readlink '-f fixture' >>"$probe/plugins/harness-formation/bin/formation-remote.sh"
expect 1 bash "$probe/scripts/check_portable_idioms.sh"
grep -q 'bin/formation-remote.sh:' "$err"
/bin/bash -n "$client"
echo '10 PASS dispatch documentation, client portability scan and syntax'
echo 'test_remote_ingest: PASS'
