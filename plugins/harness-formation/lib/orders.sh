#!/bin/bash
# Local orders (#891). Lock order: route, registry, orders, mailbox.
FORMATION_ORDER_DIR="$FORMATION_HOME/orders"
FORMATION_ORDER_LOG="$FORMATION_ORDER_DIR/events.jsonl"
FORMATION_ORDER_LOCK="$FORMATION_ORDER_LOG.lock"

_order_store() {
  local FORMATION_REQUEST_DIR="$FORMATION_ORDER_DIR" FORMATION_REQUEST_LOG="$FORMATION_ORDER_LOG"
  local FORMATION_REQUEST_LOCK="$FORMATION_ORDER_LOCK"
  "$@"
}

_order_query() {
  _order_store _request_snapshot_unlocked |
    FORMATION_HOME="$FORMATION_HOME" python3 -IB "$LIB_DIR/orders.py" "$FORMATION_HOME" "$@"
}

cmd_own() {
  case "$#:${1:-}" in
    3:add)
      mailbox_require_identity || return $?
      local actor
      actor="$(self_id)" || return $?
      FORMATION_HOME="$FORMATION_HOME" python3 -IB "$LIB_DIR/own.py" add "$actor" "$2" "$3" ;;
    2:show|1:export) FORMATION_HOME="$FORMATION_HOME" python3 -IB "$LIB_DIR/own.py" "$@" ;;
    *) echo "usage: formation own add <session> <row-uuid> | own show own-N | own export" >&2; return 2 ;;
  esac
}

# Registration holds registry.lock exclusively until the new row is durable.
order_check_inherited_work() {
  [[ -e "$FORMATION_ORDER_LOG" || -L "$FORMATION_ORDER_LOG" ]] || return 0
  [[ -f "$FORMATION_ORDER_LOG" && ! -L "$FORMATION_ORDER_LOG" ]] || return 2
  (
    h_flock -s 207 10 && _order_query inherit "$1"
  ) 207>>"$FORMATION_ORDER_LOCK"
}

_order_bell() {
  local actor="$1" peer="$2" key="$3" action="$4" receipt
  receipt="$(mailbox_append "$actor" "$peer" "[ORDER $key]" "" 0 "formation-$key-${action/pull/order}" order)" || {
    echo "formation: $key recorded, doorbell failed; repeat the command to repair it" >&2
    return 1
  }
  [[ "$receipt" == *" 1" || "$action" == pull ]] && return 0
  signal_registered_recipient "$peer" "" "${receipt%% *}" "$actor" "$peer" >&2 || return $?
  nudges+=("$peer ${receipt%% *} $key")
}

_order_nudge() {
  local peer="$1" seq="$2" action="$3" key="$4" row pane live TMUX="${TMUX:-}"
  row="$(registry_get "$peer")" || return 4
  pane="$(jq -r 'select(.cli == "codex" or .exclusive_input == true) | .pane_id // empty' <<<"$row")" || return 4
  [[ "$pane" =~ ^%[0-9]+$ ]] || return 0
  if jq -e '.cli == "codex"' <<<"$row" >/dev/null; then
    # Only a parent's order can wake a shared worker. Never fall back to typing.
    jq -e --arg from "$MAILBOX_CALLER_WORKER" --arg action "$action" '
      .session_id and .briefing and .briefing != "" and .tmux_socket and .tmux_server_pid and
      (.exclusive_input == true or (.parent_id == $from and $action != "object"))' \
      <<<"$row" >/dev/null || return 0
    codex_wakes+=("$peer $pane $seq $key $row")
    return 0
  fi
  mailbox_bind_tmux "$row" || return 4
  # A relay-owned signal does not itself prove the current pane owner.
  live="$(formation_tmux display-message -p -t "$pane" \
    '#{pane_dead}|#{@formation_identity_locked}|#{@formation_exclusive_input}|#{@formation_cli}')" || return 4
  [[ "$live" == "0|$peer|1|"* && "$live" != *"|codex" ]] || return 0
  mailbox_inject_nudge "$pane" "$seq" "$MAILBOX_CALLER_WORKER" 1
}

_order_codex_wake() {
  local peer pane seq key row marker result TMUX="${TMUX:-}"
  local FORMATION_NUDGE_CLI=codex FORMATION_INJECT_IDLE_WAIT_S=0
  read -r peer pane seq key row <<<"$1"
  mailbox_bind_tmux "$row" || return 4
  _wait_pane_idle "$pane" || return 0
  codex_cache_launcher || return 4
  marker="$(_nudge_marker "$MAILBOX_CALLER_WORKER" "$seq")" || return 4
  result="$(python3 -IB "$LIB_DIR/codex_gate.py" wake "$CODEX_LAUNCH_BIN" \
    "$marker $FORMATION_WAKE_NUDGE" "$REGISTRY" "$MAILBOX_LOG" "$seq" "$key" <<<"$row")" || {
    echo "WARN (exit 4): order durable, Codex wake unconfirmed for $peer; do not resend." >&2
    return 4
  }
  echo "order-wake=$result pane=$pane receipt=unconfirmed"
}

_order_apply() {
  local action="$1" actor="$2" plan key peer bell status event rc=0
  plan="$(_order_query "$@")" || return $?
  [[ -n "$plan" ]] || return 0
  while IFS=$'\t' read -r key peer bell status event; do
    formation_route_ready "$actor" "$peer" || return $?
  done <<<"$plan"
  while IFS=$'\t' read -r key peer bell status event; do
    if [[ "$bell" == refuse ]]; then
      echo "formation: REFUSED: $peer: $status" >&2
      rc=6
      continue
    fi
    if [[ "$event" != null ]]; then
      _order_store _request_append_unlocked "$event" || {
        echo "formation: cannot record $action for $key" >&2
        return 1
      }
    fi
    [[ "$bell" == reap ]] && continue
    printf '%s %s %s\n' "$key" "$peer" "$status" || return 1
    if [[ "$bell" != silent ]]; then
      _order_bell "$actor" "$peer" "$key" "$bell" || {
        [[ $? == 4 ]] || return 1
        if [[ "$rc" == 0 ]]; then rc=4; fi
      }
    fi
  done <<<"$plan"
  return "$rc"
}

# A remote parent's child can lead locally, but only local workers can answer.
order_require_caller() {
  local state
  case "$MAILBOX_CALLER_CONTEXT:$1" in
    worker:*) return 0 ;;
    pane:order|pane:stop|pane:cancel|pane:orders)
      if state="$(remote_caller_state)" && [[ ! -e "$state/exited" && ! -e "$state/expired" ]]; then
        return 0
      fi ;;
  esac
  _mailbox_refuse_identity "orders require a registered local pane or a verified remote lead"
}

_order_command() (
  local action="$1"; shift
  local -a nudges=() codex_wakes=() tactic=()
  # Keep the validated stance out of the guard's input.
  case "$action" in order|stop|cancel) tactic=("$1"); shift ;; esac
  local nudge rc=0
  h_flock -s 202 10 || exit 75
  mailbox_require_identity || exit $?
  order_require_caller "$action" || exit 8
  if (set +o pipefail; is_credential_like "$*"); then
    refuse_credential "$action" "$MAILBOX_CALLER_WORKER" "order refused"
    exit 3
  fi
  if [[ -L "$FORMATION_ORDER_LOG" || ( -e "$FORMATION_ORDER_LOG" && ! -f "$FORMATION_ORDER_LOG" ) ]]; then
    echo "formation: expected a regular order log" >&2
    exit 1
  fi
  umask 077
  _order_store request_init || exit 1
  {
    h_flock -x 207 10 || exit 75
    _order_apply "$action" "$MAILBOX_CALLER_WORKER" ${tactic[@]+"${tactic[@]}"} "$@" || rc=$?
  } 207>>"$FORMATION_ORDER_LOCK"
  # The idle check can take seconds. Let recipients read and answer in the meantime.
  for nudge in ${nudges[@]+"${nudges[@]}"}; do
    local peer seq key
    read -r peer seq key <<<"$nudge"
    _order_nudge "$peer" "$seq" "$action" "$key" >&2 || { [[ "$rc" != 0 ]] || rc=4; }
  done
  # The Codex launcher can wait on a cache rebuild. Recheck the registration after it is ready.
  if (( ${#codex_wakes[@]} )); then
    h_flock -u 202 || exit 4
    for nudge in "${codex_wakes[@]}"; do
      _order_codex_wake "$nudge" >&2 || { [[ "$rc" != 0 ]] || rc=4; }
    done
  fi
  exit "$rc"
) 202>>"$REGISTRY_LOCK"

# Host 1 ingest, for a remote recipient its token proved. The caller holds the route lock.
order_remote_answer() (
  local -a nudges=()
  h_flock -s 202 10 || exit 75
  [[ -f "$FORMATION_ORDER_LOG" && ! -L "$FORMATION_ORDER_LOG" ]] || {
    echo "formation: REFUSED: no such order" >&2
    exit 2
  }
  exec 207>>"$FORMATION_ORDER_LOCK" || exit 1
  h_flock -x 207 10 || exit 75
  _order_apply "$@"
) 202>>"$REGISTRY_LOCK"

# cmd_reap keeps both descriptors until the registry row is removed.
order_reap() {
  [[ -e "$FORMATION_ORDER_LOG" || -L "$FORMATION_ORDER_LOG" ]] || return 0
  [[ -f "$FORMATION_ORDER_LOG" && ! -L "$FORMATION_ORDER_LOG" ]] || return 1
  exec 207>>"$FORMATION_ORDER_LOCK" || return 1
  h_flock -x 207 10 || return 75
  _order_apply reap "$1" "$2"
}

order_view() (
  # A busy ledger must leave time for the mail checks in hooks and observers.
  local wait=10
  case "$1" in SessionStart|Stop|alerts|lead-alerts|status) wait=1 ;; esac
  h_flock -s 202 "$wait" || exit 75
  if [[ ! -e "$FORMATION_ORDER_LOG" && ! -L "$FORMATION_ORDER_LOG" ]]; then
    case "$1" in
      inbox|history|remote) exit 10 ;;
      done|SessionStart|Stop|alerts|lead-alerts|status) exit 0 ;;
    esac
    echo "(empty)"
    exit 0
  fi
  [[ -f "$FORMATION_ORDER_LOG" && ! -L "$FORMATION_ORDER_LOG" ]] || exit 1
  local mode=-s
  [[ "$1" != inbox ]] || mode=-x
  {
    h_flock "$mode" 207 "$wait" || exit 75
    _order_query "$@"
  } 207>>"$FORMATION_ORDER_LOCK"
) 202>>"$REGISTRY_LOCK"

# Like mail, only inbox consumes replies. A follower remembers its own notices.
order_watch() {
  [[ -s "$FORMATION_ORDER_LOG" ]] || return 1
  (( SECONDS >= order_next )) || return 1
  order_next=$((SECONDS + 30))
  order_require_caller orders 2>/dev/null || return 1
  local mode=alerts pending pair names="" count=0 previous=$'\n'"$order_reported"$'\n'
  if [[ "$MAILBOX_CALLER_CONTEXT" == pane ]]; then mode=lead-alerts; fi
  pending="$(order_view "$mode" "$MAILBOX_CALLER_WORKER")" || return 1
  [[ -n "$pending" && "$pending" != "$order_reported" ]] || return 1
  while IFS= read -r pair; do
    [[ "$previous" == *$'\n'"$pair"$'\n'* ]] && continue
    count=$((count + 1))
    (( count > 8 )) || names+="${names:+, }$pair"
  done <<<"$pending"
  order_reported="$pending"
  (( count )) || return 1
  (( count <= 8 )) || names+=", +$((count - 8)) more"
  printf '%s %s — pull with formation inbox\n' "$1" "$names"
}

cmd_orders() {
  local mode=orders
  case "$#:${1:-}" in
    0:) ;;
    1:--all) mode=all ;;
    *) message_usage orders >&2; return 2 ;;
  esac
  mailbox_require_identity || return $?
  if [[ "$MAILBOX_CALLER_CONTEXT" == pane ]]; then
    order_require_caller orders || return 8
  fi
  order_view "$mode" "$(self_id)"
}

cmd_order() {
  local kind=order why="" free="" until="" answer_in=30m own="" tactic="" text
  local -a replaces=()
  while (( $# )); do
    case "$1" in
      --stop) kind=stop; shift ;;
      --tactic)
        [[ -z "$tactic" ]] || { echo 'formation: specify --tactic only once' >&2; return 2; }
        python3 -IB "$LIB_DIR/orders.py" --check-tactic "${2:-}" || return $?
        tactic="$2"
        shift 2 ;;
      --why|--free|--until|--answer-in|--replaces|--own)
        [[ ${2:-} =~ [^[:space:]] ]] || { message_usage order >&2; return 2; }
        case "$1" in
          --why) why="$2" ;;
          --free) free="$2" ;;
          --until) until="$2" ;;
          --answer-in) answer_in="$2" ;;
          --replaces) replaces+=("$2") ;;
          --own) own="$2" ;;
        esac
        shift 2 ;;
      -h|--help) message_usage order; return ;;
      -*) message_usage order >&2; return 2 ;;
      *) break ;;
    esac
  done
  [[ -n "$why" ]] || { message_usage order >&2; return 2; }
  message_body order text 1 "$@" || return $?
  [[ -n "$text" ]] || return 0
  [[ "$kind" != order || -n "$until" ]] || until=24h
  # Invalid tactics must leave even a fresh Formation home untouched.
  registry_init || return $?
  lock_command_route order || return $?
  _order_command "$kind" "$tactic" "$1" "$text" "$why" "$free" "$until" "$answer_in" "$own" ${replaces[@]+"${replaces[@]}"}
}

cmd_cancel() {
  local why
  local -a keys=()
  while [[ "${1:-}" == ord-* ]]; do keys+=("$1"); shift; done
  [[ ${#keys[@]} -gt 0 ]] || { message_usage cancel >&2; return 2; }
  message_body cancel why 0 "$@" || return $?
  [[ -n "$why" ]] || return 0
  _order_command cancel "" "" "stop this" "$why" "" "" 30m "" "${keys[@]}"
}

order_answer() {
  local action="$1" text; shift
  [[ $# -ge 2 ]] || { message_usage "$action" >&2; return 2; }
  message_body "$action" text 1 "$@" || return $?
  [[ -n "$text" ]] || return 0
  _order_command "$action" "$1" "$text"
}

cmd_object() {
  order_answer object "$@"
}
