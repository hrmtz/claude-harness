#!/usr/bin/env bash
# claude-harness#335: a Codex tool shell can inherit another worker's
# FORMATION_SELF / FORMATION_PARENT / FORMATION_SESSION_ID / TMUX_PANE from the
# shared app-server daemon. Formation must act as the worker whose pane the
# caller provably runs in, and must refuse every caller it cannot prove.
#
# Fixture mode (FORMATION_TEST_FIXTURE=1, see mailbox_identity_registry)
# points the gate at this test's registry. FORMATION_TEST_OPERATOR is
# deliberately NOT set globally here: commands run inside fixture panes get
# the production rules.
set -euo pipefail
trap 'echo "FAIL: test_codex_identity_leak line $LINENO" >&2' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
CLI="$HERE/../bin/formation"
SEND="$HERE/../bin/mailbox-send"
HOOK="$HERE/../../harness-core/hooks/codex_tmux_self_name.sh"
FIXTURE="$(mktemp -d)"
export FORMATION_HOME="$FIXTURE/home"
export SHELL=/bin/bash  # The fixture server's panes start with it; do not take the caller's.
export TMUX_TMPDIR="$FIXTURE"  # A shell without TMUX must never reach the host default server.
SOCK="$FORMATION_HOME/tmux/sock"
cleanup() {
  [[ -z "${owner_relay:-}" ]] || kill "$owner_relay" 2>/dev/null || true
  # The spawn in section 8 starts a real relay for its worker.
  local relay_pid
  relay_pid="$(cat "$FIXTURE"/home/formation/spawned-codex.relay*pid 2>/dev/null | head -n1 || true)"
  if [[ "$relay_pid" =~ ^[0-9]+$ ]]; then
    pkill -P "$relay_pid" 2>/dev/null || true
    kill "$relay_pid" 2>/dev/null || true
  fi
  command tmux -S "$SOCK" kill-server >/dev/null 2>&1 || true
  command tmux -S "$FIXTURE/lead  private" kill-server >/dev/null 2>&1 || true
  rm -r "$FIXTURE"
}
trap cleanup EXIT
export FORMATION_TEST_FIXTURE=1
export FORMATION_MAILBOX="$FORMATION_HOME/mailbox/log.jsonl"
export FORMATION_REQUEST_DIR="$FORMATION_HOME/requests"
export FORMATION_REQUEST_LOG="$FORMATION_REQUEST_DIR/events.jsonl"
unset FORMATION_SELF FORMATION_PARENT FORMATION_PARENT_PANE FORMATION_SESSION_ID \
  FORMATION_REGISTRY FORMATION_TEST_OPERATOR CODEX_THREAD_ID CODEX_SESSION_ID TMUX TMUX_PANE \
  MAILBOX_IDENTITY_NOTE _MAILBOX_GATE_PASSED
REGISTRY="$FORMATION_HOME/formation/registry.jsonl"
mkdir -p "$(dirname "$REGISTRY")" "$(dirname "$FORMATION_MAILBOX")" "$(dirname "$SOCK")"
: >"$FORMATION_MAILBOX"

command tmux -S "$SOCK" -f /dev/null new-session -d -s fixture 'sleep 300'
export TMUX="$(command tmux -S "$SOCK" display-message -p '#{socket_path},#{pid},0')"
pane_a="$(tmux list-panes -t fixture -F '#{pane_id}')"
new_pane() { tmux new-window -d -P -F '#{pane_id}' -t fixture 'sleep 300'; }
worker_pane() { # pane id parent  -> the options formation spawn sets
  tmux set-option -p -t "$1" @formation_identity_locked "$2"
  tmux set-option -p -t "$1" @formation_parent_id "$3"
}
pane_b="$(new_pane)"
pane_lead="$(new_pane)"
pane_plain="$(new_pane)"   # a plain shell pane: no identity lock at all
worker_pane "$pane_a" worker-a lead-x
worker_pane "$pane_b" worker-b lead-y
# A lead pane carries a lock from its own session-start hook but is not a
# worker: no registry row, no spawn marker. It acts as its lock only.
tmux set-option -p -t "$pane_lead" @formation_identity_locked lead-now

row() { # id pane parent sid goal
  jq -cn --arg id "$1" --arg pane "$2" --arg parent "$3" --arg sid "$4" \
    --arg goal "$5" --arg lead "$pane_lead" \
    '{id: $id, pane_id: $pane, session_name: ("codex-" + $id), cli: "codex",
      session_id: $sid, parent_id: $parent, parent_pane: $lead, goal: $goal,
      exclusive_input: false, parent_route_state: "ROUTABLE"}'
}
row worker-a "$pane_a" lead-x sid-a goal-of-a >>"$REGISTRY"
row worker-b "$pane_b" lead-y sid-b goal-of-b >>"$REGISTRY"

# Run a script as the process of a fixture pane and wait for its exit status.
run_in_pane() { # pane label  (script at $FIXTURE/<label>.sh)
  local pane="$1" label="$2"
  rm -f "$FIXTURE/$label.rc"
  tmux respawn-pane -k -t "$pane" \
    -e "FORMATION_HOME=$FORMATION_HOME" -e "FORMATION_MAILBOX=$FORMATION_MAILBOX" \
    -e "FORMATION_REQUEST_DIR=$FORMATION_REQUEST_DIR" \
    -e "FORMATION_REQUEST_LOG=$FORMATION_REQUEST_LOG" -e "FORMATION_TEST_FIXTURE=1" \
    "bash '$FIXTURE/$label.sh' >'$FIXTURE/$label.out' 2>'$FIXTURE/$label.err'; echo \$? >'$FIXTURE/$label.rc'; sleep 300"
  for _ in {1..400}; do
    [[ -s "$FIXTURE/$label.rc" ]] && return 0
    sleep 0.05
  done
  echo "timeout waiting for $label" >&2
  return 1
}
rc_of() { cat "$FIXTURE/$1.rc"; }
# The environment a second Codex session inherits from the shared daemon:
# everything names worker-a although the shell runs in worker-b's pane.
poison() {
  cat <<SH
export FORMATION_SELF=worker-a FORMATION_PARENT=lead-x FORMATION_SESSION_ID=sid-a
export FORMATION_PARENT_PANE=$pane_lead TMUX_PANE=$pane_a
SH
}
# `! cmd` never trips errexit, so negative assertions go through this.
refute() { if "$@" >/dev/null 2>&1; then echo "FAIL: expected failure: $*" >&2; exit 1; fi; }
last_row() { tail -n1 "$FORMATION_MAILBOX"; }
rows() { wc -l <"$FORMATION_MAILBOX"; }
# A command that must be refused (exit 8) without appending anything.
refused_in() { # pane label script-line...
  local pane="$1" label="$2" before; shift 2
  before="$(rows)"
  printf '%s\n' "$@" >"$FIXTURE/$label.sh"
  run_in_pane "$pane" "$label"
  [[ "$(rc_of "$label")" == 8 ]] || { echo "FAIL: $label rc=$(rc_of "$label")" >&2; cat "$FIXTURE/$label.err" >&2; exit 1; }
  [[ "$(rows)" == "$before" ]] || { echo "FAIL: $label appended a row" >&2; exit 1; }
}
# The test driver itself talks to the fixture server from outside its panes.
driver() { FORMATION_TEST_OPERATOR=1 "$@"; }

# #341: a tool shell can retain another campaign's worker environment even
# without a usable tmux context. Refuse before writing ASK state or mail.
stale_route="export FORMATION_SELF=caller-preempt FORMATION_PARENT=lead-now FORMATION_PARENT_PANE=$pane_lead FORMATION_SESSION_ID=stale-session"
# Help must work with and without worker proof and never send or change status.
for help_pane in "$pane_b" "$pane_plain"; do
  for args in ask report done msg ack resolve review-request verdict \
              'ask --next-state READY' 'msg --inject worker-a' 'resolve req-test' \
              'ack req-test' 'review-request worker-a' 'verdict review-test PASS'; do
    for flag in -h --help; do
      printf '%s\n' "$stale_route" "bash '$CLI' $args $flag" >"$FIXTURE/help.sh"
      run_in_pane "$help_pane" help
      if [[ "$(rc_of help)" != 0 ]] || ! grep -Fq "usage: formation ${args%% *} " "$FIXTURE/help.out"; then
        echo "FAIL: $args $flag in $help_pane did not print usage (rows=$(rows))" >&2
        exit 1
      fi
      if [[ "$args" == ask ]]; then
        grep -Fq 'formation ask [--next-state <state>] <question>' "$FIXTURE/help.out"
      fi
    done
  done
  [[ -z "$(tmux show-options -pqv -t "$help_pane" @formation_status)" ]]
done
for args in 'ask -x' 'report --version' 'done --unknown text' 'done ""' 'done "   "' \
            'done --' 'msg worker-a --version' 'review-request worker-a -v'; do
  printf '%s\n' "bash '$CLI' $args" >"$FIXTURE/invalid.sh"
  run_in_pane "$pane_b" invalid
  [[ "$(rc_of invalid)" == 2 ]] && grep -Fq "usage: formation ${args%% *} " "$FIXTURE/invalid.err" || {
    echo "FAIL: expected usage error for $args" >&2; exit 1
  }
done
[[ "$(rows)" == 0 && ! -s "$FORMATION_REQUEST_LOG" && ! -s "$FORMATION_HOME/reviews/events.jsonl" ]]
[[ -z "$(tmux show-options -pqv -t "$pane_b" @formation_status)" ]]
[[ -z "$(tmux show-options -pqv -t "$pane_a" @formation_mail_pending)" ]]
for verb in report ask done 'msg lead-now'; do
  label="misroute-${verb%% *}"
  refused_in "$pane_plain" "$label" "$stale_route" "unset TMUX" "bash '$CLI' $verb 'wrong campaign'"
  refused_in "$pane_plain" "$label-plain" "$stale_route" "bash '$CLI' $verb 'wrong campaign'"
  refused_in "$pane_lead" "$label-locked" "$stale_route" "bash '$CLI' $verb 'wrong campaign'"
done
[[ ! -s "$FORMATION_REQUEST_LOG" ]]
[[ -z "$(tmux show-options -pqv -t "$pane_lead" @formation_mail_pending)" ]]

# #298: a subagent shares the worker's pane, registry row and Formation SID.
# Distinct Codex thread and session ids can deny that claim, never supply it.
child="export CODEX_SESSION_ID=fixture-root CODEX_THREAD_ID=fixture-child"
for verb in 'report partial' 'done partial' 'ask partial' 'msg worker-a partial' inbox whoami; do
  label="child-${verb%% *}"
  refused_in "$pane_b" "$label" "$child" "bash '$CLI' $verb"
  grep -Fq 'Return results only to the parent worker' "$FIXTURE/$label.err"
  refute grep -Eq 'fixture-root|fixture-child' "$FIXTURE/$label.err"
done
refused_in "$pane_b" child-send "$child" "bash '$SEND' '$pane_lead' 'partial result' --no-nudge"
[[ ! -s "$FORMATION_REQUEST_LOG" && ! -e "$FORMATION_HOME/mailbox/cursor/worker-b.txt" ]]
[[ -z "$(tmux show-options -pqv -t "$pane_b" @formation_status)" ]]
[[ -z "$(tmux show-options -pqv -t "$pane_lead" @formation_mail_pending)" ]]
for marker in CODEX_SESSION_ID CODEX_THREAD_ID; do
  echo "$marker=fixture-root bash '$CLI' whoami" >"$FIXTURE/one-marker.sh"
  run_in_pane "$pane_b" one-marker
  grep -Fxq "worker-b pane=$pane_b context=worker" "$FIXTURE/one-marker.out"
done
# Another CLI can inherit both markers. Its registry row still decides the CLI.
cp "$REGISTRY" "$FIXTURE/registered"
jq -c '.cli="claude"' "$FIXTURE/registered" >"$REGISTRY"
printf '%s\n' "$child" "bash '$CLI' whoami" >"$FIXTURE/other-cli.sh"
run_in_pane "$pane_b" other-cli
grep -Fxq "worker-b pane=$pane_b context=worker" "$FIXTURE/other-cli.out"
cp "$FIXTURE/registered" "$REGISTRY"

# --- 1. send: the proven pane's worker row outranks the inherited env ---------
printf '%s\n' "export CODEX_SESSION_ID=fixture-root CODEX_THREAD_ID=fixture-root" \
  "bash '$CLI' report -- --help" "bash '$CLI' msg worker-a see --help" >"$FIXTURE/literal.sh"
run_in_pane "$pane_b" literal
[[ "$(rc_of literal)" == 0 && "$(rows)" == 2 ]]
jq -se '.[0].body == "--help" and .[0].to == "lead-y" and
        .[1].body == "see --help" and .[1].to == "worker-a"' "$FORMATION_MAILBOX" >/dev/null
{ poison; echo "bash '$CLI' report 'poisoned report'"; } >"$FIXTURE/send.sh"
run_in_pane "$pane_b" send
last_row | jq -e '.from == "worker-b" and .to == "lead-y" and .session_id == "sid-b"
                  and .identity_note == "env-claimed:worker-a"' >/dev/null
grep -Fq 'worker-a' "$FIXTURE/send.err"
grep -Fq 'worker-b' "$FIXTURE/send.err"

# mailbox-send resolves the sender the same way.
{ poison; echo "bash '$SEND' '$pane_lead' 'poisoned send' --no-nudge"; } >"$FIXTURE/send2.sh"
run_in_pane "$pane_b" send2
[[ "$(rc_of send2)" == 0 ]]
last_row | jq -e '.from == "worker-b" and .identity_note == "env-claimed:worker-a"' >/dev/null

# A correct or missing FORMATION_SELF must not leave the other worker's parent
# and session id in place; the row supplies all of them.
cat >"$FIXTURE/half.sh" <<SH
export FORMATION_SELF=worker-b FORMATION_PARENT=lead-x FORMATION_SESSION_ID=sid-a
bash '$CLI' report 'half poisoned'
unset FORMATION_SELF
bash '$CLI' report 'self unset'
SH
run_in_pane "$pane_b" half
tail -n2 "$FORMATION_MAILBOX" | jq -se 'length == 2 and all(.from == "worker-b"
  and .to == "lead-y" and .session_id == "sid-b" and (has("identity_note") | not))' >/dev/null

# A tool shell may drop every Formation routing variable and the pane hint.
# The socket and the process ancestry still identify the registered worker.
cat >"$FIXTURE/stripped.sh" <<SH
unset FORMATION_SELF FORMATION_PARENT FORMATION_PARENT_PANE FORMATION_SESSION_ID TMUX_PANE
export CODEX_SESSION_ID=fixture-root CODEX_THREAD_ID=fixture-root
bash '$CLI' done 'routing environment stripped'
SH
run_in_pane "$pane_b" stripped
[[ "$(rc_of stripped)" == 0 ]]
last_row | jq -e '.from == "worker-b" and .to == "lead-y" and .session_id == "sid-b"
                  and .body == "[DONE] routing environment stripped"' >/dev/null

# The supported "who am I" answers from the proven pane, not from the env.
{ poison; echo "bash '$CLI' whoami"; } >"$FIXTURE/whoami.sh"
run_in_pane "$pane_b" whoami
grep -Fxq "worker-b pane=$pane_b context=worker" "$FIXTURE/whoami.out"

# Sourced use (review r2 #3): the gate runs in the caller's shell, so the
# corrected parent and session reach the append, not only the sender.
{ poison; echo "bash -c \"source '$CLI'; cmd_report 'sourced report'\""; } >"$FIXTURE/lib.sh"
run_in_pane "$pane_b" lib
last_row | jq -e '.body == "sourced report" and .from == "worker-b" and .to == "lead-y"
                  and .session_id == "sid-b"' >/dev/null
# self_id never resolves an identity when the gate has not run in this shell,
# and a pass marker that arrives through the environment is not one (r2 #4).
refused_in "$pane_b" lib_self "$(poison)" \
  "export _MAILBOX_GATE_PASSED=1 MAILBOX_IDENTITY_GATED=1" \
  "bash -c \"source '$CLI'; self_id\""
[[ ! -s "$FIXTURE/lib_self.out" ]]
# ...not even when it carries this very pid across an exec (r3 #5).
refused_in "$pane_b" lib_exec "$(poison)" \
  "export _MAILBOX_GATE_PASSED=\$\$ _MAILBOX_PROOF_PID=\$\$ MAILBOX_CALLER_PROOF_ERROR=" \
  "exec bash -c \"source '$CLI'; self_id\""
[[ ! -s "$FIXTURE/lib_exec.out" ]]

# Cost: one command proves its pane once (one pane listing, one lock read).
mkdir -p "$FIXTURE/shim"
cat >"$FIXTURE/shim/tmux" <<SH
#!/bin/bash
printf '%s\n' "\$*" >>"$FIXTURE/tmux-calls.log"
exec "$(command -v tmux)" "\$@"
SH
chmod +x "$FIXTURE/shim/tmux"
for verb in "report 'counted report'" "inbox --count" "whoami"; do
  : >"$FIXTURE/tmux-calls.log"
  echo "PATH='$FIXTURE/shim':\"\$PATH\" bash '$CLI' $verb" >"$FIXTURE/count.sh"
  run_in_pane "$pane_b" count
  [[ "$(grep -c '^list-panes -a -F #{pane_id}|#{pane_pid}' "$FIXTURE/tmux-calls.log")" == 1 ]] ||
    { echo "FAIL: '$verb' proved its pane more than once" >&2; cat "$FIXTURE/tmux-calls.log" >&2; exit 1; }
  [[ "$(grep -c 'formation_parent_id' "$FIXTURE/tmux-calls.log")" == 1 ]]
done

# A msg target expanded from the wrong parent is already an argument when
# Formation recovers the correct worker. Refuse it before looking it up.
refused_in "$pane_b" expanded_parent "$stale_route" "bash '$CLI' msg \"\$FORMATION_PARENT\" 'wrong campaign'"
# A worker with no recorded parent may receive direct mail but cannot guess
# a recipient for its lifecycle events.
cp "$REGISTRY" "$FIXTURE/with-parent"
jq -c 'if .id == "worker-b" then .parent_id = null else . end' "$FIXTURE/with-parent" >"$REGISTRY"
refused_in "$pane_b" no_parent "$(poison)" "bash '$CLI' ask 'missing parent'"
[[ "$(jq -s 'map(select(.event != "done")) | length' "$FORMATION_REQUEST_LOG")" == 0 ]]
cp "$FIXTURE/with-parent" "$REGISTRY"

# --- 2. inbox: read the proven worker's mail, leave the claimed one alone -----
driver env FORMATION_SELF=lead-x bash "$CLI" msg worker-a 'mail for a' >/dev/null 2>&1 || true
driver env FORMATION_SELF=lead-y bash "$CLI" msg worker-b 'mail for b' >/dev/null 2>&1 || true
[[ "$(grep -c 'mail for' "$FORMATION_MAILBOX")" == 2 ]]
{ poison; echo "bash '$CLI' inbox"; } >"$FIXTURE/inbox.sh"
run_in_pane "$pane_b" inbox
grep -Fq 'mail for b' "$FIXTURE/inbox.out"
refute grep -Fq 'mail for a' "$FIXTURE/inbox.out"

# --- 3. ASK: the request belongs to the proven worker -------------------------
{ poison; echo "bash '$CLI' ask 'poisoned question'"; } >"$FIXTURE/ask.sh"
run_in_pane "$pane_b" ask
request_id="$(grep -Eo 'req-[a-f0-9]+' "$FIXTURE/ask.out" | tail -n1)"
[[ -n "$request_id" ]]
jq -se --arg id "$request_id" \
  'map(select(.request_id == $id)) | length > 0
   and all(.worker_id == "worker-b" and .parent_id == "lead-y")' \
  "$FORMATION_REQUEST_LOG" >/dev/null
refute jq -e 'select(.worker_id == "worker-a")' "$FORMATION_REQUEST_LOG"

# --- 4. who may act as someone else -------------------------------------------
# Operator recovery from SKILL.md works from a pane without an identity lock
# (and outside tmux, section 5): registry read, expected shape, no row, no lock.
cat >"$FIXTURE/recover.sh" <<SH
FORMATION_SELF=lead-y bash '$CLI' ack '$request_id' 'recovered'
bash '$SEND' '$pane_a' 'operator send' --from lead-x --no-nudge
FORMATION_SELF=lead-y bash '$CLI' whoami
SH
run_in_pane "$pane_plain" recover
grep -Fq "request=$request_id" "$FIXTURE/recover.out"
refute grep -Fq 'REFUSED' "$FIXTURE/recover.err"
grep -Fxq "lead-y pane=$pane_plain context=lead" "$FIXTURE/recover.out"
last_row | jq -e '.from == "lead-x" and .body == "operator send"' >/dev/null

# A locked pane without a registry row (a hook-named lead, an ordinary named
# CLI pane) acts as its lock and nothing else: the claim is overridden with a
# message that names the recovery, and --from another id is refused.
cat >"$FIXTURE/locked.sh" <<SH
FORMATION_SELF=lead-y bash '$CLI' whoami
FORMATION_SELF=lead-y bash '$CLI' msg worker-b 'from the locked lead pane'
SH
run_in_pane "$pane_lead" locked
grep -Fxq "lead-now pane=$pane_lead context=pane" "$FIXTURE/locked.out"
grep -Fq 'plain shell pane' "$FIXTURE/locked.err"
last_row | jq -e '.from == "lead-now" and .identity_note == "env-claimed:lead-y"' >/dev/null
forge="bash '$SEND' '$pane_lead' 'forged' --from worker-a --no-nudge"
refused_in "$pane_lead" forge_locked "$forge"
grep -Fq 'plain shell pane' "$FIXTURE/forge_locked.err"
refused_in "$pane_b" forge "$forge"
echo "bash '$SEND' '$pane_lead' 'own name' --from worker-b --no-nudge" >"$FIXTURE/own.sh"
run_in_pane "$pane_b" own
[[ "$(rc_of own)" == 0 ]]

# Review r3 #3: losing the registry row, or the registry, must never turn a
# worker into something that may act as someone else.
cp "$REGISTRY" "$FIXTURE/registry.good"
# - spawned worker (spawn marker on the pane): row gone, lock gone or changed
tmux set-option -p -u -t "$pane_b" @formation_identity_locked
refused_in "$pane_b" lock_gone "$forge"
tmux set-option -p -t "$pane_b" @formation_identity_locked somebody-else
refused_in "$pane_b" lock_changed "$forge"
tmux set-option -p -t "$pane_b" @formation_identity_locked worker-b
grep -v '"worker-b"' "$FIXTURE/registry.good" >"$REGISTRY"
refused_in "$pane_b" row_gone "$forge"
grep -Fq 'formation register' "$FIXTURE/row_gone.err"
refused_in "$pane_b" row_gone_report "bash '$CLI' report 'worker without its row'"
# - hand-registered worker (formation register: lock, no spawn marker): with
#   its row gone it is a locked pane, so the forged send is still refused...
tmux set-option -p -u -t "$pane_b" @formation_parent_id
refused_in "$pane_b" row_gone_registered "$forge"
tmux set-option -p -t "$pane_b" @formation_parent_id lead-y
# - ...and a registry that is missing, not JSON, or JSON of the wrong shape
#   is a refusal for everyone in a pane, with the way out in the message.
for broken in missing corrupt scalar wrong_shape; do
  case "$broken" in
    missing) rm "$REGISTRY" ;;
    corrupt) { cat "$FIXTURE/registry.good"; printf '%s\n' '{"id": "half-written", "pane_id": '; } >"$REGISTRY" ;;
    scalar) printf '42\n' >"$REGISTRY" ;;
    wrong_shape) printf '%s\n' '{"id": 7, "pane_id": "%1"}' >"$REGISTRY" ;;
  esac
  refused_in "$pane_plain" "reg_${broken}_plain" "FORMATION_SELF=lead-x bash '$SEND' '$pane_a' 'x' --no-nudge"
  refused_in "$pane_lead" "reg_${broken}_lead" "bash '$SEND' '$pane_a' 'x' --no-nudge"
  grep -Fq 'formation register' "$FIXTURE/reg_${broken}_lead.err"
done
# - a pane the registry assigns to a worker, or a lock that is registered to
#   another pane, is not a free pane either.
{ cat "$FIXTURE/registry.good"; row hand-registered "$pane_plain" lead-x sid-h goal-h; } >"$REGISTRY"
refused_in "$pane_plain" row_other_id "FORMATION_SELF=lead-x bash '$CLI' report 'not a lead'"
cp "$FIXTURE/registry.good" "$REGISTRY"
tmux set-option -p -t "$pane_lead" @formation_identity_locked worker-a
refused_in "$pane_lead" lock_registered_elsewhere "bash '$CLI' report 'second worker-a'"
tmux set-option -p -t "$pane_lead" @formation_identity_locked lead-now
# - one id, one pane, also when this pane does have its own row (review r4
#   P1): two rows with the same id means two panes sharing one mailbox.
{ cat "$FIXTURE/registry.good"; row worker-b "$pane_plain" lead-y sid-dup goal-dup; } >"$REGISTRY"
refused_in "$pane_b" duplicate_id "bash '$CLI' report 'one of two worker-b'"
grep -Fq 'registered to another pane' "$FIXTURE/duplicate_id.err"
cp "$FIXTURE/registry.good" "$REGISTRY"
# ...and spawn does not create that state: its registry append re-checks id
# and pane under the registry lock.
before_rows="$(wc -l <"$REGISTRY")"
for dup in "worker-b %991" "brand-new $pane_b"; do
  if driver bash -c "source '$CLI'; registry_add_unique $dup codex-x '$FIXTURE/brief.md'" >/dev/null 2>&1; then
    echo "FAIL: registry_add_unique accepted a duplicate ($dup)" >&2; exit 1
  fi
done
[[ "$(wc -l <"$REGISTRY")" == "$before_rows" ]]
driver bash -c "source '$CLI'; registry_add_unique brand-new %992 codex-x '$FIXTURE/brief.md'"
[[ "$(wc -l <"$REGISTRY")" == "$((before_rows + 1))" ]]
cp "$FIXTURE/registry.good" "$REGISTRY"

# The registry that judges a caller in a pane is the canonical one. A stale
# FORMATION_HOME / FORMATION_REGISTRY is refused (the reviewer's
# FORMATION_REGISTRY=/dev/null reproduction), also by register, which must
# not touch pane options first (r3 #4).
refused_in "$pane_b" evidence "unset FORMATION_TEST_FIXTURE" \
  "FORMATION_REGISTRY=/dev/null $forge"
grep -Fq 'canonical Formation home' "$FIXTURE/evidence.err"
refused_in "$pane_b" register_other_home "unset FORMATION_TEST_FIXTURE" \
  "export TMUX_PANE=$pane_b FORMATION_HOME='$FIXTURE/other-home'" \
  "bash '$CLI' register --cli codex worker-b"
[[ "$(tmux show-options -pqv -t "$pane_b" @formation_parent_id)" == lead-y ]]
[[ ! -s "$FIXTURE/other-home/formation/registry.jsonl" ]]
# The test-driver declaration is inert without a fixture.
if env -u FORMATION_TEST_FIXTURE FORMATION_TEST_OPERATOR=1 FORMATION_SELF=lead-x \
     bash "$SEND" "$pane_a" 'driver without fixture' --no-nudge >/dev/null 2>&1; then
  echo "FAIL: FORMATION_TEST_OPERATOR worked without a fixture" >&2; exit 1
else
  [[ "$?" == 8 ]]
fi

# --- 5. $TMUX set and no pane proof: no service, for every CLI type -----------
# None of these set CODEX_THREAD_ID: refusal must not depend on a marker the
# caller's environment supplies.
report="bash '$CLI' report 'unproven'"
refused_in "$pane_b" tmux_down "$(poison)" "TMUX='$FIXTURE/no-such-socket,1,0' $report"
mkdir -p "$FIXTURE/nops"
printf '%s\n' '#!/bin/bash' 'exit 1' >"$FIXTURE/nops/ps"
chmod +x "$FIXTURE/nops/ps"
refused_in "$pane_b" ps_down "$(poison)" "PATH='$FIXTURE/nops':\$PATH $report"
# Rule D: holding the pane's terminal is not proof. An orphaned child keeps
# the controlling terminal but has no pane process among its ancestors.
cat >"$FIXTURE/orphan.sh" <<SH
$(poison)
(bash -c "sleep 0.4; bash '$CLI' report 'orphan report' 2>'$FIXTURE/orphan.inner.err'; echo \\\$? >'$FIXTURE/orphan.inner.rc'" &)
sleep 0.1
SH
before="$(rows)"
run_in_pane "$pane_b" orphan
for _ in {1..200}; do [[ -s "$FIXTURE/orphan.inner.rc" ]] && break; sleep 0.05; done
[[ "$(cat "$FIXTURE/orphan.inner.rc")" == 8 ]]
[[ "$(rows)" == "$before" ]]
# A real operator, with no tmux server among its ancestors and TMUX unset,
# keeps the override. setsid -f reparents the job to init, so this holds even
# when the suite itself runs inside a tmux pane. lead-x is not registered; 5c
# covers a registered id from the same position (#405).
rm -f "$FIXTURE/op.rc"
env -u TMUX FORMATION_SELF=lead-x setsid -f bash -c \
  "sleep 0.3; bash '$SEND' '$pane_a' 'operator outside tmux' --no-nudge >/dev/null 2>'$FIXTURE/op.err'; echo \$? >'$FIXTURE/op.rc'"
for _ in {1..200}; do [[ -s "$FIXTURE/op.rc" ]] && break; sleep 0.05; done
[[ "$(cat "$FIXTURE/op.rc")" == 0 ]] || { cat "$FIXTURE/op.err" >&2; exit 1; }
last_row | jq -e '.from == "lead-x" and .body == "operator outside tmux"' >/dev/null

# --- 5b. #400: dropping TMUX inside a pane does not make an operator ----------
# A grok worker ran 'env -i PATH=.. HOME=.. FORMATION_SELF=<parent> formation
# msg ..' and was served as an operator. env -i keeps only the fixture
# pointers here (the gate must still read this test's registry).
envi="env -i PATH=\"\$PATH\" HOME=\"\$HOME\" FORMATION_TEST_FIXTURE=1 FORMATION_HOME='$FORMATION_HOME' FORMATION_MAILBOX='$FORMATION_MAILBOX' FORMATION_REQUEST_DIR='$FORMATION_REQUEST_DIR' FORMATION_REQUEST_LOG='$FORMATION_REQUEST_LOG' FORMATION_SELF=lead-x"
# whoami: a worker pane stays the worker, a locked lead pane stays its lock,
# an unlocked pane is a lead whose claim applies.
for spec in "$pane_b|worker-b|worker" "$pane_lead|lead-now|pane" "$pane_plain|lead-x|lead"; do
  IFS='|' read -r p want ctx <<<"$spec"
  # setsid -w: the grok tool shell shape (its own session under the CLI).
  for strip in "$envi" "setsid -w $envi" "env -u TMUX FORMATION_SELF=lead-x"; do
    printf '%s\n' "$strip bash '$CLI' whoami" >"$FIXTURE/i400_who.sh"
    run_in_pane "$p" i400_who
    [[ "$(rc_of i400_who)" == 0 ]] && grep -Fxq "$want pane=$p context=$ctx" "$FIXTURE/i400_who.out" || {
      echo "FAIL: #400 whoami in $p ($strip): $(cat "$FIXTURE/i400_who.out" "$FIXTURE/i400_who.err")" >&2; exit 1; }
  done
done
# msg from a worker pane: overridden to the worker and tagged.
printf '%s\n' "$envi bash '$CLI' msg lead-now 'i400 worker claim'" >"$FIXTURE/i400_msg.sh"
run_in_pane "$pane_b" i400_msg
[[ "$(rc_of i400_msg)" == 0 ]]
last_row | jq -e '.from == "worker-b" and .body == "i400 worker claim"
  and .identity_note == "env-claimed:lead-x"' >/dev/null
# mailbox-send --from another id from a worker pane: refused, nothing sent.
refused_in "$pane_b" i400_from "$envi bash '$SEND' '$pane_a' 'i400 from' --from lead-x --no-nudge"
# The regression row's exact shape: a child naming its parent.
refused_in "$pane_b" i400_from_parent "$envi bash '$SEND' '$pane_lead' 'i400 parent' --from lead-y --no-nudge"
# An unlocked lead pane still sends as the claimed id, untagged.
printf '%s\n' "$envi bash '$CLI' msg worker-a 'i400 lead claim'" >"$FIXTURE/i400_lead.sh"
run_in_pane "$pane_plain" i400_lead
[[ "$(rc_of i400_lead)" == 0 ]] || { cat "$FIXTURE/i400_lead.err" >&2; exit 1; }
last_row | jq -e '.from == "lead-x" and .body == "i400 lead claim" and (has("identity_note") | not)' >/dev/null
# A legitimate pane started with a minimal environment under a server on its
# own -S socket (this fixture's): the pane process itself has no $TMUX, so the
# socket must come from the server, not from the pane's environment.
run_bare_in_pane() { # pane label self  (argv exec'd directly, no shell)
  local pane="$1" label="$2" self="$3"
  rm -f "$FIXTURE/$label.rc"
  tmux respawn-pane -k -t "$pane" env -i PATH="$PATH" HOME="$HOME" \
    FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$FORMATION_HOME" FORMATION_MAILBOX="$FORMATION_MAILBOX" \
    FORMATION_REQUEST_DIR="$FORMATION_REQUEST_DIR" FORMATION_REQUEST_LOG="$FORMATION_REQUEST_LOG" \
    FORMATION_SELF="$self" bash "$FIXTURE/$label.sh"
  for _ in {1..400}; do [[ -s "$FIXTURE/$label.rc" ]] && return 0; sleep 0.05; done
  echo "timeout waiting for $label" >&2; return 1
}
for spec in "$pane_plain|lead-x|lead" "$pane_lead|lead-now|pane"; do
  IFS='|' read -r p want ctx <<<"$spec"
  cat >"$FIXTURE/i400_bare.sh" <<SH
{ bash '$CLI' whoami && bash '$SEND' '$pane_a' 'i400 bare $want' --no-nudge; } >'$FIXTURE/i400_bare.out' 2>'$FIXTURE/i400_bare.err'
echo \$? >'$FIXTURE/i400_bare.rc'; sleep 300
SH
  before="$(rows)"
  run_bare_in_pane "$p" i400_bare "$want"
  [[ "$(cat "$FIXTURE/i400_bare.rc")" == 0 ]] && grep -Fxq "$want pane=$p context=$ctx" "$FIXTURE/i400_bare.out" || {
    echo "FAIL: #400 bare pane $p: $(cat "$FIXTURE/i400_bare.out" "$FIXTURE/i400_bare.err")" >&2; exit 1; }
  [[ "$(rows)" == $((before + 1)) ]]
  last_row | jq -e --arg w "$want" '.from == $w and .body == ("i400 bare " + $w)' >/dev/null
done
# Round 2: a second server on a -S socket whose path has a space. Its pane
# ids must not collide with this fixture's registry rows.
SOCK2="$FIXTURE/lead  private"
command tmux -S "$SOCK2" -f /dev/null new-session -d -s priv 'sleep 300'
pane_priv="$(command tmux -S "$SOCK2" list-panes -t priv -F '#{pane_id}')"
while jq -e --arg p "$pane_priv" 'select(.pane_id == $p)' "$REGISTRY" >/dev/null 2>&1; do
  pane_priv="$(command tmux -S "$SOCK2" new-window -d -P -F '#{pane_id}' -t priv 'sleep 300')"
done
for spec in "|lead-x|lead" "lead-priv|lead-priv|pane"; do
  IFS='|' read -r lock want ctx <<<"$spec"
  [[ -z "$lock" ]] || command tmux -S "$SOCK2" set-option -p -t "$pane_priv" @formation_identity_locked "$lock"
  cat >"$FIXTURE/i400_sp.sh" <<SH
{ bash '$CLI' whoami && bash '$SEND' '$pane_a' 'i400 space $want' --no-nudge; } >'$FIXTURE/i400_sp.out' 2>'$FIXTURE/i400_sp.err'
echo \$? >'$FIXTURE/i400_sp.rc'; sleep 300
SH
  rm -f "$FIXTURE/i400_sp.rc"
  before="$(rows)"
  command tmux -S "$SOCK2" respawn-pane -k -t "$pane_priv" env -i PATH="$PATH" HOME="$HOME" \
    FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$FORMATION_HOME" FORMATION_MAILBOX="$FORMATION_MAILBOX" \
    FORMATION_SELF="$want" bash "$FIXTURE/i400_sp.sh"
  for _ in {1..400}; do [[ -s "$FIXTURE/i400_sp.rc" ]] && break; sleep 0.05; done
  [[ "$(cat "$FIXTURE/i400_sp.rc")" == 0 ]] && grep -Fxq "$want pane=$pane_priv context=$ctx" "$FIXTURE/i400_sp.out" || {
    echo "FAIL: #400 space socket ($ctx): $(cat "$FIXTURE/i400_sp.out" "$FIXTURE/i400_sp.err")" >&2; exit 1; }
  [[ "$(rows)" == $((before + 1)) ]]
  last_row | jq -e --arg w "$want" '.from == $w and .body == ("i400 space " + $w)' >/dev/null
done
command tmux -S "$SOCK2" kill-server >/dev/null 2>&1 || true
# With TMUX set and no pane (and no test-driver declaration) it is refused.
if FORMATION_SELF=lead-x bash "$SEND" "$pane_a" 'tmux set, no pane' --no-nudge >/dev/null 2>&1; then
  echo "FAIL: caller with TMUX set and no pane was served" >&2; exit 1
else
  [[ "$?" == 8 ]]
fi

# --- 5c. #405: a job init adopted looks like an operator ----------------------
# Double fork out of worker-b's pane with TMUX dropped: no pane ancestry left.
adopted_is() { # want-rc want-new-rows label command
  local before job="$FIXTURE/$3.job"; before="$(rows)"
  printf '%s\n' 'sleep 0.3' "$4 >'$job.out' 2>'$job.err'" "echo \$? >'$job.rc'" >"$job.sh"
  printf '%s\n' "unset TMUX TMUX_PANE" "setsid -f bash '$job.sh'" >"$FIXTURE/$3.sh"
  run_in_pane "$pane_b" "$3"
  for _ in {1..400}; do [[ -s "$job.rc" ]] && break; sleep 0.05; done
  [[ "$(cat "$job.rc")" == "$1" && "$(rows)" == $((before + $2)) ]] || {
    echo "FAIL: #405 $3 rc=$(cat "$job.rc")" >&2; cat "$job.err" >&2; exit 1; }
}
cp "$REGISTRY" "$FIXTURE/registry.5c"
jq -cn '{id: "remote-r", status: "registered"}' >"${REGISTRY%/*}/remote_registry.jsonl"
# The position really is "operator": an unregistered claim is served.
adopted_is 0 0 i405_who "FORMATION_SELF=cron-lead bash '$CLI' whoami"
grep -Fxq 'cron-lead pane=- context=operator' "$FIXTURE/i405_who.job.out"
adopted_is 0 1 i405_cron "FORMATION_SELF=cron-lead bash '$SEND' '$pane_a' 'i405 cron' --no-nudge"
last_row | jq -e '.from == "cron-lead"' >/dev/null
# Registered ids, local and remote, by every way to name a sender.
adopted_is 8 0 i405_self "FORMATION_SELF=worker-a bash '$CLI' msg worker-b 'i405 self'"
grep -Fq 'formation --operator' "$FIXTURE/i405_self.job.err"
adopted_is 8 0 i405_inbox "FORMATION_SELF=worker-a bash '$CLI' inbox"
adopted_is 8 0 i405_remote "FORMATION_SELF=remote-r bash '$CLI' msg worker-b 'i405 remote'"
adopted_is 8 0 i405_from "bash '$SEND' '$pane_b' 'i405 from' --from worker-a --no-nudge"
adopted_is 8 0 i405_mfrom "MAILBOX_FROM=worker-a bash '$SEND' '$pane_b' 'i405 mfrom' --no-nudge"
# The flag is command line only: a job cannot inherit it.
adopted_is 8 0 i405_env "MAILBOX_OPERATOR_FLAG=1 operator_flag=1 FORMATION_SELF=worker-a bash '$CLI' msg worker-b 'i405 env'"
adopted_is 0 0 i405_flag "FORMATION_SELF=worker-a bash '$CLI' --operator whoami"
grep -Fxq 'worker-a pane=- context=operator' "$FIXTURE/i405_flag.job.out"
adopted_is 0 1 i405_sflag "bash '$SEND' --operator '$pane_b' 'i405 sflag' --from worker-a --no-nudge"
last_row | jq -e '.from == "worker-a" and .body == "i405 sflag"' >/dev/null
# In a pane the flag grants nothing.
echo "FORMATION_SELF=worker-a bash '$CLI' --operator whoami" >"$FIXTURE/i405_pane.sh"
run_in_pane "$pane_b" i405_pane
grep -Fxq "worker-b pane=$pane_b context=worker" "$FIXTURE/i405_pane.out"
# A damaged registry cannot clear a claim.
echo '{"id":' >>"$REGISTRY"
adopted_is 8 0 i405_torn "FORMATION_SELF=cron-lead bash '$CLI' msg worker-a 'i405 torn'"
cp "$FIXTURE/registry.5c" "$REGISTRY"
# Same row rule as every other remote registry reader: one object per line.
jq -n '{id: "remote-r"}' >"${REGISTRY%/*}/remote_registry.jsonl"
adopted_is 8 0 i405_multiline "FORMATION_SELF=cron-lead bash '$CLI' whoami"
rm "${REGISTRY%/*}/remote_registry.jsonl"
# FORMATION_REGISTRY=/dev/null does not hide the canonical row.
for spec in "worker-a|8" "cron-lead|0"; do
  rc=0
  FORMATION_TEST_FIXTURE='' FORMATION_REGISTRY=/dev/null bash -c '
    source "$1"; _mailbox_canonical_home() { printf "%s\n" "$FORMATION_HOME"; }
    MAILBOX_CALLER_CONTEXT=operator; mailbox_check_operator_claim "$2"' \
    _ "$HERE/../lib/mailbox_delivery.sh" "${spec%|*}" 2>/dev/null || rc=$?
  [[ "$rc" == "${spec#*|}" ]] || { echo "FAIL: #405 hidden registry ${spec%|*} rc=$rc" >&2; exit 1; }
done

# --- 5d. #399: a relay outlives its pane's owner -------------------------------
badge() { tmux show-options -pqv -t "$pane_b" @formation_mail_pending; }
mail_b() { FORMATION_SELF=lead-x driver bash "$SEND" worker-b "$1" --no-nudge >/dev/null; last_row | jq -r .seq; }
wait_badge() { for _ in {1..200}; do [[ "$(badge)" == "$1" ]] && return 0; sleep 0.05; done; return 1; }
FORMATION_RELAY_FORCE_POLL=1 FORMATION_RELAY_POLL_INTERVAL=0.05 FORMATION_RELAY_READY_FILE="$FIXTURE/owner.ready" \
  bash "$HERE/../lib/mailbox_relay.sh" worker-b "$pane_b" >"$FIXTURE/owner-relay.log" 2>&1 &
owner_relay=$!
for _ in {1..200}; do [[ -s "$FIXTURE/owner.ready" ]] && break; sleep 0.05; done
wait_badge "$(mail_b 'i399 owner')"
tmux set-option -p -t "$pane_b" @formation_identity_locked new-owner
tmux set-option -pu -t "$pane_b" @formation_mail_pending
seq="$(mail_b 'i399 reused')"
for _ in {1..200}; do
  if grep -Fq "seq=$seq not signaled" "$FIXTURE/owner-relay.log" || [[ -n "$(badge)" ]]; then break; fi
  sleep 0.05
done
[[ -z "$(badge)" ]] || { echo "FAIL: #399 relay badged the pane's new owner" >&2; exit 1; }
grep -Fq "seq=$seq not signaled" "$FIXTURE/owner-relay.log"
kill -0 "$owner_relay"
last_row | jq -e '.to == "worker-b" and .body == "i399 reused"' >/dev/null
tmux set-option -p -t "$pane_b" @formation_identity_locked worker-b
wait_badge "$(mail_b 'i399 back')"
# The owner changes while the relay waits for the pane's notify lock.
tmux set-option -pu -t "$pane_b" @formation_mail_pending
notify_lock="$(bash -c 'source "$1"; source "$2"; mailbox_notify_lock_path "$3"' _ \
  "$HERE/../lib/mailbox.sh" "$HERE/../lib/mailbox_notify.sh" "$pane_b")"
[[ -e "$notify_lock" ]]   # the relay really uses this path
exec 7>"$notify_lock"
flock -x 7
seq="$(mail_b 'i399 raced' 7>&-)"
for _ in {1..200}; do grep -Fq "new msg seq=$seq " "$FIXTURE/owner-relay.log" && break; sleep 0.05; done
sleep 0.25
tmux set-option -p -t "$pane_b" @formation_identity_locked new-owner
exec 7>&-
for _ in {1..200}; do
  if grep -Fq "seq=$seq not signaled" "$FIXTURE/owner-relay.log" || [[ -n "$(badge)" ]]; then break; fi
  sleep 0.05
done
[[ -z "$(badge)" ]] || { echo "FAIL: #399 owner changed during the lock wait and was badged" >&2; exit 1; }
grep -Fq "seq=$seq not signaled" "$FIXTURE/owner-relay.log"
tmux set-option -p -t "$pane_b" @formation_identity_locked worker-b
kill "$owner_relay"; wait "$owner_relay" 2>/dev/null || true
owner_relay=""
tmux set-option -pu -t "$pane_b" @formation_mail_pending
rc=0; bash "$HERE/../lib/mailbox_relay.sh" worker-b some-session >/dev/null 2>&1 || rc=$?
[[ "$rc" == 2 ]]

# --- 6. a detached server on the path -----------------------------------------
# Two foreign process sessions between the caller and the pane = a detached
# server sits in between (the shared Codex daemon). The daemon descends from
# the pane that started it, so here the env even agrees with that pane.
detached() { printf "setsid -w setsid -w %s\n" "$1"; }
a_env="export FORMATION_SELF=worker-a FORMATION_PARENT=lead-x FORMATION_SESSION_ID=sid-a TMUX_PANE=$pane_a"
refused() { # label command  -> runs from worker-a's pane through a daemon chain
  refused_in "$pane_a" "$1" "$a_env" "$(detached "$2")"
  cat "$FIXTURE/$1.err" "$FIXTURE/$1.out" | grep -Fq -- '--no-daemon'  # a PTY merges stderr into stdout
}
refused d_report "bash '$CLI' report 'daemon report'"
refused d_inbox "bash '$CLI' inbox --history"
refute grep -Fq 'mail for' "$FIXTURE/d_inbox.out"
refused d_ask "bash '$CLI' ask 'daemon question'"
refute jq -e 'select(.question == "daemon question")' "$FORMATION_REQUEST_LOG"
refused d_send "bash '$SEND' '$pane_lead' 'daemon send' --no-nudge"
refused d_from "bash '$SEND' '$pane_lead' 'daemon send' --from worker-a --no-nudge"
refused d_whoami "bash '$CLI' whoami"
# A tool shell that was given its own PTY is still daemon-served.
refused d_pty "script -qec \"bash '$CLI' report 'pty report'\" /dev/null"
# Sourced use inside a condition (r2 #3): the refusal reaches the caller and
# nothing is appended with an empty sender.
refused_in "$pane_a" d_sourced "$a_env" \
  "$(detached "bash -c \"source '$CLI'; if cmd_report 'sourced daemon'; then exit 0; else exit \\\$?; fi\"")"
# A refused gate leaves no pass marker behind (r2 #4).
refused_in "$pane_a" d_marker "$a_env" \
  "$(detached "bash -c \"source '$CLI'; mailbox_guard_identity 2>/dev/null || :; self_id\"")"
# One live worker left is no proof either.
tmux kill-pane -t "$pane_b"
refused d_lone "bash '$CLI' report 'lone daemon report'"

# register proves its pane once as well.
pane_once="$(new_pane)"
: >"$FIXTURE/tmux-calls.log"
printf '%s\n' "export TMUX_PANE=$pane_once" \
  "PATH='$FIXTURE/shim':\"\$PATH\" bash '$CLI' register --cli codex reg-once" >"$FIXTURE/reg_once.sh"
run_in_pane "$pane_once" reg_once
[[ "$(rc_of reg_once)" == 0 ]]
[[ "$(grep -c '^list-panes -a -F #{pane_id}|#{pane_pid}' "$FIXTURE/tmux-calls.log")" == 1 ]]
grep -v '"reg-once"' "$REGISTRY" >"$FIXTURE/registry.tmp" && cp "$FIXTURE/registry.tmp" "$REGISTRY"
tmux kill-pane -t "$pane_once"

# register never accepts such a shell.
pane_new="$(new_pane)"
refused_in "$pane_new" reg "export TMUX_PANE=$pane_new" \
  "$(detached "bash '$CLI' register --cli codex newbie")"
refute jq -e 'select(.id == "newbie")' "$REGISTRY"

# --- 7. other consumers of the inherited environment --------------------------
pane_b="$(new_pane)"
worker_pane "$pane_b" worker-b lead-y
grep -v '"worker-b"' "$FIXTURE/registry.good" >"$REGISTRY"
row worker-b "$pane_b" lead-y sid-b goal-of-b >>"$REGISTRY"
mkdir -p "$FIXTURE/fakebin"
cat >"$FIXTURE/fakebin/python3" <<SH
#!/bin/bash
printf '%s\n' "\${FORMATION_SESSION_ID:-<unset>}" >"$FIXTURE/receipt.sid"
SH
chmod +x "$FIXTURE/fakebin/python3"
{
  poison
  echo "bash '$HERE/../bin/formation-statusline' </dev/null"
  echo "PATH='$FIXTURE/fakebin':\$PATH bash '$HERE/../hooks/pr_receipt.sh' </dev/null"
  echo "python3 '$HERE/../bin/formation-window-status' apply --task 'task typed in b'"
} >"$FIXTURE/consumers.sh"
run_in_pane "$pane_b" consumers
grep -Fq 'goal-of-b' "$FIXTURE/consumers.out"
refute grep -Fq 'goal-of-a' "$FIXTURE/consumers.out"
[[ "$(cat "$FIXTURE/receipt.sid")" == sid-b ]]
[[ "$(tmux show-options -pqv -t "$pane_b" @harness_task)" == 'task typed in b' ]]
[[ -z "$(tmux show-options -pqv -t "$pane_a" @harness_task)" ]]
# From a daemon chain they stay silent rather than show another worker's data.
rm -f "$FIXTURE/receipt.sid"
{
  echo "$a_env"
  detached "bash '$HERE/../bin/formation-statusline' </dev/null"
  echo "export PATH='$FIXTURE/fakebin':\$PATH"
  detached "bash '$HERE/../hooks/pr_receipt.sh' </dev/null"
} >"$FIXTURE/d_consumers.sh"
run_in_pane "$pane_a" d_consumers
[[ ! -s "$FIXTURE/d_consumers.out" && ! -e "$FIXTURE/receipt.sid" ]]

# Agent instructions must not teach the poisoned lookup.
for doc in "$ROOT/AGENTS.md" "$ROOT/plugins/harness-kimi/AGENTS.md.template"; do
  grep -Fq 'formation whoami' "$doc"
  refute grep -Fq 'display-message -p -t "$TMUX_PANE" '"'"'#{?#{@formation_identity_locked}' "$doc"
done

# --- 8. spawn isolates Codex workers ------------------------------------------
# Real spawn with stub launchers: the command typed into the new pane must
# carry --no-daemon.
cat >"$FIXTURE/guard" <<SH
#!/bin/bash
# Check from a child of the actual spawned process, including inherited limits.
[[ -t 0 ]] || exit 1
python3 -I - >"$FIXTURE/launch.memory" <<'PY'
import pathlib, resource
limit = 8192 * 1024**2
soft, hard = resource.getrlimit(resource.RLIMIT_AS)
if 0 < soft <= hard <= limit:
    print("bounded")
else:
    for row in pathlib.Path("/proc/self/cgroup").read_text().splitlines():
        if row.startswith("0::/"):
            maximum = pathlib.Path("/sys/fs/cgroup", row[4:], "memory.max").read_text().strip()
            if maximum.isdecimal() and 0 < int(maximum) <= limit:
                print("bounded")
PY
printf '%s\n' "\${CODEX_CACHE_SAFE_TIMEOUT_SECONDS:-}" >"$FIXTURE/launch.budget"
printf '%s\n' "\$@" >"$FIXTURE/launch.args"
echo 'Hooks need review'
sleep 300
SH
printf '%s\n' '#!/bin/bash' 'exit 0' >"$FIXTURE/cache-safe"
chmod +x "$FIXTURE/guard" "$FIXTURE/cache-safe"
printf '# probe\n\n## Mission\nnothing\n' >"$FIXTURE/brief.md"
stubs="export HARNESS_CROSS_CLI_GUARD='$FIXTURE/guard' CODEX_CACHE_SAFE_BIN='$FIXTURE/cache-safe' FORMATION_RELAY_LOG_DIR='$FIXTURE'"
# From a daemon chain spawn is refused before anything is created.
refused_in "$pane_a" d_spawn "$a_env" "$stubs" \
  "$(detached "bash '$CLI' spawn --cli codex '$FIXTURE/brief.md' ghost-codex")"
refute jq -e 'select(.id == "ghost-codex")' "$REGISTRY"
[[ ! -e "$FIXTURE/launch.args" ]]

printf '%s\n' "$stubs" "CODEX_CACHE_SAFE_TIMEOUT_SECONDS=120 bash '$CLI' spawn --cli codex '$FIXTURE/brief.md' spawned-codex" >"$FIXTURE/spawn.sh"
run_in_pane "$pane_lead" spawn
for _ in {1..100}; do [[ -s "$FIXTURE/launch.args" ]] && break; sleep 0.05; done
grep -Fxq -- '--no-daemon' "$FIXTURE/launch.args"
grep -Fxq -- '--dangerously-bypass-approvals-and-sandbox' "$FIXTURE/launch.args"
grep -Fxq "$FIXTURE/cache-safe" "$FIXTURE/launch.args"
grep -Fxq '120' "$FIXTURE/launch.budget"
grep -Fxq 'bounded' "$FIXTURE/launch.memory"
grep -Fq 'Formation hook check ' "$FIXTURE/launch.args"
refute grep -Fq 'brief.md' "$FIXTURE/launch.args"
[[ "$(rc_of spawn)" == 1 ]]
last_row | jq -e '.from == "formation-relay" and .to == "lead-now" and
  (.body | startswith("[APPROVAL]") and contains("review-required"))' >/dev/null

# The supported Codex launch must still route a report from its pane (#370).
spawn_pane="$(jq -er 'select(.id == "spawned-codex") | .pane_id' "$REGISTRY")"
echo "bash '$CLI' report 'spawn confirmed'" >"$FIXTURE/spawn-report.sh"
run_in_pane "$spawn_pane" spawn-report
[[ "$(rc_of spawn-report)" == 0 ]]
last_row | jq -e '.from == "spawned-codex" and .to == "lead-now" and .body == "spawn confirmed"' >/dev/null

# --- 9. session-start hook assigns nothing from a daemon ----------------------
{ echo "$a_env"; detached "bash -c \"printf '{}' | bash '$HOOK'\""; } >"$FIXTURE/hook.sh"
run_in_pane "$pane_a" hook
grep -Fq 'cannot be verified' "$FIXTURE/hook.out"
refute grep -Fq 'worker-a' "$FIXTURE/hook.out"
{ echo "$a_env"; detached "script -qec \"printf '{}' | bash '$HOOK'\" /dev/null"; } >"$FIXTURE/hook_pty.sh"
run_in_pane "$pane_a" hook_pty
grep -Fq 'cannot be verified' "$FIXTURE/hook_pty.out"

# --- 10. stale registry rows after a tmux restart (go-live finding) -----------
# Pane ids start again at %0 when the tmux server restarts, so an old row can
# sit on a pane that now belongs to someone else. registry-check classifies,
# registry-prune --stale removes only stale rows and never touches a pane.
{
  row worker-a "$pane_a" lead-x sid-a goal-of-a           # live, lock matches
  row old-dead %987 lead-x sid-o goal-o                   # pane is gone
  row old-reused "$pane_lead" lead-x sid-o goal-o         # pane now locked lead-now
  row old-unlocked "$pane_plain" lead-x sid-o goal-o      # pane now has no lock
} >"$REGISTRY"
# The pane an old row sits on is refused, and the message names the tool.
refused_in "$pane_lead" stale_row_on_lead "bash '$CLI' whoami"
grep -Fq 'formation registry-check' "$FIXTURE/stale_row_on_lead.err"
printf '%s\n' '{"id": "half-written", "pane_id": ' >>"$REGISTRY"   # not a row: left alone
cp "$REGISTRY" "$FIXTURE/registry.stale"
# Both tools work from that refused pane.
echo "bash '$CLI' registry-check" >"$FIXTURE/check.sh"
run_in_pane "$pane_lead" check
[[ "$(rc_of check)" == 0 ]]
grep -Eq "^ok +worker-a +$pane_a +lock=worker-a$" "$FIXTURE/check.out"
grep -Eq '^stale_dead_pane +old-dead +%987 ' "$FIXTURE/check.out"
grep -Eq "^stale_pane_reused +old-reused +$pane_lead +lock=lead-now$" "$FIXTURE/check.out"
grep -Eq "^stale_pane_reused +old-unlocked +$pane_plain +lock=-$" "$FIXTURE/check.out"
grep -Eq '^unparsable ' "$FIXTURE/check.out"
cmp -s "$REGISTRY" "$FIXTURE/registry.stale"
# Dry run by default: nothing written, no backup.
echo "bash '$CLI' registry-prune --stale" >"$FIXTURE/prune_dry.sh"
run_in_pane "$pane_lead" prune_dry
grep -Fq '3 stale row(s) would be removed, 2 kept' "$FIXTURE/prune_dry.out"
cmp -s "$REGISTRY" "$FIXTURE/registry.stale"
refute compgen -G "$REGISTRY.bak-*"
# A failed pane lookup classifies nothing and changes nothing.
if TMUX="$FIXTURE/no-such-socket,1,0" bash "$CLI" registry-prune --stale --apply >/dev/null 2>&1; then
  echo "FAIL: registry-prune ran without a tmux server" >&2; exit 1
else
  [[ "$?" == 4 ]]
fi
cmp -s "$REGISTRY" "$FIXTURE/registry.stale"
# --apply: backup first, then exactly the stale rows go; no pane is touched.
panes_before="$(tmux list-panes -a -F '#{pane_id}|#{pane_dead}' | sort)"
echo "bash '$CLI' registry-prune --stale --apply" >"$FIXTURE/prune.sh"
run_in_pane "$pane_lead" prune
[[ "$(rc_of prune)" == 0 ]]
cmp -s "$(compgen -G "$REGISTRY.bak-*")" "$FIXTURE/registry.stale"
[[ "$(wc -l <"$REGISTRY")" == 2 ]]
jq -e 'select(.id == "worker-a")' "$REGISTRY" >/dev/null 2>&1 || grep -Fq '"worker-a"' "$REGISTRY"
grep -Fq '"half-written"' "$REGISTRY"
refute grep -Eq '"old-(dead|reused|unlocked)"' "$REGISTRY"
[[ "$(tmux list-panes -a -F '#{pane_id}|#{pane_dead}' | sort)" == "$panes_before" ]]
rm -f "$REGISTRY".bak-*
cp "$FIXTURE/registry.good" "$REGISTRY"

# --- 11. a refused probe is throttled like any other --------------------------
# The unread advisor records the probe before running it; otherwise a worker
# whose identity is refused re-runs the probe on every tool boundary.
mkdir -p "$FIXTURE/fakeform" "$FIXTURE/run"
cat >"$FIXTURE/fakeform/formation" <<SH
#!/bin/bash
echo probe >>"$FIXTURE/probes.log"
exit 8
SH
chmod +x "$FIXTURE/fakeform/formation"
for _ in 1 2; do
  printf '%s' '{"hook_event_name":"PostToolUse","session_id":"identity-leak-test"}' |
    XDG_RUNTIME_DIR="$FIXTURE/run" PATH="$FIXTURE/fakeform:$PATH" \
      bash "$HERE/../hooks/mailbox_unread_advisor.sh" >/dev/null 2>&1 || true
done
[[ "$(wc -l <"$FIXTURE/probes.log")" == 1 ]]

echo "PASS: test_codex_identity_leak"
