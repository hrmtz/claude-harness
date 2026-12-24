#!/usr/bin/env bash
# #739: the Codex model-switch dialog shown after a content-filter hold pages
# the parent once per occurrence and never types into the worker pane.
# Inert fixture panes on a private tmux server; the dialog text is a fixture.
set -euo pipefail
trap 'echo "FAIL: test_codex_model_switch_dialog line $LINENO" >&2' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
FIXTURE="$(mktemp -d)"
source "$HERE/shell_fixture.sh" "$FIXTURE"
unset FORMATION_MAILBOX FORMATION_REQUEST_DIR FORMATION_REQUEST_LOG \
  FORMATION_SESSION_ID MAILBOX MAILBOX_IDENTITY_NOTE
export FORMATION_HOME="$FIXTURE/home" FORMATION_TEST_FIXTURE=1
export FORMATION_RELAY_LOG_DIR="$FIXTURE" FORMATION_RELAY_POLL_INTERVAL=0.1
SOCK="$FIXTURE/sock"
KEYS="$FIXTURE/keys"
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
tmux -S "$SOCK" -f /dev/null new-session -d -s dialog -x 120 -y 32 'sleep 300'
export TMUX="$(tmux -S "$SOCK" display-message -p '#{socket_path},#{pid},0')"
parent="$(tmux display-message -p '#{pane_id}')"
tmux set-option -p -t "$parent" @formation_identity_locked lead
source "$HERE/../bin/formation"

pane="$(tmux new-window -d -P -F '#{pane_id}' 'sleep 300')"
tmux set-option -p -t "$pane" @formation_identity_locked worker-codex
tmux set-option -p -t "$pane" @formation_cli codex
tmux set-option -p -t "$pane" @formation_parent_id lead
tmux set-option -p -t "$pane" @formation_parent_pane "$parent"
registry_add worker-codex "$pane" fixture brief sid-codex codex task goal 0 lead "$parent"
mailbox_append worker-codex lead 'working' sid-codex >/dev/null
: >"$KEYS"

# The pane draws the screen, then records every byte typed into it (raw tty).
render() {
  local marker="render-$RANDOM-$RANDOM"
  printf '%s\n' "$marker" "$@" >"$FIXTURE/screen"
  tmux respawn-pane -k -t "$pane" "cat '$FIXTURE/screen'; stty raw -echo; exec cat >>'$KEYS'"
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
dialog() {
  render 'This content can'"'"'t be shown' '' 'Turn on Daybreak for this chat?' \
    '› 1. Switch to GPT-6-Sol and enable Daybreak' '  2. Not now' '' 'Press enter to confirm or esc to go back'
}
idle_prompt() { render '• Done.' '' '› Ask Codex to do anything' '' '  ? for shortcuts'; }
# Ordinary output that mentions both phrases, then the normal prompt footer.
ordinary() {
  render '• The log line "This content can'"'"'t be shown" comes from the UI.' \
    'Turn on Daybreak for this chat?' '• That question is quoted from the issue.' \
    '' '› Ask Codex to do anything' '' '  ? for shortcuts'
}
expected="[APPROVAL] worker=worker-codex pane=$pane class=codex-model-switch action=Content-filter model-switch dialog; choose in the pane (switching models is an owner decision)"

# Detector alone: positive and negative controls.
dialog
[[ "$(mailbox_approval_prompt "$pane" worker-codex codex)" == class=codex-model-switch* ]]
ordinary
[[ -z "$(mailbox_approval_prompt "$pane" worker-codex codex)" ]]
# The question quoted as the last visible output, with no footer: no option line, no match.
render '• Codex asks: "Turn on logging for this chat?"' 'Turn on logging for this chat?'
[[ -z "$(mailbox_approval_prompt "$pane" worker-codex codex)" ]]

idle_prompt
start_mailbox_relay worker-codex "$pane" fixture codex >/dev/null

occurrences=3 negatives=0
for i in $(seq 1 "$occurrences"); do
  dialog
  wait_count "$i"
  sleep 4  # longer than the relay's 3 s check cadence: a held dialog must not page again
  [[ "$(alerts)" == "$i" ]]
  jq -se --arg body "$expected" 'last | .from == "formation-relay" and .to == "lead" and .body == $body' \
    "$MAILBOX_LOG" >/dev/null
  [[ "$(tmux show-options -pqv -t "$parent" @formation_mail_pending)" == "$(tail -1 "$MAILBOX_LOG" | jq .seq)" ]]
  idle_prompt
  sleep 4
  [[ "$(alerts)" == "$i" ]]
  ordinary
  negatives=$((negatives + 1))
  sleep 4
  [[ "$(alerts)" == "$i" ]]
done
echo "notices: $(alerts)/$occurrences occurrences; ordinary panes with the phrases: 0/$negatives notices"

[[ ! -s "$KEYS" ]] || { echo "keystrokes reached the worker pane" >&2; exit 1; }
echo "keystrokes into worker pane: 0 bytes over $occurrences dialogs"
# Positive control for the keystroke spy itself.
tmux send-keys -t "$pane" x
for _ in {1..40}; do [[ -s "$KEYS" ]] && break; sleep 0.05; done
[[ "$(cat "$KEYS")" == x ]]
[[ ! -s "$FORMATION_REQUEST_LOG" ]]
echo 'PASS: test_codex_model_switch_dialog'
