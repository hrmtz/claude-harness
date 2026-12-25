#!/bin/bash
# formation rebind-remote (#821): after a tmux server restart, the parent's remote
# rows still name the old pane, socket and server PID. Synthetic rows only; every
# server is a private one owned by this fixture.
set +x
set -Eeuo pipefail
trap 'echo "FAIL: test_rebind_remote line $LINENO" >&2' ERR
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
bin="$root/plugins/harness-formation/bin"
cli="$bin/formation"
fixture="$(mktemp -d /tmp/formation-rebind.XXXXXXXX)"
unset TMUX TMUX_PANE STY ZELLIJ ZELLIJ_SESSION_NAME FORMATION_SELF FORMATION_PARENT \
  FORMATION_PARENT_PANE FORMATION_TEST_OPERATOR FORMATION_MAILBOX FORMATION_REGISTRY \
  FORMATION_SESSION_ID FORMATION_REMOTE_TOKEN FORMATION_REFUSE_LOG MAILBOX_IDENTITY_NOTE \
  POISON FAULT "${!FORMATION_REQUEST_@}"
export HOME="$fixture/home" FORMATION_HOME="$fixture/data" TMUX_TMPDIR="$fixture" \
  FORMATION_TEST_FIXTURE=1 TMPDIR="$fixture/tmp" HISTFILE=/dev/null LC_ALL=C
mkdir -p "$HOME" "$TMPDIR"
socket="$fixture/tmux-$UID/default"  # the parent's new server, on the old path
other="$fixture/other.sock"          # a live server of another parent
cleanup() {
  tmux -S "$socket" kill-server >/dev/null 2>&1 || :
  tmux -S "$other" kill-server >/dev/null 2>&1 || :
  rm -rf -- "$fixture"
}
trap cleanup EXIT
[[ -z "${TMUX+x}${TMUX_PANE+x}" && "$TMUX_TMPDIR" == "$fixture" && "$fixture" != /tmp &&
   "$FORMATION_HOME" != "$(cd ~ 2>/dev/null; pwd)/.formation" ]]
mkdir -m 700 -p "${socket%/*}"
for s in "$socket" "$other"; do
  env -i PATH="$PATH" HOME="$HOME" SHELL=/bin/bash TMUX_TMPDIR="$TMUX_TMPDIR" \
    FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$FORMATION_HOME" \
    tmux -S "$s" -f /dev/null new-session -d -s fixture 'sleep 300'
done
[[ "$(tmux display-message -p '#{socket_path}')" == "$socket" ]]
lead="$(tmux display-message -p '#{pane_id}')"
pid="$(tmux display-message -p '#{pid}')"
tmux set-option -p -t "$lead" @formation_identity_locked lead
opane="$(tmux -S "$other" display-message -p '#{pane_id}')"
opid="$(tmux -S "$other" display-message -p '#{pid}')"
tmux -S "$other" set-option -p -t "$opane" @formation_identity_locked other-lead
dir="$FORMATION_HOME/formation"
registry="$dir/registry.jsonl" remote="$dir/remote_registry.jsonl"
out="$fixture/out" err="$fixture/err" raw="$fixture/raw"

fail() { echo "FAIL: $1" >&2; exit 1; }
expect() {
  local expected="$1" rc=0
  shift
  "$@" >"$out" 2>"$err" || rc=$?
  [[ "$rc" == "$expected" ]] || fail "line ${BASH_LINENO[0]} expected $expected, got $rc: $(head -c 300 "$err")"
}
in_pane() {
  local pane="$1" cmd result="$HOME/pane"
  shift
  printf -v cmd '%q ' "$@"
  rm -f "$result.rc"
  tmux respawn-pane -k -t "$pane" "$cmd >'$result.out' 2>'$result.err'; echo \$? >'$result.rc'; sleep 300"
  for _ in {1..400}; do [[ ! -s "$result.rc" ]] || break; sleep 0.025; done
  [[ -s "$result.rc" ]] || fail "pane command timed out"
  cat "$result.out"; cat "$result.err" >&2
  return "$(<"$result.rc")"
}
rebind() { in_pane "$lead" "$cli" rebind-remote "$@"; }
sha() { shasum -a 256 "$@" | cut -d' ' -f1; }
# Report as a host-2 worker, as sshd runs the ingest (see test_registry_repair_parent_pane.sh).
report() {
  local worker="$1" body="$2" result="$HOME/ingest"
  printf 'FORMATION-REMOTE 1\nverb=report\nworker=%s\nhost=fixture\npane=%%9\nmsg_id=%s\ntoken=%s\nlen=%s\n\n%s' \
    "$worker" "$3" "$(<"$FORMATION_HOME/remote-tokens/$worker.token")" "${#body}" "$body" >"$raw"
  rm -f "$result.rc"
  ( (env -i PATH="$PATH" HOME="$HOME" LANG=C.UTF-8 FORMATION_TEST_FIXTURE=1 FORMATION_TEST_OPERATOR=1 \
      FORMATION_HOME="$FORMATION_HOME" TMUX_TMPDIR="$TMUX_TMPDIR" \
      bash "$bin/formation-remote-ingest" <"$raw" >"$result.out" 2>"$result.err"
    echo $? >"$result.rc") & )
  for _ in {1..600}; do [[ ! -s "$result.rc" ]] || break; sleep 0.025; done
  [[ -s "$result.rc" ]] || fail "ingest timed out"
  cat "$result.out"; cat "$result.err" >&2
  return "$(<"$result.rc")"
}

# Fixture: the lead registers its children, then comes back on a new server.
for worker in child-a child-b child-c other-a other-b; do
  in_pane "$lead" env SSH_CONNECTION=fixture "$cli" remote-register "$worker" --host fixture --pane %9 --cli claude >/dev/null
done
jq -cn --arg pane "$lead" --arg s "$socket" --argjson p "$pid" \
  '{id:"lead",pane_id:$pane,session_id:"lead-session",cli:"claude",tmux_socket:$s,tmux_server_pid:$p}' >>"$registry"
# child-a: the old socket is gone. child-b: the path came back with a new server.
# other-a: another parent, live on its own server. other-b: another parent, dead binding.
jq -c --arg gone "$fixture/gone.sock" --arg s "$socket" --arg o "$other" --arg op "$opane" --argjson opid "$opid" '
  .parent_pane = "%77" | .tmux_server_pid = 4242
  | if .id == "child-a" then .tmux_socket = $gone
    elif .id == "child-b" then .tmux_socket = $s
    elif .id == "child-c" then .state = "closed" | .tmux_socket = $gone
    elif .id == "other-a" then .parent_id = "other-lead" | .parent_pane = $op | .tmux_socket = $o | .tmux_server_pid = $opid
    else .parent_id = "other-lead" | .tmux_socket = $gone end' "$remote" >"$fixture/rows"
mv "$fixture/rows" "$remote"
cp "$remote" "$fixture/remote.base"
base_local="$(sha "$registry")"

# Before: mail arrives, the signal fails (exit 4).
expect 4 report child-a 'before rebind' fixed-message-01
[[ "$(<"$out")" == 'ok seq='*' dup=0 signal=failed' ]]
echo "control: report before rebind signal=failed rc=4 1/1"
# Named ids take the same path (at 878fa01 this refused with already-bound).
expect 0 python3 -IB "$root/plugins/harness-formation/lib/registry_repair_parent_pane.py" "$dir" child-a
grep -q "^plan id=child-a parent=lead pane=%77->$lead server=rebound\$" "$out" || fail "named: $(<"$out") $(<"$err")"
echo "named dry run: dead binding planned 1/1"

# Live binding: a child of this lead bound to the live server of another parent is refused.
jq -c --arg o "$other" --arg op "$opane" --argjson opid "$opid" \
  '.id = "child-live" | .parent_id = "lead" | .parent_pane = "%5" | .tmux_socket = $o | .tmux_server_pid = $opid' \
  <(tail -1 "$fixture/remote.base") >>"$remote"
r="$(sha "$remote")"
for mode in "" --apply; do
  expect 5 rebind $mode
  grep -q '^refuse id=child-live reason=already-bound$' "$out" || fail "live: $(<"$out")"
  [[ "$(sha "$remote")" == "$r" && "$(sha "$registry")" == "$base_local" ]]
done
[[ ! -e "$HOME/sanada_backup_persistent" ]]
cp "$fixture/remote.base" "$remote"
echo "live binding: refused already-bound 2/2 (dry run and apply), byte-identical 1/1, no backup 1/1"

# Not the caller's lock: a run from another pane of no identity is refused before any read.
nopane="$(tmux new-window -dP -F '#{pane_id}' 'sleep 300')"
rc=0; in_pane "$nopane" "$cli" rebind-remote >"$out" 2>"$err" || rc=$?
[[ "$rc" != 0 && "$(sha "$remote")" == "$(sha "$fixture/remote.base")" ]] || fail "unlocked caller rc=$rc"
echo "unlocked caller pane: refused 1/1"

# Dry run, then apply: child-a and child-b move to the new pane, socket and PID.
expect 0 rebind
[[ "$(grep -c "^plan id=child-[ab] parent=lead pane=%77->$lead server=rebound\$" "$out")" == 2 ]] || fail "dry: $(<"$out")"
grep -q '^dry-run planned=2/2 current=0 refused=0$' "$out"
[[ "$(sha "$remote")" == "$(sha "$fixture/remote.base")" ]]
expect 0 rebind --apply
grep -q '^applied planned=2/2 current=0 refused=0$' "$out" || fail "apply: $(<"$out")"
backup="$(sed -n 's/^backup=//p' "$out")"
[[ "$backup" == "$HOME/sanada_backup_persistent/remote_registry_"* ]]
cmp "$backup/remote_registry.jsonl" "$fixture/remote.base"
[[ "$(sha "$registry")" == "$base_local" ]]
python3 -I - "$fixture/remote.base" "$remote" "$lead" "$socket" "$pid" <<'EOF'
import json, sys
before, after = ([json.loads(l) for l in open(p, "rb")] for p in sys.argv[1:3])
assert len(before) == len(after) == 5
for old, new in zip(before, after):
    if old["id"] in ("child-a", "child-b"):
        assert new == dict(old, parent_pane=sys.argv[3], tmux_socket=sys.argv[4],
                           tmux_server_pid=int(sys.argv[5])), old["id"]
    else:
        assert new == old, old["id"]
EOF
echo "dead binding: rebound 2/2 (gone socket, reused path), closed row and other parents untouched 3/3, backup 1/1"

# After: a report to the lead is signaled.
tmux set-option -pu -t "$lead" @formation_mail_pending
expect 0 report child-a 'after rebind' fixed-message-02
[[ "$(<"$out")" == 'ok seq='*' dup=0 signal=sent' ]] || fail "signal: $(<"$out")"
[[ "$(tmux show-options -pqv -t "$lead" @formation_mail_pending)" =~ ^[0-9]+$ ]]
echo "report after rebind: signal=sent 1/1"

# A second run is a no-op: nothing planned, no write, no second backup.
r="$(sha "$remote")"
expect 0 rebind --apply
grep -q '^applied planned=0/2 current=2 refused=0$' "$out" || fail "repeat: $(<"$out")"
[[ "$(sha "$remote")" == "$r" ]]
[[ "$(find "$HOME/sanada_backup_persistent" -maxdepth 1 -name 'remote_registry_*' | wc -l)" -eq 1 ]]
echo "second run: current 2/2, unchanged 1/1, no second backup 1/1"
echo 'test_rebind_remote: PASS'
