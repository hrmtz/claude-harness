#!/bin/bash
# One-off parent_pane repair. Synthetic rows shaped like a lead that kept its
# id on a new pane; every server, pane, token and mailbox belongs to this fixture.
set +x
set -Eeuo pipefail
trap 'echo "FAIL: test_registry_repair_parent_pane line $LINENO" >&2' ERR
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
bin="$root/plugins/harness-formation/bin"
cli="$bin/formation"
repair="$root/plugins/harness-formation/lib/registry_repair_parent_pane.py"
fixture="$(mktemp -d /tmp/formation-repair.XXXXXXXX)"
unset TMUX TMUX_PANE STY ZELLIJ ZELLIJ_SESSION_NAME FORMATION_SELF FORMATION_PARENT \
  FORMATION_PARENT_PANE FORMATION_TEST_OPERATOR FORMATION_MAILBOX FORMATION_REGISTRY \
  FORMATION_SESSION_ID FORMATION_REMOTE_TOKEN FORMATION_REFUSE_LOG MAILBOX_IDENTITY_NOTE \
  POISON FAULT "${!FORMATION_REQUEST_@}"
export HOME="$fixture/home" FORMATION_HOME="$fixture/data" TMUX_TMPDIR="$fixture" \
  FORMATION_TEST_FIXTURE=1 TMPDIR="$fixture/tmp" HISTFILE=/dev/null LC_ALL=C
mkdir -p "$HOME" "$TMPDIR"
socket="$fixture/tmux-$UID/default"
other="$fixture/other.sock"  # a second live server: a binding to it is not provably dead (#821)
cleanup() {
  tmux -S "$socket" kill-server >/dev/null 2>&1 || :
  tmux -S "$other" kill-server >/dev/null 2>&1 || :
  rm -rf -- "$fixture"
}
trap cleanup EXIT
[[ -z "${TMUX+x}${TMUX_PANE+x}" && "$TMUX_TMPDIR" == "$fixture" && "$fixture" != /tmp &&
   "$FORMATION_HOME" != "$(cd ~ 2>/dev/null; pwd)/.formation" ]]
mkdir -m 700 -p "${socket%/*}"
env -i PATH="$PATH" HOME="$HOME" SHELL=/bin/bash TMUX_TMPDIR="$TMUX_TMPDIR" \
  FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$FORMATION_HOME" \
  tmux -S "$socket" -f /dev/null new-session -d -s fixture 'sleep 300'
[[ "$(tmux display-message -p '#{socket_path}')" == "$socket" ]]
tmux -S "$other" -f /dev/null new-session -d -s other 'sleep 300'
other_pid="$(tmux -S "$other" display-message -p '#{pid}')"
lead="$(tmux display-message -p '#{pane_id}')"
old="$(tmux new-window -dP -F '#{pane_id}' 'sleep 300')"  # an earlier lead pane, now someone else
tmux set-option -p -t "$lead" @formation_identity_locked lead
tmux set-option -p -t "$old" @formation_identity_locked someone-else
dir="$FORMATION_HOME/formation"
registry="$dir/registry.jsonl" remote="$dir/remote_registry.jsonl"
out="$fixture/out" err="$fixture/err" raw="$fixture/raw"
gone=%999  # a second earlier lead pane that no longer exists
workers=(orch-a orch-b orch-c orch-d orch-e)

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
run_repair() { python3 -IB "$repair" "$dir" "$@"; }
sha() { shasum -a 256 "$@" | cut -d' ' -f1; }
# Report as a host-2 worker: the raw frame the client would send over SSH.
report() {
  local worker="$1" body="$2"
  printf 'FORMATION-REMOTE 1\nverb=report\nworker=%s\nhost=fixture\npane=%%9\nmsg_id=%s\ntoken=%s\nlen=%s\n\n%s' \
    "$worker" "$3" "$(<"$FORMATION_HOME/remote-tokens/$worker.token")" "${#body}" "$body" >"$raw"
  # As sshd runs it (fixtures/fake_ssh.sh): no tmux context, no inherited identity,
  # and no pane ancestor even when this driver runs in a pane (orphaned like sshd's child).
  # Host 1 is Linux. The PATH bash lets a macOS run use a Bash 4+ for the ingest script.
  local result="$HOME/ingest"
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
mail_to_lead() {
  local log="$FORMATION_HOME/mailbox/log.jsonl"
  if [[ -f "$log" ]]; then jq -s '[.[] | select(.to == "lead")] | length' "$log"; else echo 0; fi
}

# Fixture: the lead registered locally, five remote rows registered by it.
for worker in "${workers[@]}"; do
  in_pane "$lead" env SSH_CONNECTION=fixture "$cli" remote-register "$worker" --host fixture --pane %9 --cli claude >/dev/null
done
[[ "$(jq -s 'length' "$remote")" == 5 ]]
jq -cn --arg pane "$lead" '{id:"lead",pane_id:$pane,session_id:"lead-session",cli:"claude"}' >>"$registry"
# Shape the rows like the old release wrote them: no server binding, the pane of an
# earlier lead session (three on one pane, two on another), plus history lines.
jq -c --arg old "$old" --arg gone "$gone" 'del(.tmux_socket, .tmux_server_pid)
  | .parent_pane = (if .id == "orch-d" or .id == "orch-e" then $gone else $old end)' "$remote" >"$fixture/rows"
{
  jq -c '.id = "retired" | .state = "active"' <(head -1 "$fixture/rows")
  jq -c '.id = "retired" | .state = "closed"' <(head -1 "$fixture/rows")
  jq -c '.parent_pane = "%1"' <(head -1 "$fixture/rows")  # superseded earlier row of orch-a
  cat "$fixture/rows"
} >"$remote"
before_local="$(sha "$registry")" before_remote="$(sha "$remote")"
cp "$remote" "$fixture/remote.before"
checks=0

# Before: backfill refuses all five; a report is durable but cannot be signaled.
expect 0 "$cli" registry-backfill
[[ "$(grep -c 'reason=pane-mismatch' "$out")" == 5 ]] || fail "backfill before: $(<"$out")"
grep -q 'remote=0/6 unmatched=5 inactive=1' "$out"
echo "control: backfill before repair 0/5 bound, pane-mismatch 5/5"
n0="$(mail_to_lead)"
expect 4 report orch-a 'before repair' fixed-message-01
[[ "$(<"$out")" == 'ok seq='*' dup=0 signal=failed' && "$(mail_to_lead)" == $((n0 + 1)) ]]
echo "report before repair: delivered 1/1 (signal=failed rc=4, as on an unbound row)"

# Dry run: 5/5 planned, nothing written, no backup.
expect 0 run_repair "${workers[@]}"
[[ "$(grep -c "^plan id=orch-[a-e] parent=lead pane=%[0-9]*->$lead\$" "$out")" == 5 ]]
grep -q "plan id=orch-a parent=lead pane=$old->$lead" "$out"
grep -q "plan id=orch-d parent=lead pane=$gone->$lead" "$out"
grep -q '^dry-run planned=5/5 current=0 refused=0$' "$out"
[[ "$(sha "$registry")" == "$before_local" && "$(sha "$remote")" == "$before_remote" ]]
[[ ! -e "$HOME/sanada_backup_persistent" ]]
echo "dry run: planned 5/5, registries unchanged 2/2, no backup 1/1"

# Refusals. Each case adds rows of its own; nothing may be written in any of them.
expect 2 run_repair orch-a orch-a
expect 2 run_repair 'bad id'
cp "$registry" "$fixture/local.base"; cp "$remote" "$fixture/remote.base"
base_row="$(jq -c 'select(.id == "orch-a")' <(tail -5 "$remote"))"
twin_a="$(tmux new-window -dP -F '#{pane_id}' 'sleep 300')"
twin_b="$(tmux new-window -dP -F '#{pane_id}' 'sleep 300')"
tmux set-option -p -t "$twin_a" @formation_identity_locked twin
tmux set-option -p -t "$twin_b" @formation_identity_locked twin
cases=(unknown-id inactive invalid-route parent-not-registered no-live-lock ambiguous
  parent-row-mismatch already-bound codex-gate-pending backfill-stale-or-incomplete-binding
  current-stale-binding current-gate-pending current-gate-sending)
refused=0
for label in "${cases[@]}"; do
  cp "$fixture/local.base" "$registry"; cp "$fixture/remote.base" "$remote"
  id=case-x row="$base_row" lrow="" reason="$label"
  case "$label" in
    unknown-id) id=nobody row="" ;;
    inactive) row="$(jq -c '.state = "closed"' <<<"$base_row")" ;;
    invalid-route) row="$(jq -c '.parent_id = "case-x"' <<<"$base_row")" ;;
    parent-not-registered) row="$(jq -c '.parent_id = "unregistered"' <<<"$base_row")" ;;
    no-live-lock) row="$(jq -c '.parent_id = "asleep"' <<<"$base_row")"
      lrow='{"id":"asleep","pane_id":"%998"}' ;;
    ambiguous) row="$(jq -c '.parent_id = "twin"' <<<"$base_row")"
      lrow="{\"id\":\"twin\",\"pane_id\":\"$twin_a\"}" ;;
    parent-row-mismatch) row="$(jq -c --arg p "$twin_a" '.parent_id = "lead2" | .parent_pane = $p' <<<"$base_row")"
      tmux set-option -p -t "$twin_a" @formation_identity_locked lead2
      lrow="{\"id\":\"lead2\",\"pane_id\":\"$old\"}" ;;
    already-bound) row="$(jq -c --arg s "$other" --argjson p "$other_pid" '.tmux_socket = $s | .tmux_server_pid = $p' <<<"$base_row")" ;;
    codex-gate-pending) touch "$dir/remote-codex-$(jq -r .session_id <<<"$base_row")" ;;
    backfill-stale-or-incomplete-binding)
      jq -c --arg s "$socket" 'if .id == "lead" then .tmux_socket = $s | .tmux_server_pid = 2 else . end' \
        "$fixture/local.base" >"$registry" ;;
    # A row already on the right pane is checked as fully as the others (review #752 B1).
    current-stale-binding) reason=backfill-stale-or-incomplete-binding
      row="$(jq -c --arg p "$lead" --arg s "$other" --argjson o "$other_pid" '.parent_pane = $p | .tmux_socket = $s | .tmux_server_pid = $o' <<<"$base_row")" ;;
    current-gate-*) reason=codex-gate-pending
      row="$(jq -c --arg p "$lead" '.parent_pane = $p' <<<"$base_row")"
      gate="$dir/remote-codex-$(jq -r .session_id <<<"$base_row")"
      [[ "$label" != *sending ]] || gate="$gate.sending"
      touch "$gate" ;;
  esac
  [[ -z "$row" ]] || jq -c '.id = "case-x"' <<<"$row" >>"$remote"
  [[ -z "$lrow" ]] || printf '%s\n' "$lrow" >>"$registry"
  l="$(sha "$registry")" r="$(sha "$remote")"
  for mode in "" --apply; do
    # A valid id alongside: one refusal stops the whole run.
    expect 5 run_repair $mode orch-b "$id"
    grep -q "^refuse id=$id reason=$reason\$" "$out" || fail "$reason: $(<"$out")"
    grep -q 'nothing written' "$err"
    [[ "$(sha "$registry")" == "$l" && "$(sha "$remote")" == "$r" ]]
  done
  rm -f "$dir/remote-codex-"*
  [[ "$label" != parent-row-mismatch ]] || tmux set-option -p -t "$twin_a" @formation_identity_locked twin
  refused=$((refused + 1))
done
cp "$fixture/local.base" "$registry"; cp "$fixture/remote.base" "$remote"
mkdir -p "$dir/reparent"; touch "$dir/reparent/pending"
expect 75 run_repair --apply "${workers[@]}"
rm -r "$dir/reparent"
[[ ! -e "$HOME/sanada_backup_persistent" && "$(sha "$registry")" == "$before_local" &&
   "$(sha "$remote")" == "$before_remote" ]]
echo "refusals: named reasons $refused/${#cases[@]} (dry run and apply), bad arguments 2/2, pending reparent 1/1, writes 0"

# Recheck (review #752 B2): a verdict that changes between plan and write stops the run,
# even when the planned bytes do not. orch-b is planned; case-y is current under another parent.
tmux set-option -p -t "$twin_b" @formation_identity_locked lead3
cp "$fixture/local.base" "$fixture/local.y"; cp "$fixture/remote.base" "$fixture/remote.y"
printf '{"id":"lead3","pane_id":"%s"}\n' "$twin_b" >>"$fixture/local.y"
jq -c --arg p "$twin_b" '.id = "case-y" | .parent_id = "lead3" | .parent_pane = $p' <<<"$base_row" >>"$fixture/remote.y"
shims="$fixture/shims"
mkdir -p "$shims"
# Hold the recheck's first lock probe (the backup exists only then) until the driver lets go.
cat >"$shims/tmux" <<EOF
#!/bin/bash
if [[ "\$3" == show-options && -f '$fixture/pause' && -d "\$HOME/sanada_backup_persistent" ]]; then
  touch '$fixture/held'
  while [[ -f '$fixture/pause' ]]; do sleep .02; done
fi
exec '$(command -v tmux)' "\$@"
EOF
chmod 700 "$shims/tmux"
paused_apply() {  # $1: 1 removes case-y's parent lock while the recheck is held, 0 changes nothing
  local rc=0 pid
  rm -rf "$fixture/home2" "$fixture/held"; mkdir "$fixture/home2"; touch "$fixture/pause"
  HOME="$fixture/home2" PATH="$shims:$PATH" python3 -IB "$repair" "$dir" --apply orch-b case-y &
  pid=$!
  for _ in {1..400}; do [[ ! -e "$fixture/held" ]] || break; sleep .025; done
  [[ -e "$fixture/held" ]] || { rm -f "$fixture/pause"; fail "recheck never held"; }
  [[ "$1" == 0 ]] || tmux set-option -pu -t "$twin_b" @formation_identity_locked
  rm -f "$fixture/pause"
  wait "$pid" || rc=$?
  tmux set-option -p -t "$twin_b" @formation_identity_locked lead3
  [[ -d "$fixture/home2/sanada_backup_persistent" ]] || return 99
  return "$rc"
}
for mode in 1 0; do
  cp "$fixture/local.y" "$registry"; cp "$fixture/remote.y" "$remote"
  l="$(sha "$registry")" r="$(sha "$remote")"
  if [[ "$mode" == 1 ]]; then
    expect 5 paused_apply 1
    grep -q '^registry_repair_parent_pane: verdict changed before commit for id=case-y: nothing written$' "$err" ||
      fail "recheck: $(<"$err")"
    [[ "$(sha "$registry")" == "$l" && "$(sha "$remote")" == "$r" ]]
  else
    expect 0 paused_apply 0  # control: the same held run with nothing changed writes orch-b
    grep -q '^applied planned=1/2 current=1 refused=0$' "$out"
    [[ "$(sha "$registry")" == "$l" && "$(sha "$remote")" != "$r" ]]
  fi
done
tmux set-option -pu -t "$twin_b" @formation_identity_locked
cp "$fixture/local.base" "$registry"; cp "$fixture/remote.base" "$remote"
[[ "$(sha "$registry")" == "$before_local" && "$(sha "$remote")" == "$before_remote" ]]
echo "recheck: changed verdict refused with nothing written 1/1; unchanged held control applied 1/1"

# Edge shape for the apply: the last row (orch-e) has no trailing LF, the file is 0600.
python3 -I -c 'import sys; p = sys.argv[1]; d = open(p, "rb").read(); open(p, "wb").write(d.rstrip(b"\n"))' "$remote"
chmod 600 "$remote"
before_remote="$(sha "$remote")"
cp "$remote" "$fixture/remote.before"
mode() { python3 -I -c 'import os, sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777))' "$1"; }

# Reread after the write: a write that differs from the plan is named and exits 7.
# Negative control: a replace that drops the last byte, on the registry only.
mkdir -p "$fixture/home3"
expect 7 env HOME="$fixture/home3" python3 -IB -c '
import sys; from pathlib import Path
sys.path.insert(0, sys.argv[1])
import registry_repair_parent_pane as m
real = m.replace
m.replace = lambda p, d: real(p, d[:-1] if p.parent == Path(sys.argv[2]) and p.name.startswith("remote") else d)
sys.exit(m.main(Path(sys.argv[2]), sys.argv[3:]))' "${repair%/*}" "$dir" --apply "${workers[@]}"
grep -q '^registry_repair_parent_pane: written file differs from the plan at remote_registry.jsonl:8; restore from the backup$' "$err" ||
  fail "verify: $(<"$err")"
cp "$fixture/remote.before" "$remote"; chmod 600 "$remote"
echo "reread after write: corrupted write named and exit 7 1/1"

# Apply: backup of both files first, then only the five latest rows change.
expect 0 bash -c 'umask 022; exec "$@"' _ python3 -IB "$repair" "$dir" --apply "${workers[@]}"
grep -q '^applied planned=5/5 current=0 refused=0$' "$out"
backup="$(sed -n 's/^backup=//p' "$out")"
[[ "$backup" == "$HOME/sanada_backup_persistent/formation_parent_pane_repair_"* ]]
cmp "$backup/remote_registry.jsonl" "$fixture/remote.before"
[[ "$(sha "$backup/registry.jsonl")" == "$before_local" && "$(sha "$registry")" == "$before_local" ]]
[[ "$(wc -l <"$remote")" == "$(wc -l <"$fixture/remote.before")" ]]
cmp <(head -3 "$remote") <(head -3 "$fixture/remote.before")
python3 -I - "$fixture/remote.before" "$remote" "$lead" <<'EOF'
import json, sys
raw = [open(p, "rb").read().splitlines(keepends=True) for p in sys.argv[1:3]]
assert len(raw[0]) == len(raw[1]) == 8 and not raw[1][-1].endswith(b"\n")
for b, a in zip(*raw):
    assert b[len(b.rstrip(b"\r\n")):] == a[len(a.rstrip(b"\r\n")):], "terminator changed"
before, after = ([json.loads(l) for l in r][3:] for r in raw)
for old, new in zip(before, after):
    assert new == dict(old, parent_pane=sys.argv[3]) and old["parent_pane"] != sys.argv[3], old["id"]
EOF
[[ "$(mode "$remote")" == 0o600 ]] || fail "mode $(mode "$remote")"
echo "apply: backup 2/2, local unchanged 1/1, history lines unchanged 3/3, rows changed only in parent_pane 5/5," \
  "terminators kept 8/8 (no trailing LF), mode 0600 under umask 022 1/1"

# After: a report is still delivered; backfill now binds all five; then it is signaled.
expect 4 report orch-a 'after repair' fixed-message-02
[[ "$(<"$out")" == 'ok seq='*' dup=0 signal=failed' && "$(mail_to_lead)" == $((n0 + 2)) ]]
expect 0 "$cli" registry-backfill
grep -q 'remote=5/6 unmatched=0 inactive=1' "$out" || fail "backfill after: $(<"$out")"
expect 0 "$cli" registry-backfill --apply
grep -q 'remote=5/6 unmatched=0 inactive=1' "$out"
for i in 1 2 3 4 5; do
  worker="${workers[$((i - 1))]}"
  tmux set-option -pu -t "$lead" @formation_mail_pending
  expect 0 report "$worker" "after backfill $i" "fixed-message-1$i"
  [[ "$(<"$out")" == 'ok seq='*' dup=0 signal=sent' ]]
  [[ "$(tmux show-options -pqv -t "$lead" @formation_mail_pending)" =~ ^[0-9]+$ ]]
done
[[ "$(mail_to_lead)" == $((n0 + 7)) ]]
echo "backfill after repair: dry run 5/5, apply 5/5; reports delivered 7/7, signaled to the lead pane 5/5"

# Repeat: nothing left to change.
expect 0 run_repair --apply "${workers[@]}"
grep -q '^applied planned=0/5 current=5 refused=0$' "$out"
[[ "$(find "$HOME/sanada_backup_persistent" -maxdepth 1 -name 'formation_parent_pane_repair_*' | wc -l)" -eq 1 ]]
echo "repeat apply: current 5/5, no second backup 1/1"
echo 'test_registry_repair_parent_pane: PASS'
