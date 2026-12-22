#!/bin/bash
# requests.sh - durable semantic ASK state for Formation (#136).
#
# This store is deliberately separate from mailbox transport. A mailbox row
# answers "was a message appended?"; a request event answers "does a parent
# decision remain unresolved?". Each event is a full snapshot so the current
# state can be recovered by taking the last valid event for each request id.

# shellcheck source=/dev/null
source "${BASH_SOURCE[0]%/*}/portable.sh"

FORMATION_HOME="${FORMATION_HOME:-$HOME/.formation}"
FORMATION_REQUEST_DIR="${FORMATION_REQUEST_DIR:-$FORMATION_HOME/requests}"
FORMATION_REQUEST_LOG="${FORMATION_REQUEST_LOG:-$FORMATION_REQUEST_DIR/events.jsonl}"
FORMATION_REQUEST_LOCK="${FORMATION_REQUEST_LOG}.lock"

request_init() {
  mkdir -p "$FORMATION_REQUEST_DIR"
  touch "$FORMATION_REQUEST_LOG" "$FORMATION_REQUEST_LOCK"
}

# Reduce the append-only event log to one validated current snapshot per
# request. All readers and transitions go through this single schema gate so a
# future field change cannot make ASK creation and ACK authorization disagree.
_request_snapshot_unlocked() {
  jq -Rrcs '
    def valid_request_event:
      ((.request_id? | type) == "string")
      and ((.event? | type) == "string")
      and ((.state? | type) == "string")
      and ((.closed? | type) == "boolean")
      and ((.worker_id? | type) == "string")
      and ((.parent_id? | type) == "string")
      and ((.question? | type) == "string")
      and ((.next_state? | type) == "string");
    reduce (split("\n")[] | fromjson? | select(valid_request_event)) as $event
      ({}; .[$event.request_id] = $event)
    | [.[]] | sort_by(.created_at // .ts // "")
  ' "$FORMATION_REQUEST_LOG"
}

request_snapshot() {
  if [[ "${1:-}" == --existing ]]; then
    [[ -f "$FORMATION_REQUEST_LOG" && -f "$FORMATION_REQUEST_LOCK" ]] || return 0
    set -- 10
  else
    request_init
  fi
  (
    if [[ -n "${1:-}" ]]; then
      h_flock -s 204 "$1" || return 1
    else
      h_flock -s 204 || exit 1
    fi
    _request_snapshot_unlocked
  ) 204<"$FORMATION_REQUEST_LOCK"
}

request_current_all() {
  request_snapshot "${1:-}" | jq -c '.[]'
}

request_current_one() {
  local request_id="$1"
  request_current_all "${2:-}" | jq -c --arg id "$request_id" 'select(.request_id == $id)' | tail -n1
}

request_unresolved() {
  local worker_id="${1:-}" parent_id="${2:-}"
  request_current_all | jq -c --arg worker "$worker_id" --arg parent "$parent_id" '
    select(.closed != true and .state == "WAITING_PARENT")
    | select($worker == "" or .worker_id == $worker)
    | select($parent == "" or .parent_id == $parent)
  '
}

request_create() {
  local worker_id="$1" parent_id="$2" question="$3" next_state="${4:-RUNNING}"
  local msg_id="${5:-}"
  if [[ -n "$msg_id" ]]; then
    [[ ! -e "$FORMATION_REQUEST_LOG" || -f "$FORMATION_REQUEST_LOG" ]] || return 1
    request_init || return 1
  else
    request_init
  fi
  (
    local existing request_id ts event
    if [[ -n "$msg_id" ]]; then
      # Only a successful empty lookup authorizes creation, even after ACK.
      set -o pipefail
      h_flock -x 202 10 || return 1
      existing="$(_request_snapshot_unlocked | jq -cse --arg worker "$worker_id" --arg mid "$msg_id" '
        if length == 1 and (.[0] | type == "array") then .[0] else error("invalid request snapshot") end
        | map(select(.worker_id == $worker and .msg_id == $mid))
        | if length == 0 then {} elif length == 1 then .[0]
          else error("duplicate request message id") end
      ')" || return 1
      [[ -n "$existing" ]] || return 1
      [[ "$existing" != '{}' ]] || existing=''
    else
      h_flock -x 202 || exit 1
      # Local retries deduplicate only while the same question is open.
      existing="$(_request_snapshot_unlocked | jq -c \
        --arg worker "$worker_id" --arg parent "$parent_id" \
        --arg question "$question" --arg next "$next_state" '
        map(select(.worker_id == $worker and .parent_id == $parent
                   and .question == $question
                   and .next_state == $next
                   and .closed != true and .state == "WAITING_PARENT"))
        | last // empty
      ')"
    fi
    if [[ -n "$existing" ]]; then
      printf '%s\n' "$existing" | jq -c '{request_id,created:false}'
      return 0
    fi

    request_id="req-$(python3 -c 'import uuid; print(uuid.uuid4().hex)' 2>/dev/null \
      || printf '%s-%s-%s' "$(date +%s%N)" "$$" "$RANDOM")"
    ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    event="$(jq -cn --arg id "$request_id" --arg ts "$ts" \
      --arg worker "$worker_id" --arg parent "$parent_id" \
      --arg question "$question" --arg next "$next_state" --arg mid "$msg_id" \
      '{request_id:$id,event:"ask",state:"WAITING_PARENT",closed:false,
        worker_id:$worker,parent_id:$parent,question:$question,
        next_state:$next,created_at:$ts,updated_at:$ts}
       + (if $mid == "" then {} else {msg_id:$mid} end)')"
    if [[ -n "$msg_id" ]]; then
      _request_append_unlocked "$event" || return 1
    else
      _request_append_unlocked "$event" || exit 1
    fi
    jq -cn --arg id "$request_id" '{request_id:$id,created:true}' || {
      local rc=$?
      [[ -z "$msg_id" ]] || return 75  # The remote event is already durable.
      return "$rc"
    }
  ) 202>"$FORMATION_REQUEST_LOCK"
}

# Every event append goes through here. A torn last line would swallow the next
# event, and an unchecked write would report a transition that never happened.
_request_append_unlocked() {
  [[ -n "$1" ]] && formation_jsonl_end_line "$FORMATION_REQUEST_LOG" &&
    printf '%s\n' "$1" >>"$FORMATION_REQUEST_LOG"
}

# A DONE stays pending here after its mailbox row is read (#274). It shares the
# event log but not the ASK state: request_unresolved, reap and the stall
# watcher select WAITING_PARENT and never see it. Takes the typed mailbox row.
# The id covers the whole row (session, recipient and time included), so
# opening the same row again is a no-op and no other row can share its id.
request_open_done() {
  local row="$1" id
  id="$(jq -er 'select(.kind == "done") | .seq' <<<"$row")" || return 1
  id="done-$id-$(printf '%s' "$row" | cksum | cut -d' ' -f1)" || return 1
  request_init || return 1
  (
    h_flock -x 202 10 || exit 1
    local known ts event
    known="$(_request_snapshot_unlocked | jq --arg id "$id" 'any(.[]; .request_id == $id)')" || exit 1
    [[ "$known" == true ]] && exit 0
    [[ "$known" == false ]] || exit 1
    ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    event="$(jq -c --arg id "$id" --arg ts "$ts" \
      '{request_id:$id,event:"done",state:"DONE_UNACKED",closed:false,
        worker_id:.from,parent_id:.to,session_id:(.session_id // ""),
        question:.body[0:200],next_state:"DONE",mailbox_seq:.seq,
        created_at:$ts,updated_at:$ts}' <<<"$row")" || exit 1
    _request_append_unlocked "$event"
  ) 202>"$FORMATION_REQUEST_LOCK"
}

request_unacked_done() {
  request_current_all --existing | jq -c --arg parent "${1:-}" --arg worker "${2:-}" '
    select(.closed != true and .state == "DONE_UNACKED")
    | select($parent == "" or .parent_id == $parent)
    | select($worker == "" or .worker_id == $worker)
  '
}

request_transition() {
  local request_id="$1" action="$2" actor="$3" summary="$4"
  request_init
  (
    h_flock -x 202 || exit 1
    local current ts state event
    current="$(_request_snapshot_unlocked | jq -c --arg id "$request_id" '
      map(select(.request_id == $id)) | last // empty
    ')"
    [[ -n "$current" ]] || {
      echo "no such request: $request_id" >&2
      return 2
    }
    if [[ "$(printf '%s\n' "$current" | jq -r '.closed // false')" == "true" ]]; then
      # A repeated ACK/resolve is a safe no-op. Do not send another mailbox row.
      printf '%s\n' "$current" | jq -c '. + {_transitioned:false}'
      return 0
    fi
    state="RUNNING"
    if [[ "$action" == "resolve" || "$action" == "ack-done" ]]; then
      state="$(printf '%s\n' "$current" | jq -r '.next_state // "RUNNING"')"
    fi
    ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    event="$(printf '%s\n' "$current" | jq -c \
      --arg action "$action" --arg actor "$actor" --arg summary "$summary" \
      --arg state "$state" --arg ts "$ts" '
        .event=$action | .actor=$actor | .summary=$summary | .state=$state
        | .closed=true | .updated_at=$ts
      ')"
    _request_append_unlocked "$event" || {
      echo "request $request_id not changed: cannot write $FORMATION_REQUEST_LOG" >&2
      exit 1
    }
    printf '%s\n' "$event" | jq -c '. + {_transitioned:true}'
  ) 202>"$FORMATION_REQUEST_LOCK"
}
