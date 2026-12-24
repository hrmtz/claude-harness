#!/bin/bash
export FORMATION_TEST_FIXTURE=1  # fixture registry only; see mailbox_identity_registry (#335). No test-driver exception here.
# The pane proof asks the tmux server that $TMUX names; here that is this file's tmux stub.
export TMUX="/nonexistent/formation-test-stub-tmux,4242,0"
# Regression tests for locked caller-pane parent fallback and legacy repair.
# Synthetic only: no live tmux server or Formation state is touched.

set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
BIN="$HERE/../bin/formation"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

export FORMATION_HOME="$TMP/formation-home"
export FORMATION_MAILBOX="$FORMATION_HOME/mailbox/log.jsonl"
export FORMATION_PARENT_REPAIR_BACKUP_ROOT="$TMP/sanada"
mkdir -p "$FORMATION_PARENT_REPAIR_BACKUP_ROOT"
unset FORMATION_SELF
export TMUX_PANE="%42"
printf '# parent route fixture\n' >"$TMP/briefing.md"

CALLER_TTY="pts/216"
PANE_ROWS="%42|$$|/dev/pts/216"
TMUX_LOCKED_ID="lead-locked"
TMUX_NEW_WINDOW_LOG="$TMP/new-window.log"
TMUX_OPTION_DIR="$TMP/tmux-options"
TMUX_PARENT_SET_COUNT="$TMP/parent-set-count"
TMUX_PARENT_ID_READ_COUNT="$TMP/parent-id-read-count"
TMUX_CHILD_ID_READ_COUNT="$TMP/child-id-read-count"
TMUX_FAIL_PARENT_SET_AT=0
TMUX_PARENT_ID_CHANGE_AT=0
TMUX_CHILD_ID_CHANGE_AT=0
TMUX_DEAD_PANE=""
PS_PARENT_PID=$(( $$ + 1 ))
PS_FAIL_TTY=0
mkdir -p "$TMUX_OPTION_DIR"
: >"$TMUX_NEW_WINDOW_LOG"
: >"$TMUX_PARENT_SET_COUNT"
: >"$TMUX_PARENT_ID_READ_COUNT"
: >"$TMUX_CHILD_ID_READ_COUNT"

# The caller is proven to be in %42 by ancestry: this shell is the pane's own
# process in the mocked pane list. The controlling-TTY fallback that #216
# added for wrappers that break the pid chain was removed again in
# claude-harness#335 (a pane is proven by ancestry or not at all), so a caller
# that only holds the pane's terminal is now refused; see the block below.
# An unknown TTY omits the parent. A failed listing can still have output.
ps() {
  [[ "$*" == "-eo pid=,ppid=,sid=,comm=" ]] || return 1
  printf '%s %s %s bash\n' "$$" "$PS_PARENT_PID" "$$"
  [[ -n "$CALLER_TTY" && "$CALLER_TTY" != "?" ]] || return 0
  printf '%s 1 %s sh\n' "$PS_PARENT_PID" "$$"
  [[ "$PS_FAIL_TTY" == "0" ]]
}

tmux() {
  [[ "$1" != -S ]] || shift 2
  local command="${1:-}" target="" option="" value="" unset_option=0
  local value_only=0
  local read_count
  shift || true
  local -a args=("$@")
  local i
  for ((i=0; i<${#args[@]}; i++)); do
    case "${args[$i]}" in
      -t)
        i=$((i + 1))
        target="${args[$i]}"
        ;;
      -u) unset_option=1 ;;
      -v) value_only=1 ;;
      @*)
        option="${args[$i]}"
        if ((i + 1 < ${#args[@]})); then value="${args[$((i + 1))]}"; fi
        ;;
    esac
  done
  local option_file=""
  if [[ -n "$target" && -n "$option" ]]; then
    option_file="$TMUX_OPTION_DIR/${target#%}.${option#@}"
  fi
  case "$command" in
    list-panes)
      printf '%b\n' "$PANE_ROWS"
      ;;
    display-message)
      [[ "$target" != "$TMUX_DEAD_PANE" ]] || return 1
      if [[ " ${args[*]} " == *'#{pane_pid}'* ]]; then echo 17; return; fi
      if [[ " ${args[*]} " == *formation_parent_id* ]]; then
        # The identity gate's own read (lock|spawn marker). %42 is the lead:
        # locked, no marker. Not counted as one of the reads raced below.
        if [[ "$target" == "%42" ]]; then printf '%s|\n' "$TMUX_LOCKED_ID"; else printf '|\n'; fi
      elif [[ "$target" == "%42" ]]; then
        read_count="$(cat "$TMUX_PARENT_ID_READ_COUNT" 2>/dev/null || echo 0)"
        read_count=$((read_count + 1))
        printf '%s\n' "$read_count" >"$TMUX_PARENT_ID_READ_COUNT"
        if [[ "$TMUX_PARENT_ID_CHANGE_AT" -gt 0 &&
              "$read_count" -ge "$TMUX_PARENT_ID_CHANGE_AT" ]]; then
          printf 'changed-parent\n'
        else
          printf '%s\n' "$TMUX_LOCKED_ID"
        fi
      elif [[ -f "$TMUX_OPTION_DIR/${target#%}.formation_identity_locked" ]]; then
        read_count="$(cat "$TMUX_CHILD_ID_READ_COUNT" 2>/dev/null || echo 0)"
        read_count=$((read_count + 1))
        printf '%s\n' "$read_count" >"$TMUX_CHILD_ID_READ_COUNT"
        if [[ "$TMUX_CHILD_ID_CHANGE_AT" -gt 0 &&
              "$read_count" -ge "$TMUX_CHILD_ID_CHANGE_AT" ]]; then
          printf 'recycled-child\n'
        else
          cat "$TMUX_OPTION_DIR/${target#%}.formation_identity_locked"
        fi
      elif [[ -f "$TMUX_OPTION_DIR/${target#%}.formation_id" ]]; then
        cat "$TMUX_OPTION_DIR/${target#%}.formation_id"
      else
        return 1
      fi
      ;;
    new-window)
      printf 'new-window\n' >>"$TMUX_NEW_WINDOW_LOG"
      printf '%%99\n'
      ;;
    show-options)
      [[ "$target" != "$TMUX_DEAD_PANE" ]] || return 1
      if [[ -n "$option_file" && -f "$option_file" ]]; then
        value="$(cat "$option_file")"
        if [[ "$value_only" == "1" ]]; then
          printf '%s\n' "$value"
        elif [[ "$value" == %* || "$value" == *[\ \;\"]* ]]; then
          # Match the tmux syntax that exposed #216: ordinary show-options
          # quotes values such as pane ids, while show-options -v is raw.
          printf '%s "%s"\n' "$option" "${value//\\/\\\\}"
        else
          printf '%s %s\n' "$option" "$value"
        fi
      fi
      ;;
    set-option)
      [[ "$target" != "$TMUX_DEAD_PANE" ]] || return 1
      if [[ "$option" == "@formation_parent_id" ||
            "$option" == "@formation_parent_pane" ]]; then
        local count
        count="$(cat "$TMUX_PARENT_SET_COUNT" 2>/dev/null || echo 0)"
        count=$((count + 1))
        printf '%s\n' "$count" >"$TMUX_PARENT_SET_COUNT"
        if [[ -n "$option_file" ]]; then
          if [[ "$unset_option" == "1" ]]; then
            rm -f "$option_file"
          else
            printf '%s\n' "$value" >"$option_file"
          fi
        fi
        case ",$TMUX_FAIL_PARENT_SET_AT," in
          *",$count,"*) return 1 ;;
        esac
      elif [[ -n "$option_file" ]]; then
        if [[ "$unset_option" == "1" ]]; then
          rm -f "$option_file"
        else
          printf '%s\n' "$value" >"$option_file"
        fi
      fi
      ;;
    *)
      return 0
      ;;
  esac
}

# shellcheck source=/dev/null
source "$BIN"

# This file changes the simulated caller between calls inside one process.
# Production proves its pane once per process, so drop the cached proof before
# every gate run and every direct pane lookup here.
eval "_cached_$(declare -f mailbox_resolve_caller_pane)"
mailbox_resolve_caller_pane() { _MAILBOX_PROOF_PID=""; _cached_mailbox_resolve_caller_pane; }
mailbox_require_identity() { _MAILBOX_PROOF_PID=""; mailbox_guard_identity; }
codex_cache_preflight() {
  CODEX_LAUNCH_BIN=/bin/true
}
codex_start_gate() { :; }
resolve_cross_cli_guard() {
  printf '/bin/true'
}
start_mailbox_relay() {
  return 0
}
sleep() {
  return 0
}

cmd_spawn --cli codex "$TMP/briefing.md" tty-parent-worker

row="$(registry_get tty-parent-worker)"
[[ "$(printf '%s\n' "$row" | jq -r '.parent_id')" == "lead-locked" ]]
[[ "$(printf '%s\n' "$row" | jq -r '.parent_pane')" == "%42" ]]
[[ "$(printf '%s\n' "$row" | jq -r '.parent_route_state')" == "ROUTABLE" ]]
[[ "$(wc -l <"$REGISTRY")" -eq 1 ]]

# A verified pane cannot fall through to shell-$$/pane-%N when its
# locked/legacy Formation identity is empty. Refusal precedes pane+row creation.
before_rows="$(wc -l <"$REGISTRY")"
before_windows="$(wc -l <"$TMUX_NEW_WINDOW_LOG")"
TMUX_LOCKED_ID=""
if empty_identity_out="$(cmd_spawn --cli codex "$TMP/briefing.md" \
    empty-identity-worker 2>&1)"; then
  echo "FAIL: empty pane identity spawned a worker" >&2
  exit 1
fi
grep -Fq 'no valid locked/legacy Formation identity' <<<"$empty_identity_out"
[[ "$(wc -l <"$REGISTRY")" == "$before_rows" ]]
[[ "$(wc -l <"$TMUX_NEW_WINDOW_LOG")" == "$before_windows" ]]
TMUX_LOCKED_ID="invalid identity"
if cmd_spawn --cli codex "$TMP/briefing.md" invalid-identity-worker \
    >/dev/null 2>&1; then
  echo "FAIL: invalid pane identity spawned a worker" >&2
  exit 1
fi
[[ "$(wc -l <"$REGISTRY")" == "$before_rows" ]]
[[ "$(wc -l <"$TMUX_NEW_WINDOW_LOG")" == "$before_windows" ]]
TMUX_LOCKED_ID="lead-locked"

# Existing two-field list-panes mocks retain their ancestry proof.
PANE_ROWS="%55|$$"
[[ "$(mailbox_resolve_caller_pane)" == "%55" ]]
PANE_ROWS="%42|$$|/dev/pts/216"

# #626. A retry must discard every row from the previous snapshot.
(
  tmux() {
    [[ "$1" == list-panes ]] || return 1
    local index
    index="$(wc -c <"$TMP/listings")"
    printf . >>"$TMP/listings"
    printf '%s\n' "${listings[index]}"
  }
  check_listing() {
    local expected="$1" result
    shift
    local -a listings=("$@")
    : >"$TMP/listings"
    result="$(mailbox_resolve_caller_pane)" || result=refused
    [[ "$result" == "$expected" && "$(wc -c <"$TMP/listings")" -eq "$#" ]] || {
      echo "FAIL: expected $expected after $# listings, got $result after $(wc -c <"$TMP/listings")" >&2
      exit 1
    }
  }
  live="$PANE_ROWS|0"
  partial="$live"$'\n%77|'
  conflict="$live"$'\n%42|'
  check_listing %42 "$live"
  check_listing %42 "%42|" "$live"
  check_listing %42 "$partial" "$partial" "$partial"
  check_listing refused "%42|" "%42|" "%42|"
  check_listing refused "%42|$$|" "$PANE_ROWS|" "%42|$$|"
  check_listing refused "$conflict" "$conflict" "$conflict"
  check_listing refused "$partial" '%77|1||0'
  check_listing refused '%42|1||0'
  check_listing refused "$PANE_ROWS|1"
  echo "PASS 9/9 Linux pane proof, bounded retries, snapshot isolation and refusals"
)

# A stale inherited pane id cannot redirect the proof to a sibling.
TMUX_PANE="%77"
[[ "$(mailbox_resolve_caller_pane)" == "%42" ]]
TMUX_PANE="%42"

# Holding a pane's terminal without descending from its own process proves
# nothing (#335; this was the #216 fallback), and neither does a pane id in
# the environment. An unreadable process chain is unproven too.
PANE_ROWS='%42|1|/dev/pts/216'
if mailbox_resolve_caller_pane >/dev/null; then
  echo "FAIL: controlling-TTY match without ancestry acquired a parent route" >&2
  exit 1
fi
PANE_ROWS="%42|$$|/dev/pts/216"
CALLER_TTY="?"
if mailbox_resolve_caller_pane >/dev/null; then
  echo "FAIL: caller with an unreadable process chain acquired a parent route" >&2
  exit 1
fi
[[ "$MAILBOX_CALLER_PROOF_ERROR" == "the process table could not be read for pid $PS_PARENT_PID" ]]
TMUX="" _MAILBOX_PROOF_PID="" mailbox_prove_caller_pane
[[ -z "$MAILBOX_CALLER_PANE" && -z "$MAILBOX_CALLER_PROOF_ERROR" ]]
CALLER_TTY="pts/216"
PS_FAIL_TTY=1
if mailbox_resolve_caller_pane >/dev/null; then
  echo "FAIL: failed ps lookup acquired a parent route" >&2
  exit 1
fi
[[ "$MAILBOX_CALLER_PROOF_ERROR" == "the process table could not be read for pid $$" ]]
echo "PASS 3/3 missing ancestor with and without TMUX and failed process listing"
PS_FAIL_TTY=0
SAVED_TMUX="$TMUX"
unset TMUX   # the next section runs outside tmux: the operator route

# A semantic id alone cannot choose a server. Existing pull-only registrations
# still show an unroutable parent in status.
FORMATION_SELF="cron-lead"
# The tmux mock hands every spawn pane %99, and spawn now refuses to add a
# second row for a pane that is already registered (#335), so free it first.
registry_remove tty-parent-worker
rc=0
cmd_spawn --cli codex "$TMP/briefing.md" pull-only-worker || rc=$?
[[ "$rc" == 8 && -z "$(registry_get pull-only-worker)" ]]
export TMUX="$SAVED_TMUX"
registry_add pull-only-worker %99 fixture "$TMP/briefing.md" sid codex fixture "" 0 cron-lead ""
row="$(registry_get pull-only-worker)"
[[ "$(printf '%s\n' "$row" | jq -r '.parent_id')" == "cron-lead" ]]
[[ "$(printf '%s\n' "$row" | jq -r '.parent_pane // empty')" == "" ]]
[[ "$(printf '%s\n' "$row" | jq -r '.parent_route_state')" == "UNROUTABLE" ]]
pull_status="$(cmd_status)"
grep -E '^pull-only-worker .*parent=UNROUTABLE' <<<"$pull_status" >/dev/null
registry_remove pull-only-worker
unset FORMATION_SELF

CALLER_TTY="pts/216"
PANE_ROWS="%42|$$|/dev/pts/216"

# A legacy null route is visibly unhealthy, and status remains read-only.
registry_remove tty-parent-worker
printf 'legacy-null\n' >"$TMUX_OPTION_DIR/99.formation_identity_locked"
tmux set-option -p -u -t %99 @formation_parent_id
tmux set-option -p -u -t %99 @formation_parent_pane
: >"$TMUX_PARENT_SET_COUNT"
jq -cn '{
  id:"legacy-null",pane_id:"%99",session_name:"formation-legacy-null",
  briefing:"legacy.md",spawned:"2026-07-27T00:00:00Z",cli:"codex",
  exclusive_input:true,parent_id:null,parent_pane:null
}' >>"$REGISTRY"
before_status="$(sha256sum "$REGISTRY" | awk '{print $1}')"
status_out="$(cmd_status)"
after_status="$(sha256sum "$REGISTRY" | awk '{print $1}')"
[[ "$before_status" == "$after_status" ]]
[[ "$(grep -c '^legacy-null ' <<<"$status_out")" -eq 1 ]]
grep -Fq 'parent=UNROUTABLE' <<<"$status_out"

# Repair derives both fields from the verified current pane and its immutable
# identity. It updates in place under the registry lock; retry is a true no-op.
before_count="$(wc -l <"$REGISTRY")"
before_backups="$(find "$FORMATION_PARENT_REPAIR_BACKUP_ROOT" -mindepth 1 \
  -maxdepth 1 -type d 2>/dev/null | wc -l)"
if first_repair="$(cmd_repair_parent legacy-null 2>&1)"; then
  :
else
  first_repair_rc=$?
  echo "FAIL: initial repair rc=$first_repair_rc: $first_repair" >&2
  exit 1
fi
after_first_count="$(wc -l <"$REGISTRY")"
after_first_hash="$(sha256sum "$REGISTRY" | awk '{print $1}')"
after_first_backups="$(find "$FORMATION_PARENT_REPAIR_BACKUP_ROOT" -mindepth 1 \
  -maxdepth 1 -type d | wc -l)"
second_repair="$(cmd_repair_parent legacy-null)"
after_second_count="$(wc -l <"$REGISTRY")"
after_second_hash="$(sha256sum "$REGISTRY" | awk '{print $1}')"
after_second_backups="$(find "$FORMATION_PARENT_REPAIR_BACKUP_ROOT" -mindepth 1 \
  -maxdepth 1 -type d | wc -l)"
[[ "$first_repair" == *"parent route repaired"* ]]
[[ "$first_repair" == *"backup=$FORMATION_PARENT_REPAIR_BACKUP_ROOT/"* ]]
[[ "$second_repair" == *"(no-op)"* ]]
[[ "$before_count" == "$after_first_count" ]]
[[ "$after_first_count" == "$after_second_count" ]]
[[ "$after_first_hash" == "$after_second_hash" ]]
[[ "$after_first_backups" -eq $((before_backups + 1)) ]]
[[ "$after_second_backups" -eq "$after_first_backups" ]]
[[ "$(cat "$TMUX_OPTION_DIR/99.formation_parent_id")" == "lead-locked" ]]
[[ "$(cat "$TMUX_OPTION_DIR/99.formation_parent_pane")" == "%42" ]]
row="$(registry_get legacy-null)"
[[ "$(printf '%s\n' "$row" | jq -r '.parent_id')" == "lead-locked" ]]
[[ "$(printf '%s\n' "$row" | jq -r '.parent_pane')" == "%42" ]]
[[ "$(printf '%s\n' "$row" | jq -r '.parent_route_state')" == "ROUTABLE" ]]
[[ "$(printf '%s\n' "$row" | jq -r '.parent_route_reason')" == "null" ]]
[[ "$(printf '%s\n' "$row" | jq -r '.parent_route_repaired_via')" == \
   "locked-caller" ]]
before_repaired_status="$(sha256sum "$REGISTRY" | awk '{print $1}')"
status_out="$(cmd_status)"
after_repaired_status="$(sha256sum "$REGISTRY" | awk '{print $1}')"
[[ "$before_repaired_status" == "$after_repaired_status" ]]
[[ "$(grep -c '^legacy-null ' <<<"$status_out")" -eq 1 ]]
grep -Fq 'parent=lead-locked@%42' <<<"$status_out"
backup_dir="${first_repair##*backup=}"
[[ -s "$backup_dir/registry.jsonl.preimage" ]]
[[ -s "$backup_dir/target-row.json" ]]
jq -e '
  .worker_id == "legacy-null"
  and .pane_id == "%99"
  and .parent_id.set == false
  and .parent_pane.set == false
' "$backup_dir/pane-options.json" >/dev/null

# The repaired registry+pane pair passes formation-mail-nudge's own strict
# route predicate; dry-run would alert the verified parent, not report the
# route unavailable.
NUDGE_FAKE="$TMP/nudge-bin"
NUDGE_CFG="$TMP/nudge-pane.json"
mkdir -p "$NUDGE_FAKE"
jq -n '{
  pane:"%99",seq:"9",exclusive:"1",task:"fixture",role:"worker",
  worker:"legacy-null",parent_id:"lead-locked",parent_pane:"%42"
}' >"$NUDGE_CFG"
cat >"$NUDGE_FAKE/tmux" <<'PY'
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
p = json.loads(Path(os.environ["NUDGE_CFG"]).read_text())
assert sys.argv[1] == "-S"
cmd = sys.argv[3]
if cmd == "display-message" and sys.argv[-1] == "#{pid}":
    print(4242)
if cmd == "list-panes":
    print("|".join(p[k] for k in (
        "pane", "seq", "exclusive", "task", "role", "worker",
        "parent_id", "parent_pane"
    )))
elif cmd == "capture-pane":
    print("idle")
PY
chmod +x "$NUDGE_FAKE/tmux"
NUDGE_HELPER="$HERE/../bin/formation-mail-nudge"
NUDGE_CFG="$NUDGE_CFG" PATH="$NUDGE_FAKE:/usr/bin:/bin" \
  FORMATION_HOME="$FORMATION_HOME" "$NUDGE_HELPER" \
  --stale 1 --idle 1 --verify 1 >/dev/null
nudge_state="$FORMATION_HOME/state/mail-nudge/pane-99.json"
jq '
  .attempted=true
  | .attempt_result="attempted-unconfirmed"
  | .attempted_at=0
  | .attempt_snapshot_crc=.snapshot_crc
  | .attempt_mailbox_seq=9
  | .receipt="attempted-unconfirmed"
' "$nudge_state" >"$nudge_state.tmp"
mv "$nudge_state.tmp" "$nudge_state"
nudge_dry_out="$(NUDGE_CFG="$NUDGE_CFG" PATH="$NUDGE_FAKE:/usr/bin:/bin" \
  FORMATION_HOME="$FORMATION_HOME" "$NUDGE_HELPER" --dry-run \
  --stale 1 --idle 1 --verify 1)"
grep -Fq 'result=would-alert-parent' <<<"$nudge_dry_out"
! grep -Fq 'parent-route-unavailable' <<<"$nudge_dry_out"

add_null_worker() {
  local worker="$1" pane="$2"
  registry_add "$worker" "$pane" "formation-$worker" "$TMP/briefing.md"
  printf '%s\n' "$worker" >"$TMUX_OPTION_DIR/${pane#%}.formation_identity_locked"
  rm -f "$TMUX_OPTION_DIR/${pane#%}.formation_parent_id" \
    "$TMUX_OPTION_DIR/${pane#%}.formation_parent_pane"
}

capture_repair() {
  local worker="$1"
  if REPAIR_OUT="$(cmd_repair_parent "$worker" 2>&1)"; then
    REPAIR_RC=0
  else
    REPAIR_RC=$?
  fi
}

reset_tmux_faults() {
  TMUX_FAIL_PARENT_SET_AT=0
  TMUX_PARENT_ID_CHANGE_AT=0
  TMUX_CHILD_ID_CHANGE_AT=0
  TMUX_DEAD_PANE=""
  : >"$TMUX_PARENT_SET_COUNT"
  : >"$TMUX_PARENT_ID_READ_COUNT"
  : >"$TMUX_CHILD_ID_READ_COUNT"
}

# Missing, conflicting, invalid, headless, and ambiguous repairs fail closed.
capture_repair absent-worker
[[ "$REPAIR_RC" -eq 2 ]]
registry_add conflict-worker %98 formation-conflict "$TMP/briefing.md" \
  "" codex conflict goal 0 other-parent %88
capture_repair conflict-worker
[[ "$REPAIR_RC" -eq 5 ]]
registry_add invalid-lock-worker %97 formation-invalid "$TMP/briefing.md"
TMUX_LOCKED_ID="invalid identity"
capture_repair invalid-lock-worker
[[ "$REPAIR_RC" -eq 8 ]]   # the identity gate refuses an invalid lock first
TMUX_LOCKED_ID="lead-locked"
# A caller whose pane cannot be proven is refused by the identity gate.
CALLER_TTY="?"
capture_repair invalid-lock-worker
[[ "$REPAIR_RC" -eq 8 ]]
CALLER_TTY="pts/216"
registry_add duplicate-worker %95 formation-duplicate-a "$TMP/briefing.md"
registry_add duplicate-worker %96 formation-duplicate-b "$TMP/briefing.md"
duplicate_count="$(wc -l <"$REGISTRY")"
capture_repair duplicate-worker
[[ "$REPAIR_RC" -eq 5 ]]
[[ "$(wc -l <"$REGISTRY")" == "$duplicate_count" ]]

# Closed/recycled child panes and caller/child identity races are refused.
add_null_worker identity-mismatch %94
printf 'different-worker\n' >"$TMUX_OPTION_DIR/94.formation_identity_locked"
capture_repair identity-mismatch
[[ "$REPAIR_RC" -eq 5 ]]
add_null_worker dead-worker %93
TMUX_DEAD_PANE="%93"
capture_repair dead-worker
[[ "$REPAIR_RC" -eq 5 ]]
reset_tmux_faults
add_null_worker parent-race %92
TMUX_PARENT_ID_CHANGE_AT=2
capture_repair parent-race
[[ "$REPAIR_RC" -eq 5 ]]
[[ ! -e "$TMUX_OPTION_DIR/92.formation_parent_id" ]]
reset_tmux_faults
add_null_worker child-race %91
TMUX_CHILD_ID_CHANGE_AT=2
capture_repair child-race
[[ "$REPAIR_RC" -eq 5 ]]
[[ ! -e "$TMUX_OPTION_DIR/91.formation_parent_id" ]]
reset_tmux_faults

# Either pane-option write failure rolls back both options and leaves the
# registry route null. A failed atomic registry replace does the same.
add_null_worker fail-first-set %90
TMUX_FAIL_PARENT_SET_AT=1
capture_repair fail-first-set
[[ "$REPAIR_RC" -eq 7 ]]
[[ ! -e "$TMUX_OPTION_DIR/90.formation_parent_id" ]]
[[ ! -e "$TMUX_OPTION_DIR/90.formation_parent_pane" ]]
registry_get fail-first-set | jq -e \
  '.parent_id == null and .parent_pane == null' >/dev/null
reset_tmux_faults

add_null_worker fail-second-set %89
TMUX_FAIL_PARENT_SET_AT=2
capture_repair fail-second-set
[[ "$REPAIR_RC" -eq 7 ]]
[[ ! -e "$TMUX_OPTION_DIR/89.formation_parent_id" ]]
[[ ! -e "$TMUX_OPTION_DIR/89.formation_parent_pane" ]]
registry_get fail-second-set | jq -e \
  '.parent_id == null and .parent_pane == null' >/dev/null
reset_tmux_faults

add_null_worker fail-registry %88
mv() {
  if [[ "${1:-}" == *".registry.parent-repair."* ]]; then
    return 1
  fi
  command mv "$@"
}
capture_repair fail-registry
unset -f mv
[[ "$REPAIR_RC" -eq 7 ]]
[[ ! -e "$TMUX_OPTION_DIR/88.formation_parent_id" ]]
[[ ! -e "$TMUX_OPTION_DIR/88.formation_parent_pane" ]]
registry_get fail-registry | jq -e \
  '.parent_id == null and .parent_pane == null' >/dev/null

reset_tmux_faults
add_null_worker fail-rollback %87
TMUX_FAIL_PARENT_SET_AT="2,3"
capture_repair fail-rollback
[[ "$REPAIR_RC" -eq 8 ]]
grep -Fq 'PARTIAL REPAIR' <<<"$REPAIR_OUT"
registry_get fail-rollback | jq -e \
  '.parent_id == null and .parent_pane == null' >/dev/null

echo "test_parent_route_repair: passed"
