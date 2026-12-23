#!/bin/bash
# Local Codex startup. The parent holds the bootstrap until the worker proves its hooks.

codex_hold() (
  local file="$1" pane="$2" pid
  pid="$(tmux display-message -p -t "$pane" '#{pane_pid}')" || exit 1
  [[ "$pid" =~ ^[1-9][0-9]*$ && "$briefing_digest" =~ ^[a-f0-9]{64}$ ]] || exit 1
  umask 077
  set -C
  jq -cn --arg id "$name" --arg pane "$pane" --arg pid "$pid" --arg sid "$spawn_id" \
    --arg parent "$parent_id" --arg route "$parent_pane" --arg home "$codex_home" \
    --arg launcher "$CODEX_LAUNCH_BIN" --arg seed "$seed" --arg path "$briefing" \
    --arg digest "$briefing_digest" --arg task "$task_label" --arg goal "$goal" \
    '{id:$id,pane_id:$pane,pid:$pid,session_id:$sid,parent_id:$parent,parent_pane:$route,
      home:$home,launcher:$launcher,seed:$seed,briefing:$path,digest:$digest,task:$task,goal:$goal}' >"$file"
)

codex_gate_alert() {
  local why="$1" summary seq
  summary="[APPROVAL] worker=$worker pane=$pane class=codex-hooks"
  if [[ "$why" == "delivery unconfirmed" ]]; then
    summary+=" DENY=pass ALLOW=pass. Briefing delivery unconfirmed. Parent must inspect the Codex queue. Do not resend."
  else
    [[ "$why" == DENY=* ]] || why="DENY/ALLOW unverified ($why)"
    summary+=" $why. Briefing held. Parent must review /hooks in this pane, then run formation gate $worker."
  fi
  echo "formation: $summary" >&2
  seq="$(MAILBOX_IDENTITY_NOTE="" mailbox_append formation-relay "$parent" "$summary" "$sid")" || return 1
  if [[ -n "$route" && "$(mailbox_resolve_formation_pane_identity "$route" || :)" != "$parent" ]]; then
    route=""
  fi
  mailbox_signal_durable_row "$parent" "$route" "$seq" formation-relay "$FORMATION_DIR" >&2 || :
}

# Recheck the registration under the writer lock. Never replay an uncertain enqueue.
codex_release() (
  h_flock -x 202 5 || exit 1
  local tmp path
  path="$(jq -er .briefing "$pending")" || exit 1
  [[ -f "$path" && ! -L "$path" && "$(h_sha256 "$path")" == "$(jq -er .digest "$pending")" ]] || exit 1
  tmp="$(mktemp "$FORMATION_DIR/.registry.gate.XXXXXXXX")" || exit 1
  trap "rm -f -- $(printf '%q' "$tmp")" EXIT
  jq -cse --slurpfile held "$pending" '
    $held[0] as $h |
    if ([.[] | select(.id == $h.id or .pane_id == $h.pane_id)] | length) != 1
    then error("ambiguous gate binding") else .[] end |
    if .id == $h.id and .pane_id == $h.pane_id and .session_id == $h.session_id
       and .parent_id == $h.parent_id and (.parent_pane // "") == $h.parent_pane
       and .cli == "codex" and .briefing == ""
    then . + {briefing:$h.briefing, task:$h.task, goal:$h.goal}
    elif .id == $h.id or .pane_id == $h.pane_id then error("changed gate binding")
    else . end' "$REGISTRY" >"$tmp" || exit 1
  python3 -I "$LIB_DIR/codex_gate.py" deliver "$pending" "$1" "$2" <"$pending" || exit 1
  mv "$tmp" "$REGISTRY" || exit 1
  rm -f "$pending.sending"
) 202>"$REGISTRY_LOCK"

codex_start_gate() (
  local mode="$1" worker="$2" pane="$3" sid="$4" parent="$5" route="$6"
  local pending="$FORMATION_DIR/codex-gate-$sid" result task
  local uuid='[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}'
  if [[ ! -f "$pending" ]]; then
    echo "formation: no pending Codex gate for $worker. Check for prior or unconfirmed delivery." >&2
    exit 2
  fi
  {
    h_flock -x 205 0 || { echo "formation: gate already running for $worker" >&2; exit 2; }
    if ! task="$(jq -er --arg w "$worker" --arg pane "$pane" --arg sid "$sid" --arg p "$parent" --arg r "$route" '
      select(.id == $w and .pane_id == $pane and .session_id == $sid and
             .parent_id == $p and .parent_pane == $r) | .task' "$pending")"; then
      result="changed binding"
    else
      result="$(python3 -I "$LIB_DIR/codex_gate.py" "$mode" <"$pending")" || result="unknown"
    fi
    if [[ "$result" =~ ^$uuid" "$uuid$ ]]; then
      if codex_release "${result% *}" "${result#* }"; then
        tmux set-option -pu -t "$pane" @formation_gate || :
        tmux set-option -p -t "$pane" @formation_task "$task" || :
        tmux select-pane -t "$pane" -T "$worker: $task" || :
        echo "formation: Codex gate passed worker=$worker pane=$pane DENY=pass ALLOW=pass, briefing queued." >&2
        exit 0
      fi
      result="binding or briefing changed"
      [[ ! -e "$pending.sending" ]] || result="delivery unconfirmed"
    fi
    codex_gate_alert "$result" || echo "formation: ERROR could not persist the gate alert for $worker" >&2
    exit 1
  } 205<"$pending"
)

cmd_gate() {
  [[ $# == 1 && "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || {
    echo "usage: formation gate <worker_id>" >&2
    return 2
  }
  mailbox_require_identity || return $?
  local row parent route pane sid
  parent="$(self_id)" || return 8
  route="$(mailbox_resolve_caller_pane || true)"
  row="$(registry_get "$1")" || return 2
  if [[ -z "$row" ]] || ! jq -e --arg parent "$parent" --arg route "$route" '
      .cli == "codex" and .briefing == "" and .parent_id == $parent and
      (.parent_pane // "") == $route' <<<"$row" >/dev/null; then
    echo "formation: only the spawning parent can retry a held local Codex worker" >&2
    return 2
  fi
  pane="$(jq -r .pane_id <<<"$row")"
  sid="$(jq -r .session_id <<<"$row")"
  [[ "$pane" =~ ^%[0-9]+$ && "$sid" =~ ^[0-9a-f-]{36}$ ]] || return 2
  codex_start_gate retry "$1" "$pane" "$sid" "$parent" "$route" || return $?
  start_mailbox_relay "$1" "$pane" "codex-$1" codex
}
