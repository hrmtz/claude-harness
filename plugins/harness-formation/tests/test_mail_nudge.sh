#!/usr/bin/env bash
export FORMATION_TEST_FIXTURE=1 FORMATION_TEST_OPERATOR=1  # fixture state only; see mailbox_identity_registry (#335)
set -euo pipefail
trap 'echo "FAIL: test_mail_nudge line $LINENO" >&2' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
TMP="$(mktemp -d)"
trap '[[ "${KEEP_MAIL_NUDGE_TMP:-0}" == "1" ]] || rm -rf "${TMP:?}"' EXIT
FAKE="$TMP/bin"
export TMUX="$TMP/socket,4242,0"
mkdir -p "$FAKE"

cat >"$FAKE/tmux" <<'PY'
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
cfg = json.loads(Path(os.environ["TMUX_FIXTURE"]).read_text())
args = sys.argv[1:]
assert args[:2] == ["-S", os.environ["TMUX"].rsplit(",", 2)[0]]
args = args[2:]
cmd = args[0]
if cmd == "list-panes":
    p = cfg["pane"]
    print("|".join(str(p.get(k, "")) for k in
        ("pane", "seq", "exclusive", "task", "role", "worker", "parent_id", "parent_pane")))
elif cmd == "capture-pane":
    print(cfg["pane"].get("snapshot", "idle"))
elif cmd == "show-options":
    if "@formation_exclusive_input" in args:
        print(cfg["pane"].get("exclusive", "0"))
    elif "@formation_cli" in args:
        print(cfg["pane"].get("cli", ""))
    else:
        print("")
elif cmd == "display-message":
    if "#{pid}" in args:
        print("4242")
    elif "#{pane_mode}" in args:
        print("0")
    elif "#{pane_id}" in args:
        print(args[args.index("-t") + 1])
elif cmd in ("load-buffer", "paste-buffer", "send-keys", "delete-buffer", "set-option"):
    with open(os.environ["TMUX_MUTATIONS"], "a") as log:
        log.write(cmd + " " + " ".join(args[1:]) + "\n")
    if cmd == "load-buffer":
        sys.stdin.read()
PY
chmod +x "$FAKE/tmux"

HELPER="$HERE/../bin/formation-mail-nudge"
CFG="$TMP/tmux.json"
MUT="$TMP/mutations.log"
export PATH="$FAKE:/usr/bin:/bin" TMUX_FIXTURE="$CFG" TMUX_MUTATIONS="$MUT"
export FORMATION_SUBMIT_SETTLE_S=0 FORMATION_SUBMIT_RETRY_S=0
sha256=(sha256sum)
command -v sha256sum >/dev/null || sha256=(shasum -a 256)

write_fixture() {
  local home="$1" reg_exclusive="$2" pane_exclusive="$3" role="${4:-worker}"
  mkdir -p "$home/formation"
  jq -cn --arg ex "$reg_exclusive" \
    '{id:"child",pane_id:"%42",exclusive_input:($ex=="1"),
      parent_id:"parent",parent_pane:"%7"}' >"$home/formation/registry.jsonl"
  jq -n --arg ex "$pane_exclusive" --arg role "$role" \
    '{pane:{pane:"%42",seq:"9",exclusive:$ex,task:"fixture",role:$role,
      worker:"child",parent_id:"parent",parent_pane:"%7",snapshot:"idle"}}' >"$CFG"
  : >"$MUT"
}

age_state() {
  local state="$1"
  local old
  old="$(( $(date +%s) - 10 ))"
  jq --argjson old "$old" '.first_seen_at=$old | .snapshot_since=$old' "$state" >"$state.tmp"
  mv "$state.tmp" "$state"
}

# Both exclusive gates are independently mandatory.
for gates in "0 1" "1 0"; do
  home="$TMP/gate-${gates// /-}"
  write_fixture "$home" $gates
  FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
  age_state "$home/state/mail-nudge/pane-42.json"
  FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
  ! grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"
done

# Missing, stale/latest-mismatched registry routes are zero-keystroke.
for mode in missing mismatch; do
  home="$TMP/registry-$mode"
  write_fixture "$home" 1 1
  if [[ "$mode" == "missing" ]]; then
    : >"$home/formation/registry.jsonl"
  else
    jq -cn '{id:"child",pane_id:"%99",exclusive_input:true,
      parent_id:"parent",parent_pane:"%7"}' >>"$home/formation/registry.jsonl"
  fi
  FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
  age_state "$home/state/mail-nudge/pane-42.json"
  FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
  ! grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"
done

# A far-ahead pending sequence that never becomes attempt-eligible alerts its
# parent once with a strict reason and sends zero child/parent prompt keys.
for reason in nonexclusive registry-route-invalid idle-never-stable; do
  home="$TMP/no-attempt-$reason"
  write_fixture "$home" 1 1
  jq '.pane.seq="9001"' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
  case "$reason" in
    nonexclusive)
      jq '.pane.exclusive="0"' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
      ;;
    registry-route-invalid)
      jq -cn '{id:"child",pane_id:"%99",exclusive_input:true,
        parent_id:"parent",parent_pane:"%7"}' >>"$home/formation/registry.jsonl"
      ;;
  esac
  FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 \
    --no-attempt-alert 1 >/dev/null
  no_attempt_state="$home/state/mail-nudge/pane-42.json"
  jq '.first_seen_at=0' "$no_attempt_state" >"$no_attempt_state.tmp"
  mv "$no_attempt_state.tmp" "$no_attempt_state"
  if [[ "$reason" == "idle-never-stable" ]]; then
    jq '.pane.snapshot="still repainting"' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
  fi
  : >"$MUT"
  FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 \
    --no-attempt-alert 1 >"$TMP/no-attempt-$reason.out"
  jq -e --arg reason "$reason" '
    .pending_seq == 9001
    and .attempted == false
    and .receipt == "parent-alerted-no-attempt"
    and .no_attempt_reason == $reason
    and .parent_alerted == true
  ' "$no_attempt_state" >/dev/null
  [[ "$(grep -c "reason=$reason" "$home/mailbox/log.jsonl")" -eq 1 ]]
  ! grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"
  FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 \
    --no-attempt-alert 1 >/dev/null
  [[ "$(grep -c "reason=$reason" "$home/mailbox/log.jsonl")" -eq 1 ]]
  ! grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"
done

# Activity can defer only the informational no-attempt notice (#297).
sweep_pending() {
  FORMATION_HOME="$home" "$HELPER" --idle 900 --no-attempt-alert 300 "$@"
}

observe_pending() {
  state="$home/state/mail-nudge/pane-42.json"
  sweep_pending >/dev/null
  jq '.first_seen_at=0' "$state" >"$state.tmp" && mv "$state.tmp" "$state"
}

change_pane() {
  jq "$@" "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
}

for footer in '◦ Working' '✻ Precipitating…' '• Waiting for background terminal'; do
  home="$(mktemp -d "$TMP/busy.XXXXXXXX")"
  write_fixture "$home" 1 1
  change_pane --arg label "$footer" '.pane.snapshot="\($label) (24m 7s · ↓ 78.8k tokens)"'
  observe_pending
  change_pane '.pane.snapshot |= sub("7s"; "8s")'
  before="$("${sha256[@]}" "$state")"
  sweep_pending --dry-run >"$TMP/busy-dry.out"
  grep -Fq 'would-defer-idle-notice' "$TMP/busy-dry.out"
  [[ "$("${sha256[@]}" "$state")" == "$before" && ! -s "$MUT" ]]
  sweep_pending >"$TMP/busy.out"
  jq -e '.receipt=="not-attempted" and (.attempted or .parent_alerted | not)' "$state" >/dev/null
  [[ ! -s "$home/mailbox/log.jsonl" && ! -s "$MUT" ]]
  if grep -q '78.8k' "$state" "$TMP/busy.out"; then exit 1; fi

  # The timer stopped. Repainting something else is not evidence of activity.
  change_pane '.pane.snapshot = "repaint\n" + .pane.snapshot'
  sweep_pending >/dev/null
  jq -e '.to=="parent" and (.body|contains("mail-nudge info")) and
    (.body|contains("reason=idle-never-stable")) and
    (.body|contains("inspection required")|not)' "$home/mailbox/log.jsonl" >/dev/null
done

# The real codex background-wait footer carries a trailing status suffix (#296).
home="$TMP/codex-bg"
write_fixture "$home" 1 1
change_pane '.pane.snapshot="◦ Waiting for background terminal (41m 47s • esc to interrupt) · 1 background terminal running · /ps to view · /stop to close"'
observe_pending
change_pane '.pane.snapshot |= sub("47s"; "48s")'
sweep_pending --dry-run | grep -Fq 'would-defer-idle-notice'

# Text in a prompt or a quote is not an activity footer.
home="$TMP/quoted"
write_fixture "$home" 1 1
change_pane '.pane.snapshot="› Working (31s)"'
observe_pending
change_pane '.pane.snapshot="› Working (32s)"'
sweep_pending >/dev/null
[[ "$(grep -c 'reason=idle-never-stable' "$home/mailbox/log.jsonl")" == 1 ]]

# Even with no activity at all the parent gets one notice across increasing
# pending numbers. A badge clear starts another interval.
home="$TMP/stopped"
write_fixture "$home" 1 1
for seq in 9 10 11; do
  change_pane --arg seq "$seq" '.pane.seq=$seq'
  observe_pending
  sweep_pending >/dev/null
  [[ "$(grep -c 'reason=idle-never-stable' "$home/mailbox/log.jsonl")" == 1 ]]
  if [[ "$seq" == 9 ]]; then
    # A v1 notice from before the upgrade still counts.
    jq 'del(.timer_crc,.idle_notified)' "$state" >"$state.tmp" && mv "$state.tmp" "$state"
  fi
done
change_pane '.pane.seq=""'
sweep_pending >/dev/null
change_pane '.pane.seq="12"'
observe_pending
sweep_pending >/dev/null
[[ "$(grep -c 'reason=idle-never-stable' "$home/mailbox/log.jsonl")" == 2 ]]
if grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"; then exit 1; fi

# Only a fresh, post-badge report from this worker incarnation qualifies.
home="$TMP/pre-attempt-report"
write_fixture "$home" 1 1
jq -c '.session_id="current"' "$home/formation/registry.jsonl" >"$home/row"
mv "$home/row" "$home/formation/registry.jsonl"
observe_pending
mkdir -p "$home/mailbox"
jq -cn '{seq:10,ts:(now|todate),from:"child",session_id:"current",to:"parent",body:"progress"}' \
  >"$home/mailbox/log.jsonl"
sweep_pending >/dev/null
[[ "$(wc -l <"$home/mailbox/log.jsonl")" -eq 1 && ! -s "$MUT" ]]
jq -e '.receipt=="not-attempted" and .effect==""' "$state" >/dev/null
jq -c '(.ts=((now-400)|todate)), (.ts=((now+400)|todate)), (.seq=9),
    (.session_id="old"), del(.session_id), (.from="other")' \
    "$home/mailbox/log.jsonl" >"$home/invalid"
mv "$home/invalid" "$home/mailbox/log.jsonl"
sweep_pending >/dev/null
[[ "$(grep -c 'reason=idle-never-stable' "$home/mailbox/log.jsonl")" == 1 ]]

# Activity and a previous idle notice cannot suppress a more serious failure.
for reason in nonexclusive registry-route-invalid parent-route-unavailable; do
  home="$TMP/busy-$reason"
  write_fixture "$home" 1 1
  observe_pending
  sweep_pending >/dev/null
  change_pane '.pane.seq="10" | .pane.snapshot="Working (31s)"'
  observe_pending
  change_pane '.pane.snapshot="Working (32s)"'
  jq -cn '{seq:11,ts:(now|todate),from:"child",to:"parent",body:"working"}' >>"$home/mailbox/log.jsonl"
  case "$reason" in
    nonexclusive) change_pane '.pane.exclusive="0"' ;;
    registry-route-invalid)
      jq -cn '{id:"child",pane_id:"%99",exclusive_input:true,parent_id:"parent",parent_pane:"%7"}' \
        >>"$home/formation/registry.jsonl" ;;
    parent-route-unavailable) change_pane '.pane.parent_pane="%8"' ;;
  esac
  sweep_pending >/dev/null
  if [[ "$reason" == parent-route-unavailable ]]; then
    grep -Fq 'parent-route-unavailable' "$MUT"
  else
    grep -F "reason=$reason" "$home/mailbox/log.jsonl" | grep -Fq 'inspection required'
  fi
  if grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"; then exit 1; fi
done

# Lead panes are never nudged.
home="$TMP/lead"
write_fixture "$home" 1 1 lead
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
[[ ! -e "$home/state/mail-nudge/pane-42.json" ]]

# A stable Claude screen whose footer still shows a running turn is skipped
# without an attempt, then nudged once the turn has ended (#809).
home="$TMP/busy-turn"
write_fixture "$home" 1 1
change_pane '.pane.cli="claude" | .pane.snapshot="❯ \n  ⏵⏵ bypass permissions on · esc to interrupt"'
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
age_state "$home/state/mail-nudge/pane-42.json"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/busy-turn.out"
grep -Fq 'result=deferred-busy' "$TMP/busy-turn.out"
jq -e '.attempted == false' "$home/state/mail-nudge/pane-42.json" >/dev/null
! grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"
change_pane '.pane.snapshot="❯ [FORMATION-NUDGE from=mail-nudge seq=9] pull\n  ⏵⏵ bypass permissions on"'
age_state "$home/state/mail-nudge/pane-42.json"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
age_state "$home/state/mail-nudge/pane-42.json"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/busy-turn-after.out"
grep -Fq 'result=attempted-unconfirmed' "$TMP/busy-turn-after.out"
[[ "$(grep -c '^paste-buffer ' "$MUT")" -eq 1 ]]

# An approval dialog is never nudged: an Enter would answer it (#809).
home="$TMP/dialog"
write_fixture "$home" 1 1
change_pane '.pane.cli="claude" | .pane.snapshot="Do you want to proceed?\n❯ 1. Yes\n  2. No"'
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
age_state "$home/state/mail-nudge/pane-42.json"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/dialog.out"
grep -Fq 'result=deferred-busy' "$TMP/dialog.out"
! grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"

# First observation, snapshot change, and young idle state do not write keys.
home="$TMP/eligible"
write_fixture "$home" 1 1
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/observe.out"
grep -Fq 'result=would-observe' "$TMP/observe.out"
age_state "$home/state/mail-nudge/pane-42.json"
jq '.pane.snapshot="changed"' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/change.out"
grep -Fq 'snapshot-changed' "$TMP/change.out"
! grep -Eq 'load-buffer|paste-buffer|send-keys' "$MUT"

# Stable + old + conjunctive exclusive path invokes the shared submit once.
age_state "$home/state/mail-nudge/pane-42.json"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/nudge.out"
grep -Fq 'result=attempted-unconfirmed receipt=unconfirmed' "$TMP/nudge.out"
jq -e '.receipt == "attempted-unconfirmed" and .attempted == true' \
  "$home/state/mail-nudge/pane-42.json" >/dev/null
[[ "$(grep -c '^load-buffer ' "$MUT")" -eq 1 ]]
[[ "$(grep -c '^send-keys ' "$MUT")" -eq 2 ]]
before="$(grep -c '^load-buffer ' "$MUT")"
# A legacy v1 record must not rearm an attempt after an upgrade.
state="$home/state/mail-nudge/pane-42.json"
jq 'del(.timer_crc,.idle_notified)' "$state" >"$state.tmp" && mv "$state.tmp" "$state"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
[[ "$(grep -c '^load-buffer ' "$MUT")" -eq "$before" ]]

# No observable effect creates one durable parent alert and never retries child.
state="$home/state/mail-nudge/pane-42.json"
jq '.attempted_at=0' "$state" >"$state.tmp" && mv "$state.tmp" "$state"
# A repaint after injection is deliberately not treated as success evidence.
jq '.pane.snapshot="post-attempt repaint"' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/alert.out"
jq -e '
  .effect == "no-effect"
  and .receipt == "parent-alerted-no-effect"
  and .parent_alerted == true
' "$state" >/dev/null
[[ "$(grep -c 'mail-nudge escalation:' "$home/mailbox/log.jsonl")" -eq 1 ]]
[[ "$(grep -c '^load-buffer ' "$MUT")" -eq "$before" ]]
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
[[ "$(grep -c 'mail-nudge escalation:' "$home/mailbox/log.jsonl")" -eq 1 ]]

# Badge clear removes observation state and emits no second alert.
jq '.pane.seq=""' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
[[ ! -e "$state" ]]
[[ "$(grep -c 'mail-nudge escalation:' "$home/mailbox/log.jsonl")" -eq 1 ]]

# A later pending sequence starts a fresh observation timer.
jq '.pane.seq="10"' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/new-seq.out"
grep -Fq 'seq=10 result=would-observe' "$TMP/new-seq.out"

# A later durable canonical worker row is effect and suppresses parent alert.
home="$TMP/worker-report"
write_fixture "$home" 1 1
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
age_state "$home/state/mail-nudge/pane-42.json"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
report_state="$home/state/mail-nudge/pane-42.json"
jq '.attempted_at=0' "$report_state" >"$report_state.tmp" && mv "$report_state.tmp" "$report_state"
mkdir -p "$home/mailbox"
jq -cn --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  '{seq:100,ts:$ts,from:"child",to:"parent",body:"fixed fixture"}' \
  >"$home/mailbox/log.jsonl"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/report.out"
grep -Fq 'effect=durable-worker-row' "$TMP/report.out"
jq -e '
  .effect == "durable-worker-row"
  and .receipt == "effective"
  and .parent_alerted == false
' "$report_state" >/dev/null
[[ "$(wc -l <"$home/mailbox/log.jsonl")" -eq 1 ]]

# A missing live parent route is visible and never guessed.
home="$TMP/no-parent"
write_fixture "$home" 1 1
jq '.pane.parent_id="" | .pane.parent_pane=""' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
age_state "$home/state/mail-nudge/pane-42.json"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >/dev/null
no_parent_state="$home/state/mail-nudge/pane-42.json"
jq '.attempted_at=0' "$no_parent_state" >"$no_parent_state.tmp"
mv "$no_parent_state.tmp" "$no_parent_state"
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/no-parent.out"
grep -Fq 'parent-route-unavailable' "$TMP/no-parent.out"
grep -Fq '@formation_mail_nudge_alert' "$MUT"
[[ ! -e "$home/mailbox/log.jsonl" ]]

# Dry run neither writes state nor invokes any mutating tmux operation.
home="$TMP/dry"
write_fixture "$home" 1 1
before_tree="$(find "$home" -type f -print0 | sort -z | xargs -0 "${sha256[@]}")"
: >"$MUT"
FORMATION_HOME="$home" "$HELPER" --dry-run --stale 1 --idle 1 --verify 1 >/dev/null
after_tree="$(find "$home" -type f -print0 | sort -z | xargs -0 "${sha256[@]}")"
[[ "$before_tree" == "$after_tree" && ! -s "$MUT" ]]

# A stale pid identity cannot block watch startup or terminate that process.
home="$TMP/pid-reuse"
write_fixture "$home" 1 1 lead
mkdir -p "$home/state/mail-nudge"
jq -n --argjson pid "$$" '{pid:$pid,script:"/unrelated",watch:true}' \
  >"$home/state/mail-nudge/watch.pid.json"
FORMATION_HOME="$home" "$HELPER" --watch --interval 1 --stale 1 --idle 1 --verify 1 >/dev/null 2>&1 &
watcher=$!
sleep 2
kill -TERM "$watcher"
wait "$watcher"
kill -0 "$$"
[[ ! -e "$home/state/mail-nudge/watch.pid.json" ]]

# --quiet drops the routine lines and keeps every line that needs a human.
# Both halves matter: a filter that also swallows escalations is worse than the
# noise it removes, because the reader now trusts a stream that omits the alert.
home="$TMP/quiet"
write_fixture "$home" 1 1
FORMATION_HOME="$home" "$HELPER" --quiet --stale 1 --idle 1 --verify 1 >"$TMP/quiet-observe.out"
[[ ! -s "$TMP/quiet-observe.out" ]]
# State is still written, so suppression is presentation-only.
[[ -e "$home/state/mail-nudge/pane-42.json" ]]
age_state "$home/state/mail-nudge/pane-42.json"
jq '.pane.snapshot="changed"' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
FORMATION_HOME="$home" "$HELPER" --quiet --stale 1 --idle 1 --verify 1 >"$TMP/quiet-change.out"
[[ ! -s "$TMP/quiet-change.out" ]]
# Without --quiet the same two sweeps are what floods a nine-pane fleet.
home="$TMP/loud"
write_fixture "$home" 1 1
FORMATION_HOME="$home" "$HELPER" --stale 1 --idle 1 --verify 1 >"$TMP/loud-observe.out"
grep -Fq 'result=would-observe' "$TMP/loud-observe.out"
# Actionable output survives --quiet: attempt receipt, then the parent alert.
home="$TMP/quiet-actionable"
write_fixture "$home" 1 1
FORMATION_HOME="$home" "$HELPER" --quiet --stale 1 --idle 1 --verify 1 >/dev/null
age_state "$home/state/mail-nudge/pane-42.json"
FORMATION_HOME="$home" "$HELPER" --quiet --stale 1 --idle 1 --verify 1 >"$TMP/quiet-nudge.out"
grep -Fq 'receipt=unconfirmed' "$TMP/quiet-nudge.out"
quiet_state="$home/state/mail-nudge/pane-42.json"
jq '.attempted_at=0' "$quiet_state" >"$quiet_state.tmp" && mv "$quiet_state.tmp" "$quiet_state"
jq '.pane.snapshot="post-attempt repaint"' "$CFG" >"$CFG.tmp" && mv "$CFG.tmp" "$CFG"
FORMATION_HOME="$home" "$HELPER" --quiet --stale 1 --idle 1 --verify 1 >/dev/null
[[ "$(grep -c 'mail-nudge escalation:' "$home/mailbox/log.jsonl")" -eq 1 ]]

# Discovery is additive only: no spawn/install/hook path auto-starts watcher.
scan_rc=0
grep -rE 'formation-mail-nudge[[:space:]]+--watch' \
  "$HERE/../bin/formation" "$HERE/../hooks" "$HERE/../../../scripts" >/dev/null || scan_rc=$?
[[ "$scan_rc" -eq 1 ]]
grep -Fq '@formation_parent_id "$parent_id"' "$HERE/../bin/formation"
grep -Fq '@formation_parent_pane "$parent_pane"' "$HERE/../bin/formation"
grep -Fq 'parent_id:' "$HERE/../bin/formation"

echo "test_mail_nudge: passed"
