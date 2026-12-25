#!/usr/bin/env bash
export FORMATION_TEST_FIXTURE=1 FORMATION_TEST_OPERATOR=1  # fixture state only; see mailbox_identity_registry (#335)
# Regression tests for `formation wait` (#833): one line on mail or a silent child.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PASS=0
FAIL=0
ok()  { PASS=$((PASS+1)); printf 'ok - %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf 'bad - %s\n' "$1"; }

TEST_TMP="$(mktemp -d)"
WAIT_PID=""
trap '[[ -n "$WAIT_PID" ]] && kill "$WAIT_PID" 2>/dev/null; rm -rf "$TEST_TMP"' EXIT
unset TMUX TMUX_PANE FORMATION_REMOTE_DIR
export HOME="$TEST_TMP/home" FORMATION_SELF=tester FORMATION_WAIT_INTERVAL=1
# A copy of the plugin, so the remote case can stub its remote client.
cp -R "$HERE/.." "$TEST_TMP/plugin"
BIN="$TEST_TMP/plugin/bin/formation"
mkdir -p "$HOME"

fresh() {
  export FORMATION_HOME="$TEST_TMP/home-$1"
  export FORMATION_MAILBOX="$FORMATION_HOME/mailbox/log.jsonl"
  mkdir -p "$FORMATION_HOME/formation" "$FORMATION_HOME/mailbox/cursor"
  : >"$FORMATION_MAILBOX"
  : >"$FORMATION_HOME/formation/registry.jsonl"
  printf '7\n' >"$FORMATION_HOME/mailbox/cursor/tester.txt"
}
mail() {  # seq from to body [ts]
  jq -cn --argjson seq "$1" --arg from "$2" --arg to "$3" --arg body "$4" \
    --arg ts "${5:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}" \
    '{seq:$seq, ts:$ts, from:$from, to:$to, body:$body}' >>"$FORMATION_MAILBOX"
}
child() { jq -cn --arg id "$1" '{id:$id, pane_id:"%1", parent_id:"tester"}' >>"$FORMATION_HOME/formation/registry.jsonl"; }
remote_child() {
  jq -cn --arg id "$1" --arg state "$2" '{id:$id, host:"east", parent_id:"tester", state:$state}' \
    >>"$FORMATION_HOME/formation/remote_registry.jsonl"
}
OUT="$TEST_TMP/out"
# Start a wait; give it up to $1 seconds to print.
start_wait() { : >"$OUT"; bash "$BIN" wait "${@:2}" >"$OUT" 2>"$TEST_TMP/err" & WAIT_PID=$!; WAIT_FOR="$1"; }
finished() {  # true when the wait exits with one line within WAIT_FOR seconds
  local i
  for ((i = 0; i < WAIT_FOR * 10; i++)); do
    kill -0 "$WAIT_PID" 2>/dev/null || { wait "$WAIT_PID"; WAIT_RC=$?; WAIT_PID=""; return 0; }
    sleep 0.1
  done
  kill "$WAIT_PID" 2>/dev/null; wait "$WAIT_PID" 2>/dev/null; WAIT_PID=""
  return 1
}
old=2026-01-01T00:00:00Z

# 1. Mail that arrived before the wait started ends it at once.
fresh before
mail 7 worker-a tester "already read" "$old"
mail 8 worker-b tester "unread before the wait" "$old"
start_wait 5
if finished && [[ "$WAIT_RC" == 0 && "$(cat "$OUT")" == "wait: mail unread=1 through_seq=8 from=worker-b" ]]; then
  ok "mail before the wait ends it with one line"
else bad "mail before the wait [$(cat "$OUT" "$TEST_TMP/err")]"; fi
[[ "$(<"$FORMATION_HOME/mailbox/cursor/tester.txt")" == 7 ]] && ok "the cursor is not moved" || bad "the cursor moved"

# 2. A review copy between others does not end it; later real mail does.
fresh during
mail 8 worker-a tester "[REVIEW-COPY request_id=r1] requester=worker-a reviewer=kimi-x subject"
mail 9 kimi-x tester "[VERDICT-COPY request_id=r1 verdict=PASS] reviewer=kimi-x requester=worker-a ok"
mail 10 worker-a someone-else "not ours"
start_wait 3
if finished; then bad "review copies or foreign mail ended the wait [$(cat "$OUT")]"
else ok "review copies between others and mail to others are ignored"; fi
start_wait 6
sleep 1.5
mail 11 worker-c tester "real mail during the wait"
if finished && [[ "$(cat "$OUT")" == "wait: mail unread=1 through_seq=11 from=worker-c" ]]; then
  ok "mail during the wait ends it"
else bad "mail during the wait [$(cat "$OUT" "$TEST_TMP/err")]"; fi

# 2b. A copy marker quoted after the first line is still the caller's mail.
# A marker at byte 0 stays suppressed (case 2). jq "(?m)^" would hide this row.
fresh quoted
mail 8 worker-b tester $'please read\n[REVIEW-COPY request_id=r1] not a copy row'
start_wait 5
if finished && [[ "$WAIT_RC" == 0 && "$(cat "$OUT")" == "wait: mail unread=1 through_seq=8 from=worker-b" ]]; then
  ok "quoted copy marker on line 2 still wakes"
else bad "quoted copy marker on line 2 [$(cat "$OUT" "$TEST_TMP/err")]"; fi

# 3. A silent child, counted from the wait's start when its last mail is older.
fresh silent
child kid-a
mail 8 kid-a lead "an old report to someone else" "$old"
SECONDS=0
start_wait 8 --silent-after 3s
if finished && [[ "$(cat "$OUT")" == "wait: silent child=kid-a for=0m last_mail=$old" ]]; then
  ok "a silent child ends the wait"
else bad "silent child [$(cat "$OUT" "$TEST_TMP/err")]"; fi
(( SECONDS >= 3 )) && ok "silence is counted from the start of the wait" || bad "fired after ${SECONDS}s"

# 4. Closed children are not reported: a reaped local, a closed remote, a child
# that finished with DONE, and a child that now belongs to another parent.
fresh closed
child moved
jq -cn '{id:"moved", pane_id:"%2", parent_id:"other"}' >>"$FORMATION_HOME/formation/registry.jsonl"
child finished
mail 7 finished tester "[DONE] all done (already read)" "$old"
remote_child gone active
remote_child gone closed
start_wait 4 --silent-after 1s
if finished; then bad "a closed child was reported [$(cat "$OUT")]"
else ok "closed, finished and moved children are not reported"; fi

# 5. An active remote child is watched like a local one.
fresh remote
remote_child far active
start_wait 5 --silent-after 1s
if finished && [[ "$(cat "$OUT")" == "wait: silent child=far for=0m last_mail=none" ]]; then
  ok "a silent remote child ends the wait"
else bad "remote child [$(cat "$OUT" "$TEST_TMP/err")]"; fi

# 6. A caller whose parent is remote also wakes on the parent's mail. The stub
# stands in for the remote client's metadata-only follow mode.
fresh remote-caller
STUB="$TEST_TMP/plugin/bin/formation-remote.sh"
cat >"$STUB" <<'EOF'
#!/bin/bash
[[ "$*" == "inbox --follow" ]] || exit 2
echo "seq=3 from=lead kind=REVIEW-COPY bytes=10"
sleep 2
echo "seq=4 from=lead kind=MSG bytes=12"
exec sleep 60
EOF
export FORMATION_REMOTE_DIR="$TEST_TMP/remote-dir"
start_wait 6
if finished && [[ "$(cat "$OUT")" == "wait: remote mail seq=4 from=lead kind=MSG" ]]; then
  ok "remote parent mail ends the wait; a remote review copy does not"
else bad "remote caller [$(cat "$OUT" "$TEST_TMP/err")]"; fi
LC_ALL=C pgrep -f "$STUB" >/dev/null && bad "the remote probe outlived the wait" || ok "the remote probe stops with the wait"
printf '#!/bin/bash\nexit 8\n' >"$STUB"
start_wait 5
if finished && [[ "$WAIT_RC" == 1 && "$(cat "$OUT")" == wait:\ remote\ inbox\ probe\ stopped* ]]; then
  ok "a failed remote probe ends the wait with one line instead of hanging"
else bad "failed probe [$(cat "$OUT" "$TEST_TMP/err")]"; fi
unset FORMATION_REMOTE_DIR

start_wait 2 --silent-after 0s
finished && [[ "$WAIT_RC" == 2 ]] && ok "a zero duration is refused" || bad "zero duration accepted"

printf '%d passed, %d failed\n' "$PASS" "$FAIL"
[[ "$FAIL" == 0 ]]
