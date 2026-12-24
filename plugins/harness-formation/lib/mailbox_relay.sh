#!/usr/bin/env bash
# mailbox_relay.sh — mailbox write → target pane non-destructive signal
#
# mailbox append-only log の欠点 (対象 agent が読まない限り気付かない) を補う relay:
#   - inotifywait で log.jsonl の変更監視
#   - 新 line の "to" field が watch 対象 agent なら該当 tmux pane に signal
#   - signal = @formation_mail_pending + display-message (TUI prompt に keystroke しない)
#   - body inject はしない (#166: draft 連結 / silent miss)。pull が正本。
#
# 使い方 (各 pane の裏で独立 daemon として走らせる):
#
#   # main-5 宛の msg を pane %12 に signal:
#   nohup bash lib/mailbox_relay.sh main-5 %12 > /tmp/relay_main5.log 2>&1 &
#
# 第 1 引数: mailbox 上の agent 名 (msg の "to" field で filter)
# 第 2 引数: tmux pane id (%N)。pane の Formation identity が第 1 引数と一致する時だけ signal (#399)
#
# 依存: inotifywait (apt install inotify-tools) or fallback to polling
# 停止: pkill -f "mailbox_relay.sh.*$AGENT"

set -u

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/mailbox.sh"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/mailbox_delivery.sh" || exit 8

AGENT="${1:?agent name required (msg 'to' field value)}"
PANE="${2:?tmux pane id (%N)}"
# A session or window name has no identity to check, so every row would be skipped.
[[ "$PANE" =~ ^%[0-9]+$ ]] || { echo "mailbox_relay: pane id must be %N, got '$PANE'" >&2; exit 2; }
MAILBOX="${MAILBOX:-$MAILBOX_LOG}"
RELAY_READY_FILE="${FORMATION_RELAY_READY_FILE:-}"
RELAY_PID_FILE="${FORMATION_RELAY_PID_FILE:-}"
RELAY_STARTING_PID_FILE="${FORMATION_RELAY_STARTING_PID_FILE:-}"
POLL_INTERVAL="${FORMATION_RELAY_POLL_INTERVAL:-1}"
LOG_PREFIX="[formation-relay:${AGENT}→$PANE]"

relay_owned_file_cleanup() {
  local file
  for file in "$RELAY_READY_FILE" "$RELAY_PID_FILE" "$RELAY_STARTING_PID_FILE"; do
    [[ -n "$file" && -f "$file" ]] || continue
    [[ "$(cat "$file" 2>/dev/null || true)" == "$$" ]] && rm -f "$file"
  done
}
trap relay_owned_file_cleanup EXIT

relay_publish_pid() {
  local file="$1" tmp
  [[ -n "$file" ]] || return 0
  mkdir -p "$(dirname "$file")" || return
  tmp="${file}.$$"
  printf '%s\n' "$$" > "$tmp" || return
  mv "$tmp" "$file"
}

# Private lifecycle ownership is visible to `formation reap` immediately, but
# senders still ignore this file. The public relay pidfile is published only
# after the mailbox high-water is anchored below.
if ! relay_publish_pid "$RELAY_STARTING_PID_FILE"; then
  echo "$LOG_PREFIX cannot publish starting PID ownership" >&2
  exit 70
fi

registry="$FORMATION_HOME/formation/registry.jsonl"
row=""
if [[ -f "$registry" ]]; then
  row="$(jq -sc --arg id "$AGENT" --arg pane "$PANE" '
    map(select(.id == $id)) |
    if length > 1 or (length == 1 and .[0].pane_id != $pane)
    then error("ambiguous or mismatched tmux route") else .[] end' "$registry")" || exit 8
fi
mailbox_bind_tmux "$row" || exit $?

# A relay can outlive its server. A new process can reuse both socket and pane.
SERVER_PID="${TMUX%,*}"
SERVER_PID="${SERVER_PID##*,}"
relay_server_start() {
  if [[ "$OSTYPE" == darwin* ]]; then
    python3 -I "$SCRIPT_DIR/darwin_process.py" start "$SERVER_PID"
    return
  fi
  # Linux stat fields after the final ')' start at 3 (state). Field 22 is starttime.
  local stat fields
  stat="$(<"/proc/$SERVER_PID/stat")" || return 1
  read -ra fields <<<"${stat##*) }"
  if [[ "${fields[0]:-}" == Z ]]; then
    echo zombie
  else
    echo "${fields[19]:-}"
  fi
}
SERVER_START="$(relay_server_start 2>/dev/null)" || SERVER_START=""
SERVER_CHECK_FAILURES=0
NEXT_IDLE_CHECK=0
relay_check_server() {
  local pid started
  NEXT_IDLE_CHECK=$((SECONDS + 3))
  if ! pid="$(formation_tmux display-message -p '#{pid}' 2>/dev/null)" ||
     [[ ! "$pid" =~ ^[1-9][0-9]*$ || "$pid" == 1 ]]; then
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
      echo "$LOG_PREFIX REFUSED: tmux server exited" >&2
      exit 8
    fi
    # An unreadable start time is not evidence of PID reuse.
    if started="$(relay_server_start 2>/dev/null)" &&
       [[ "$started" == zombie || ( -n "$SERVER_START" && -n "$started" && "$started" != "$SERVER_START" ) ]]; then
      echo "$LOG_PREFIX REFUSED: tmux server exited or PID reused" >&2
      exit 8
    fi
    # Allow two transient misses, then warn once per outage while polling continues.
    SERVER_CHECK_FAILURES=$((SERVER_CHECK_FAILURES + 1))
    if [[ "$SERVER_CHECK_FAILURES" -eq 3 ]]; then
      echo "$LOG_PREFIX WARN: tmux server PID probe failed 3 consecutive times, retrying" >&2
    fi
    return 1
  fi
  SERVER_CHECK_FAILURES=0
  if [[ "$pid" != "$SERVER_PID" ]]; then
    echo "$LOG_PREFIX REFUSED: tmux server changed" >&2
    exit 8
  fi
}

# Track the mailbox sequence high-water, not a physical line offset. Retention
# and recovery may replace/truncate the file; seq remains monotonic in
# log.jsonl.seq and lets a live relay follow the new generation safely.
if [[ ! -f "$MAILBOX" ]]; then
  mkdir -p "$(dirname "$MAILBOX")"
  touch "$MAILBOX"
fi
LAST_SEQ="$(jq -Rsc '[split("\n")[] | fromjson? | .seq? | numbers] | max // 0' "$MAILBOX")"
echo "$LOG_PREFIX start, agent=$AGENT pane=$PANE mailbox=$MAILBOX last_seq=$LAST_SEQ"
if [[ -n "$RELAY_READY_FILE" ]]; then
  relay_publish_pid "$RELAY_READY_FILE" || {
    echo "$LOG_PREFIX cannot publish ready marker" >&2
    exit 70
  }
fi
if ! relay_publish_pid "$RELAY_PID_FILE"; then
  echo "$LOG_PREFIX cannot publish ready relay PID" >&2
  exit 70
fi
if [[ -n "$RELAY_STARTING_PID_FILE" &&
      "$(cat "$RELAY_STARTING_PID_FILE" 2>/dev/null || true)" == "$$" ]]; then
  rm -f "$RELAY_STARTING_PID_FILE"
fi

# Only a spawn-owned relay may notify the verified parent. The observer
# never acts as the worker, types into a pane or opens an ASK.
NEXT_APPROVAL_CHECK=0
unset LAST_APPROVAL
check_approval() {
  local cli="${FORMATION_RELAY_CLI:-}" dir="$FORMATION_HOME/formation"
  local prompt route parent target sid live body seq
  [[ -n "$cli" && "$SECONDS" -ge "$NEXT_APPROVAL_CHECK" ]] || return 0
  NEXT_APPROVAL_CHECK=$((SECONDS + 3))
  prompt="$(mailbox_approval_prompt "$PANE" "$AGENT" "$cli")" || return 0
  # A relay restart during the same dialog must not page the parent twice.
  if [[ -z "${LAST_APPROVAL+x}" ]]; then
    LAST_APPROVAL="$(formation_tmux show-options -pqv -t "$PANE" @formation_approval_notice 2>/dev/null)" ||
      { unset LAST_APPROVAL; return 0; }
  fi
  [[ "$prompt" != "$LAST_APPROVAL" ]] || return 0
  relay_check_server || return 1
  if [[ -z "$prompt" ]]; then
    formation_tmux set-option -pu -t "$PANE" @formation_approval_notice 2>/dev/null || return 0
    LAST_APPROVAL=""
    return 0
  fi
  route="$(jq -ers --arg id "$AGENT" --arg pane "$PANE" --arg cli "$cli" --argjson pid "$$" '
    map(select(.id == $id or .pane_id == $pane)) | select(length == 1) | .[0]
    | select(.id == $id and .pane_id == $pane and .cli == $cli and .relay_pid == $pid)
    | [.parent_id, .parent_pane, .session_id] | @tsv
  ' "$dir/registry.jsonl" 2>/dev/null)" || return 0
  IFS=$'\t' read -r parent target sid <<<"$route"
  [[ "$parent" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ && "$parent" != "$AGENT" &&
     "$target" =~ ^%[0-9]+$ && "$target" != "$PANE" &&
     "$sid" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || return 0
  [[ "$(mailbox_last_report "$AGENT" "$sid")" != '[DONE]'* ]] || return 0
  live="$(formation_tmux display-message -p -t "$PANE" \
    '#{pane_dead}|#{@formation_identity_locked}|#{@formation_cli}|#{@formation_parent_id}|#{@formation_parent_pane}' 2>/dev/null)" || return 0
  [[ "$live" == "0|$AGENT|$cli|$parent|$target" &&
     "$(formation_tmux display-message -p -t "$target" '#{pane_dead}' 2>/dev/null)" == 0 &&
     "$(mailbox_resolve_formation_pane_identity "$target")" == "$parent" ]] || return 0
  body="[APPROVAL] worker=$AGENT pane=$PANE $prompt"
  seq="$(MAILBOX_IDENTITY_NOTE="" mailbox_append formation-relay "$parent" "$body" "$sid")" || return 0
  LAST_APPROVAL="$prompt"
  formation_tmux set-option -p -t "$PANE" @formation_approval_notice "$prompt" 2>/dev/null || true
  mailbox_signal_durable_row "$parent" "$target" "$seq" formation-relay "$dir" || return 0
}

process_new_lines() {
  local current_seq
  check_approval || return 1
  current_seq="$(jq -Rsc '[split("\n")[] | fromjson? | .seq? | numbers] | max // 0' "$MAILBOX")"
  [[ "$current_seq" =~ ^[0-9]+$ ]] || current_seq=0
  if [[ "$current_seq" -lt "$LAST_SEQ" ]]; then
    echo "$LOG_PREFIX sequence generation moved backwards; re-anchor seq=$LAST_SEQ -> 0"
    LAST_SEQ=0
  fi
  if [[ "$current_seq" -le "$LAST_SEQ" ]]; then
    # Detect orphaned relays even on a quiet mailbox, at the approval check cadence.
    [[ "$SECONDS" -lt "$NEXT_IDLE_CHECK" ]] || relay_check_server
    return 1
  fi
  relay_check_server || return 1
  # Bound the read to this snapshot. A later append is handled by the next
  # event instead of being signaled twice.
  jq -Rrc --argjson after "$LAST_SEQ" --argjson through "$current_seq" \
    'fromjson?
     | select(((.seq? | type) == "number")
              and .seq > $after and .seq <= $through)' "$MAILBOX" |
  while IFS= read -r line; do
    [[ -z "$line" ]] && continue
    local to from seq
    to=$(echo "$line" | python3 -c "import json,sys; d=json.loads(sys.stdin.read()); print(d.get('to',''))" 2>/dev/null) || continue
    if [[ "$to" != "$AGENT" ]]; then continue; fi
    from=$(echo "$line" | python3 -c "import json,sys; d=json.loads(sys.stdin.read()); print(d.get('from',''))" 2>/dev/null)
    seq=$(echo "$line" | python3 -c "import json,sys; d=json.loads(sys.stdin.read()); print(d.get('seq',''))" 2>/dev/null)
    echo "$LOG_PREFIX new msg seq=$seq from=$from — signal only (no prompt inject)"
    local signal_rc=0
    mailbox_signal_pane "$PANE" "${seq:-0}" "${from:-unknown}" "$AGENT" || signal_rc=$?
    if [[ "$signal_rc" == 3 ]]; then
      echo "$LOG_PREFIX WARN: pane $PANE no longer carries identity $AGENT; seq=${seq:-0} not signaled, row remains in mailbox" >&2
      continue
    elif [[ "$signal_rc" != 0 ]]; then
      echo "$LOG_PREFIX WARN: msg seq=${seq:-0} remains in mailbox but pane signal failed" >&2
      continue
    fi
    sleep 1  # debounce、連続 msg で burst 防ぐ
  done
  LAST_SEQ=$current_seq
  return 0
}

# inotify 優先、fallback polling
if [[ "${FORMATION_RELAY_FORCE_POLL:-0}" != "1" ]] &&
   command -v inotifywait >/dev/null 2>&1; then
  echo "$LOG_PREFIX mode=inotify"
  while true; do
    # The timeout is a correctness backstop for the tiny startup/re-arm window:
    # even if an append occurs before the one-shot watcher is armed, seq drain
    # observes it within one second instead of waiting for a later write.
    inotifywait -qq -t 1 -e modify -e create -e close_write "$MAILBOX" 2>/dev/null || true
    # inotifywait is one-shot. An append can happen while processing/debouncing
    # the previous batch, when no watcher exists. Drain by seq until stable
    # before arming the next watcher so that event cannot be lost.
    while process_new_lines; do :; done
  done
else
  echo "$LOG_PREFIX mode=polling (inotify-tools not installed, apt install inotify-tools 推奨)"
  while true; do
    sleep "$POLL_INTERVAL"
    while process_new_lines; do :; done
  done
fi
