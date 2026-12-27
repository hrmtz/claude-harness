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

# One reader owns the byte cursor and anchors the seq before we publish readiness.
if [[ ! -f "$MAILBOX" ]]; then
  mkdir -p "$(dirname "$MAILBOX")"
  touch "$MAILBOX"
fi
exec 9< <(exec python3 -I "$SCRIPT_DIR/mailbox_watch.py" "$MAILBOX" "$AGENT" "$POLL_INTERVAL")
if ! read -r LAST_SEQ mode <&9; then
  echo "$LOG_PREFIX cannot anchor mailbox" >&2
  exit 70
fi
echo "$LOG_PREFIX start, agent=$AGENT pane=$PANE mailbox=$MAILBOX last_seq=$LAST_SEQ"
echo "$LOG_PREFIX mode=$mode"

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

# kill -0 stays true for a zombie, so distinguish with ps and then wait.
relay_codex_reaped() {
  local stat
  stat="$(/bin/ps -p "$1" -o stat= 2>/dev/null | tr -d '[:space:]' || true)"
  if [[ -n "$stat" && "$stat" != Z* ]]; then
    return 1
  fi
  wait "$1" 2>/dev/null || true
  return 0
}

relay_codex_launcher() {
  local safe="${CODEX_CACHE_SAFE_BIN:-}"
  if [[ -z "$safe" ]]; then
    safe="$(command -v codex-cache-safe 2>/dev/null || true)"
  fi
  if [[ -z "$safe" && -x "$SCRIPT_DIR/../../harness-core/bin/codex-cache-safe" ]]; then
    safe="$SCRIPT_DIR/../../harness-core/bin/codex-cache-safe"
  fi
  if [[ -n "$safe" && -x "$safe" ]]; then
    printf '%s\n' "$safe"
  fi
}

# Byte size. Idle heartbeats use this instead of python or jq. GNU and BSD
# flags differ; OSTYPE is a bash builtin, so the branch itself starts nothing.
relay_bytes() {
  local n
  if [[ "${OSTYPE:-}" == darwin* ]]; then
    n="$(stat -f %z "$1" 2>/dev/null)" || return 1
  else
    n="$(stat -c %s -- "$1" 2>/dev/null)" || return 1
  fi
  [[ "$n" =~ ^[0-9]+$ ]] || return 1
  printf '%s\n' "$n"
}

# Last line only, and only the two shapes Codex and the tests write.
# A miss starts nothing; a false hit starts one turn-end, which no-ops.
relay_codex_completed() {
  local line
  line="$(tail -n 1 "$1" 2>/dev/null || true)"
  [[ "$line" == *'"type":"event_msg"'* || "$line" == *'"type": "event_msg"'* ]] || return 1
  [[ "$line" == *'"type":"task_complete"'* || "$line" == *'"type": "task_complete"'* ]] || return 1
}

# One lookup per thread-index size. An unchanged database starts no python.
# A failed read waits 60 shell seconds, measured with SECONDS, whether or
# not the file size changes. An empty success (no thread yet) still sticks
# until the database grows.
relay_codex_bind() {
  local db bytes path rc
  RELAY_CODEX_ROLLOUT=""
  db="${CODEX_HOME:-$HOME/.codex}/state_5.sqlite"
  [[ -f "$db" ]] || return 1
  if [[ "$RELAY_CODEX_DB_FAIL_SEC" -ge 0 &&
        "$SECONDS" -lt $((RELAY_CODEX_DB_FAIL_SEC + 60)) ]]; then
    return 1
  fi
  bytes="$(relay_bytes "$db")" || return 1
  if [[ "$RELAY_CODEX_DB_FAIL_SEC" -lt 0 && "$bytes" == "$RELAY_CODEX_DB_BYTES" ]]; then
    return 1
  fi
  path="$(python3 -IB "$SCRIPT_DIR/codex_gate.py" rollout-path "$AGENT" "$FORMATION_HOME" </dev/null 2>/dev/null)"
  rc=$?
  if [[ "$rc" != 0 ]]; then
    RELAY_CODEX_DB_FAIL_SEC="$SECONDS"
    return 1
  fi
  RELAY_CODEX_DB_FAIL_SEC=-1
  RELAY_CODEX_DB_BYTES="$bytes"
  [[ "$path" == /* && -f "$path" ]] || return 1
  RELAY_CODEX_ROLLOUT="$path"
}

relay_codex_prepare() {
  RELAY_CODEX_PID=""
  RELAY_CODEX_SEEN=""
  RELAY_CODEX_ROLLOUT=""
  RELAY_CODEX_DB_BYTES=""
  RELAY_CODEX_DB_FAIL_SEC=-1
  RELAY_CODEX_LAUNCHER="$(relay_codex_launcher || true)"
  RELAY_CODEX_CLI="${FORMATION_RELAY_CLI:-}"
  if [[ -z "$RELAY_CODEX_CLI" ]]; then
    # The registry row was already read above. Do not jq again.
    if [[ "$row" == *'"cli":"codex"'* || "$row" == *'"cli": "codex"'* ]]; then
      RELAY_CODEX_CLI=codex
    else
      RELAY_CODEX_CLI=other
    fi
  fi
  [[ "$RELAY_CODEX_CLI" == codex && -n "$RELAY_CODEX_LAUNCHER" && -x "$RELAY_CODEX_LAUNCHER" ]] || return 0
  relay_codex_bind || true
  [[ -n "$RELAY_CODEX_ROLLOUT" ]] || return 0
  # Baseline the file that already exists. A later size change is a new tail.
  RELAY_CODEX_SEEN="$(relay_bytes "$RELAY_CODEX_ROLLOUT" || true)"
}

# Start one #949 wake check when the rollout grows. The same size returns
# before python, jq, and ps. Nothing is typed. A refused wake waits for the
# next size change, which is the next completion the checker can see.
relay_codex_turn_end() {
  [[ -s "$FORMATION_HOME/orders/events.jsonl" ]] || return 0
  [[ "$RELAY_CODEX_CLI" == codex ]] || return 0
  [[ -n "$RELAY_CODEX_LAUNCHER" && -x "$RELAY_CODEX_LAUNCHER" ]] || return 0
  if [[ -z "$RELAY_CODEX_ROLLOUT" || ! -f "$RELAY_CODEX_ROLLOUT" ]]; then
    relay_codex_bind || return 0
  fi
  local size
  size="$(relay_bytes "$RELAY_CODEX_ROLLOUT")" || return 0
  [[ "$size" != "$RELAY_CODEX_SEEN" ]] || return 0
  if [[ -n "$RELAY_CODEX_PID" ]]; then
    if ! relay_codex_reaped "$RELAY_CODEX_PID"; then
      # Leave SEEN behind so this growth is still visible after the child exits.
      return 0
    fi
    RELAY_CODEX_PID=""
  fi
  RELAY_CODEX_SEEN="$size"
  relay_codex_completed "$RELAY_CODEX_ROLLOUT" || return 0
  python3 -IB "$SCRIPT_DIR/codex_gate.py" turn-end "$AGENT" "$FORMATION_HOME" \
    "$RELAY_CODEX_LAUNCHER" </dev/null &
  RELAY_CODEX_PID=$!
  return 0
}

# Cache the Codex rollout once, before heartbeats and before the public
# pidfile. Callers that wait on the pidfile must not race the baseline.
# An unchanged file must not start python or jq on the polls below.
relay_codex_prepare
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

# A blank line is a heartbeat. Keep each notification pending through a
# transient PID probe failure, even when no more mailbox writes arrive.
while IFS=$'\t' read -r seq from <&9; do
  relay_codex_turn_end
  check_approval
  if [[ -z "$seq" ]]; then
    [[ "$SECONDS" -lt "$NEXT_IDLE_CHECK" ]] || relay_check_server
    continue
  fi
  until relay_check_server; do sleep "$POLL_INTERVAL"; done
  echo "$LOG_PREFIX new msg seq=$seq from=$from — signal only (no prompt inject)"
  signal_rc=0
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
echo "$LOG_PREFIX mailbox reader exited" >&2
exit 70
