#!/bin/bash
# #891 slice 4. Orders to a remote spawn through the S2 private servers and transports.
set +x +a
set -Eeuo pipefail
if [[ "$OSTYPE" != linux* ]]; then
  echo 'SKIP: test_remote_orders drives the host 1 ingest, which requires Linux and Bash 5; it runs in CI and the Ubuntu container'
  exit 0
fi
section=setup
trap 'echo "FAIL: test_remote_orders $section line $LINENO" >&2; cat "$b/client.out" "$b/client.err" >&2 2>/dev/null; tail -5 "$a/ingest.err" >&2' ERR
# shellcheck source-path=SCRIPTDIR
# shellcheck source=remote_fixture.sh
source "$(dirname "$0")/remote_fixture.sh"
local_registry="$FORMATION_HOME/formation/registry.jsonl"
ledger="$FORMATION_HOME/orders/events.jsonl"

# A slot runs in the proven worker pane, as in test_remote_inbox.
mkdir "$b/login"
cat >"$b/login/claude" <<'SH'
#!/bin/bash
while IFS= read -r slot; do
  if [[ "$slot" == exit ]]; then exit 0; fi
  (
    mapfile -d '' -t args <"$HOME/$slot.args"
    if [[ "$slot" == codex-child ]]; then export CODEX_SESSION_ID=fixture-root CODEX_THREAD_ID=fixture-child; fi
    if [[ "$slot" == codex-root ]]; then export CODEX_SESSION_ID=fixture-root CODEX_THREAD_ID=fixture-root; fi
    export SHELLOPTS token=''
    set -a
    "$FORMATION_REMOTE_CLIENT" "${args[@]}"
    echo "$?" >"$HOME/$slot.rc"
  ) >"$HOME/$slot.out" 2>"$HOME/$slot.err" &
done <>"$HOME/probe"
SH
chmod +x "$b/login/claude"
start_client() {
  local slot="$1"; shift
  rm -f "$b/$slot.rc"
  printf '%s\0' "$@" >"$b/$slot.args"
  echo "$slot" >"$b/probe"
}
call_as() {
  local slot="$1" code="$2"; shift 2
  start_client "$slot" "$@"
  wait_file "$b/$slot.rc"
  [[ "$(<"$b/$slot.rc")" == "$code" ]] ||
    fail "$section client ${BASH_LINENO[*]} expected $code, got $(<"$b/$slot.rc"): $(head -c 300 "$b/$slot.err") $(tail -3 "$a/ingest.err")"
}
call() { call_as client "$@"; }
# Feed one frame to the ingest directly. The token stays in files.
raw() {
  local code="$1" verb="$2" text="$3" prefix="${4:-message}" rc=0
  printf 'FORMATION-REMOTE 1\nverb=%s\nworker=primary\nhost=fixture\npane=%s\nmsg_id=%s\ntoken=%s\nlen=%s\n\n%s' \
    "$verb" "$pane" "$prefix-$RANDOM$RANDOM-fixture" "$(<"$canary")" "${#text}" "$text" |
    env -i HOME="$a" PATH="$ingest_path" TMUX_TMPDIR="$a" FORMATION_TEST_FIXTURE=1 \
      FORMATION_HOME="$FORMATION_HOME" FORMATION_TEST_OPERATOR=1 \
      "${ingest[@]}" >"$a/raw" 2>"$a/raw.err" || rc=$?
  [[ "$rc" == "$code" ]] || fail "$section ingest ${BASH_LINENO[*]} expected $code, got $rc"
}
field() { sed -n "s/.* $1=\([^ ]*\).*/\1/p" "$a/raw" | perl -MMIME::Base64 -e 'local $/; print decode_base64(<STDIN>)'; }

section=refusals
# A registered lead with its server binding, so an objection can signal it.
jq -cn --arg p "$parent" --arg s "$(tmux display-message -p '#{socket_path}')" \
  --argjson pid "$(tmux display-message -p '#{pid}')" \
  '{id:"lead",pane_id:$p,tmux_socket:$s,tmux_server_pid:$pid}' >"$local_registry"
spawn 0 primary --cli claude
sid="$(<"$data/w/primary")"
read -r _ pane <"$data/s/$sid/pane"
canary="$data/s/$sid/token"
marker="$FORMATION_HOME/formation/remote-orders.$sid"
expect 0 "$cli" remote-register manual --host fixture --pane %99 --cli claude
expect 2 "$cli" order --why test manual "inspect"
grep -Fq 'hand-registered remote pane' "$err"
# Until its client has called once, the spawn has not declared support.
[[ ! -e "$marker" ]]
expect 2 "$cli" order --why test primary "inspect"
grep -Fq 'remote orders need a client' "$err"
[[ ! -s "$ledger" ]]
# Frames from an old client carry no orders1- prefix and get the old inbox reply.
raw 0 inbox after=0
raw 0 report old-client
[[ ! -e "$marker" ]] && ! grep -q ' orders=' "$a/raw"
call 0 report started
[[ "$(python3 -IB -c 'import os, sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777))' "$marker")" == 0o600 ]]
echo '1 PASS hand-registered panes and clients without support are refused at order'

section=inbox
expect 0 "$cli" order --why "check the fixture" --free "pick cases" primary "inspect inputs"
grep -Fxq 'ord-1 primary OPEN' "$out"
tail -1 "$mailbox" | jq -e '.from == "lead" and .to == "primary" and .body == "[ORDER ord-1]"' >/dev/null
# A remote recipient pulls: no signal is attempted for it.
! grep -q 'signal=' "$err"
call 0 inbox
out_text="$(<"$b/client.out")"
[[ "$out_text" == "== ORDERS =="$'\n'"ord-1 order OPEN from=lead to=primary"* ]]
grep -Fxq '  | text: inspect inputs' "$b/client.out"
grep -Fxq '  | free: pick cases' "$b/client.out"
grep -Fxq '  formation-remote.sh ack ord-1 <reading> or formation-remote.sh object ord-1 <reason>' "$b/client.out"
grep -Fq '[ORDER ord-1]' "$b/client.out"
cursor_mark="$(<"$data/s/$sid/cursor")"
# The ledger section is separate from the mail cursor: it stays until answered.
call 0 inbox
grep -Fq 'ord-1 order OPEN' "$b/client.out"
grep -Fxq '(empty)' "$b/client.out"
[[ "$(<"$data/s/$sid/cursor")" == "$cursor_mark" ]]
raw 0 inbox "meta_after=$((cursor_mark - 1))" orders1
[[ "$(field data)" == "seq=$cursor_mark from=lead kind=ORDER bytes=13" ]]
! grep -q ' orders=' "$a/raw"
echo '2 PASS ledger view above the mail, separate from the cursor; Monitor sees kind=ORDER'

section=done
before="$(wc -l <"$mailbox")"
call 2 done finished
grep -Fxq 'refused=2 reason=open_orders' "$b/client.out"
# The fixture keeps the ingest's stderr on host 1; SSH would carry it to the client.
grep -Fq 'answer ord-1 before done' "$a/ingest.err"
[[ "$(wc -l <"$mailbox")" == "$before" ]]
echo '3 PASS done is refused with exit 2 while a binding order is open'

section=answers
call_as codex-child 8 ack ord-1 "checking the inputs"
grep -Fq 'Codex subagent' "$b/codex-child.err"
call 2 ack ord-1 ""
call 2 ack ord-x "reading"
call 6 ack ord-1 "ok"
grep -Fxq 'refused=6 reason=order' "$b/client.out"
grep -Fq 'own words' "$a/ingest.err"
call 6 resolve ord-1 "done early"
grep -Fq 'read it back first' "$a/ingest.err"
call 3 ack ord-1 "password=fixture-secret-value"
call_as codex-root 0 ack ord-1 "checking the inputs"
grep -Fxq 'ok verb=answer order=ord-1 state=IN_FORCE' "$b/codex-root.out"
# A repeated answer prints the present state and writes nothing.
rows="$(wc -l <"$ledger")"
call 0 ack ord-1 "checking the inputs"
grep -Fxq 'ok verb=answer order=ord-1 state=IN_FORCE' "$b/client.out"
[[ "$(wc -l <"$ledger")" == "$rows" ]]
call 6 ack ord-1 "a different reading"
expect 0 "$cli" orders
grep -Fq 'ord-1 order IN_FORCE from=lead to=primary' "$out"
grep -Fxq '  | read back: checking the inputs' "$out"
expect 0 "$cli" inbox
grep -Fq 'ord-1 read from=primary' "$out"
call 0 inbox
! grep -q 'ord-1' "$b/client.out"
call 0 resolve ord-1 "inputs valid"
grep -Fxq 'ok verb=answer order=ord-1 state=OVER' "$b/client.out"
# A lost receipt: the retry of the closing answer reports OVER, it is not refused.
call 0 resolve ord-1 "inputs valid"
grep -Fxq 'ok verb=answer order=ord-1 state=OVER' "$b/client.out"
call 6 resolve ord-1 "another result"
expect 0 "$cli" order --why "second pass" primary "inspect outputs"
before="$(wc -l <"$mailbox")"
call 0 object ord-2 "need the data first"
grep -Fxq 'ok verb=answer order=ord-2 state=OBJECTED' "$b/client.out"
# The objection rings the sender, whose move it is.
[[ "$(wc -l <"$mailbox")" == $((before + 1)) ]]
tail -1 "$mailbox" | jq -e '.from == "primary" and .to == "lead" and .body == "[ORDER ord-2]"' >/dev/null
expect 0 "$cli" orders
grep -Fxq '  | objection: need the data first' "$out"
call 6 object ord-2 "again"
call 6 ack ord-9 "no such order"
call 0 report 'still working'
echo '4 PASS answer verb: read-back, objection, resolve, refusals and Codex subagents'

section=cost
# rows read per inbox call = every ledger row. Pad with orders to another recipient.
jq -c 'select(.request_id == "ord-2" and .event == "order")' "$ledger" >"$a/template"
python3 -IB - "$a/template" "$ledger" <<'PY'
import json, sys
row = json.loads(open(sys.argv[1]).read().splitlines()[0])
with open(sys.argv[2], "a") as out:
    for n in range(3, 4621):
        out.write(json.dumps(dict(row, request_id=f"ord-{n}", worker_id="manual")) + "\n")
PY
measure() {
  local prefix="$1" n start
  for n in 1 2 3 4 5; do
    start="$(perl -MTime::HiRes=time -e 'printf "%.0f", time * 1000')"
    raw 0 inbox "after=$cursor_mark" "$prefix"
    echo $(( $(perl -MTime::HiRes=time -e 'printf "%.0f", time * 1000') - start ))
  done | sort -n | sed -n 3p
}
plain="$(measure message)"
with="$(measure orders1)"
# The objection is the sender's move, so nothing is owed here; the view still read every row.
grep -Eq ' orders=$' "$a/raw"
echo "cost: remote inbox, $(wc -l <"$ledger") ledger rows ($(wc -c <"$ledger") bytes): median ${plain} ms without the view, ${with} ms with it"
echo '5 PASS cost measured'

section=large
# Several large open orders exceed one argument and the page budget; mail still arrives.
long="$(printf 'check this part of the inputs %.0s' {1..300})"
for n in 1 2 3 4 5 6 7; do expect 0 "$cli" order --why "large $n" primary "$long $n"; done
call 0 inbox
grep -Fxq '(more orders: answer these, then run inbox again)' "$b/client.out"
grep -Fq '[ORDER ord-' "$b/client.out"
(( $(wc -c <"$b/client.out") < 40000 ))
echo '6 PASS a large orders section is capped at a line and the mail page still arrives'

section=damaged
# A torn remote registry row refuses remote recipients but leaves local views working.
cp "$registry" "$a/registry.good"
printf '{"id":' >>"$registry"
expect 0 "$cli" orders
expect 2 "$cli" order --why test primary "inspect"
cp "$a/registry.good" "$registry"
echo '7 PASS a damaged remote registry stops remote orders only'

section=close
close_worker primary
expect 0 "$cli" orders --all
grep -Eq '^ord-2 request OVER \(recipient gone\) from=lead to=primary$' "$out"
[[ ! -e "$marker" ]]
# A later spawn under the same id starts empty.
expect 2 "$cli" order --why test primary "inspect"
close_worker manual
echo '8 PASS remote-close ends orders like reap and prunes the support mark'
echo 'test_remote_orders: PASS'
