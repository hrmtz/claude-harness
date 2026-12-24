#!/usr/bin/env bash
# Approval prompts are rendered by inert fixture panes on a private server.
set -euo pipefail
trap 'echo "FAIL: test_worker_approval line $LINENO" >&2' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
FIXTURE="$(mktemp -d)"
source "$HERE/shell_fixture.sh" "$FIXTURE"
unset FORMATION_MAILBOX FORMATION_REQUEST_DIR FORMATION_REQUEST_LOG \
  FORMATION_SESSION_ID MAILBOX MAILBOX_IDENTITY_NOTE
export FORMATION_HOME="$FIXTURE/home" FORMATION_TEST_FIXTURE=1
export FORMATION_RELAY_LOG_DIR="$FIXTURE" FORMATION_RELAY_POLL_INTERVAL=0.1
SOCK="$FIXTURE/sock"
cleanup() {
  local pid
  for file in "$FORMATION_HOME"/formation/*.relay_pid; do
    [[ -s "$file" ]] || continue
    pid="$(cat "$file")"
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  done
  tmux -S "$SOCK" kill-server 2>/dev/null || true
  rm -r "$FIXTURE"
}
trap cleanup EXIT
tmux -S "$SOCK" -f /dev/null new-session -d -s approval -x 120 -y 32 'sleep 180'
export TMUX="$(tmux -S "$SOCK" display-message -p '#{socket_path},#{pid},0')"
parent="$(tmux display-message -p '#{pane_id}')"
tmux set-option -p -t "$parent" @formation_identity_locked lead
source "$HERE/../bin/formation"

declare -A panes
for cli in codex claude kimi; do
  pane="$(tmux new-window -d -P -F '#{pane_id}' 'sleep 180')"
  panes[$cli]="$pane"
  tmux set-option -p -t "$pane" @formation_identity_locked "worker-$cli"
  tmux set-option -p -t "$pane" @formation_cli "$cli"
  tmux set-option -p -t "$pane" @formation_parent_id lead
  tmux set-option -p -t "$pane" @formation_parent_pane "$parent"
  registry_add "worker-$cli" "$pane" fixture brief "sid-$cli" "$cli" task goal 0 lead "$parent"
  mailbox_append "worker-$cli" lead 'stale report' "sid-$cli" >/dev/null
done

render() {
  local pane="${panes[$1]}" marker="render-$RANDOM-$RANDOM"
  shift
  printf '%s\n' "$marker" "$@" >"$FIXTURE/screen"
  tmux respawn-pane -k -t "$pane" "cat '$FIXTURE/screen'; exec sleep 180"
  for _ in {1..60}; do
    if tmux capture-pane -pt "$pane" | grep -Fq "$marker"; then return 0; fi
    sleep 0.05
  done
  return 1
}
alerts() { jq -s '[.[] | select(.from == "formation-relay")] | length' "$MAILBOX_LOG"; }
wait_count() {
  for _ in {1..100}; do
    [[ "$(alerts)" == "$1" ]] && return 0
    sleep 0.1
  done
  echo "expected $1 alerts, got $(alerts)" >&2
  return 1
}

mailbox_append worker-codex lead '[DONE] previous session' old-sid >/dev/null
mailbox_append worker-codex lead '[DONE] legacy session' >/dev/null
[[ "$(tail -1 "$MAILBOX_LOG" | jq .session_id)" == null ]]
[[ "$(mailbox_last_report worker-codex '')" == '[DONE] legacy session' ]]
[[ "$(mailbox_last_report worker-codex sid-codex)" == 'stale report' ]]
private="$(printf '%s_%040d' ghp "$RANDOM")"
render codex 'Folder access' 'enter continue · esc back'
[[ "$(mailbox_approval_prompt "${panes[codex]}" worker-codex codex)" == class=codex-folder* ]]
render codex 'Would you like to run the following command?' '› 1. Yes, proceed'
[[ "$(mailbox_approval_prompt "${panes[codex]}" worker-codex codex)" == class=codex-command* ]]
render kimi 'Approve this action? (Y/n)' '❯ Approve once'
[[ "$(mailbox_approval_prompt "${panes[kimi]}" worker-kimi kimi)" == class=kimi-confirm* ]]
render codex 'Folder access' "Trust this folder?" "$private" 'enter continue · esc back'
render claude 'This command requires approval' "private-command $private" '1. Yes' '2. No'
render kimi 'Confirm execution? [y/N]'
status="$(cmd_status)"
for kind in codex-folder claude-tool kimi-confirm; do
  [[ "$status" == *"[APPROVAL] class=$kind "* ]] || { echo "missing $kind status" >&2; exit 1; }
done
[[ "$status" != *"$private"* && "$status" != *"private-command"* && "$(alerts)" == 0 ]]

pane="${panes[codex]}"
start_mailbox_relay worker-codex "$pane" fixture codex >/dev/null
wait_count 1
for _ in {1..60}; do
  [[ -n "$(tmux show-options -pqv -t "$parent" @formation_mail_pending)" ]] && break
  sleep 0.05
done
pid="$(cat "$FORMATION_DIR/worker-codex.relay_pid")"
if command -v setsid >/dev/null; then
  # A Codex tool shell tears down its process group when spawn returns.
  [[ "$(ps -p "$pid" -o sid= | tr -d ' ')" == "$pid" ]]
fi
kill "$pid"
wait "$pid" || true
# Simulate a host without setsid. The original nohup path must stay usable.
command() {
  [[ "$*" != "-v setsid" ]] || return 1
  builtin command "$@"
}
start_mailbox_relay worker-codex "$pane" fixture codex >/dev/null
unset -f command
pid="$(cat "$FORMATION_DIR/worker-codex.relay_pid")"
[[ "$(ps -p "$pid" -o sid=)" == "$(ps -p "$$" -o sid=)" ]]
sleep 5
[[ "$(alerts)" == 1 ]]
jq -se --arg pane "$pane" '
  last | .from == "formation-relay" and .to == "lead" and
  .body == ("[APPROVAL] worker=worker-codex pane=" + $pane + " class=codex-folder action=Review folder trust")
' "$MAILBOX_LOG" >/dev/null
[[ "$(tmux show-options -pqv -t "$parent" @formation_mail_pending)" == "$(tail -1 "$MAILBOX_LOG" | jq .seq)" ]]

render codex "Allow GitHub to access $private?" '1. Allow once' '2. Cancel'
wait_count 2
[[ "$(cmd_status)" == *'[APPROVAL] class=codex-app '* ]]
render codex 'Allow GitHub to access files?' '› Explain this change' '? for shortcuts'
render claude 'This command requires approval' '❯ ' '? for shortcuts'
tmux set-option -p -t "${panes[kimi]}" @formation_status '✅ finished'
status="$(cmd_status)"
[[ "$status" != *'[APPROVAL]'* && "$status" == *'stale report'* ]]
sleep 5
tmux set-option -p -t "$pane" @formation_parent_id other
render codex 'Allow GitHub to read a repository?'
sleep 5
[[ "$(alerts)" == 2 ]]
tmux set-option -p -t "$parent" @formation_identity_locked different
tmux set-option -p -t "$pane" @formation_parent_id lead
sleep 5
[[ "$(alerts)" == 2 ]]
tmux set-option -p -t "$parent" @formation_identity_locked lead
wait_count 3
mailbox_append worker-codex lead $'[DONE] finished\nlast line' sid-codex >/dev/null
render codex 'Would you like to run the following command?' '› 1. Yes, proceed'
render claude 'This command requires approval' '❯ Yes' 'No'
tmux set-option -p -t "${panes[kimi]}" @formation_status running
start_mailbox_relay worker-claude "${panes[claude]}" fixture claude >/dev/null
start_mailbox_relay worker-kimi "${panes[kimi]}" fixture kimi >/dev/null
wait_count 5
sleep 4
[[ "$(alerts)" == 5 && "$(cmd_status)" == *'[DONE] finished'* ]]
jq -se '[.[] | select(.from == "formation-relay") | .body] |
  any(.[]; contains("class=claude-tool")) and any(.[]; contains("class=kimi-confirm")) and
  all(.[]; contains("class=codex-command") | not)' "$MAILBOX_LOG" >/dev/null
[[ ! -s "$FORMATION_REQUEST_LOG" ]]
if grep -Fq "$private" "$MAILBOX_LOG" "$FIXTURE"/formation_relay_*.log; then
  echo "prompt content escaped" >&2
  exit 1
fi
echo 'PASS: test_worker_approval'
