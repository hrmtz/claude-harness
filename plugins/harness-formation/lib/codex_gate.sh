#!/bin/bash
# The spawning parent holds the bootstrap until the worker proves its hooks.

codex_hold() (
  local file="$1" pane="$2" pid
  pid="$(formation_tmux display-message -p -t "$pane" '#{pane_pid}')" || exit 1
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
  if [[ -n "${2:-}" ]]; then summary+=" host=$2"; fi
  if [[ "$why" == "delivery unconfirmed" ]]; then
    summary+=" DENY=pass ALLOW=pass. Briefing delivery unconfirmed. Parent must inspect the Codex queue. Do not resend."
  elif [[ "$why" == "launch unconfirmed" ]]; then
    summary+=" DENY/ALLOW unverified (launch unconfirmed). Briefing held. Check SSH and codex-cache-safe."
    summary+=" If running, review /hooks then run formation gate $worker. If exited, remote-close and use a new id."
  elif [[ "$why" == "queue refused" || "$why" == "probe refused" ]]; then
    if [[ "$why" == "queue refused" ]]; then
      summary+=" DENY=pass ALLOW=pass."
    else
      summary+=" DENY/ALLOW unverified."
    fi
    summary+=" Codex queue preflight refused, timed out or failed to launch. Briefing held."
    summary+=" Check the cache deployment and launcher, then run formation gate $worker."
  else
    if [[ "$why" == "unexpected-call" ]]; then
      summary+=" A call did not match the expected line. Check the exact text and order."
    fi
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
      result="$(python3 -I "$LIB_DIR/codex_gate.py" "$mode" <"$pending")" || {
        if [[ $? == 70 ]]; then result="probe refused"; else result="unknown"; fi
      }
    fi
    if [[ "$result" =~ ^$uuid" "$uuid$ ]]; then
      if python3 -I "$LIB_DIR/codex_gate.py" deliver "$pending" "${result% *}" "${result#* }" <"$pending"; then
        formation_tmux set-option -pu -t "$pane" @formation_gate || :
        formation_tmux set-option -p -t "$pane" @formation_task "$task" || :
        formation_tmux select-pane -t "$pane" -T "$worker: $task" || :
        echo "formation: Codex gate passed worker=$worker pane=$pane DENY=pass ALLOW=pass, briefing queued." >&2
        exit 0
      elif [[ $? == 70 ]]; then
        result="queue refused"
      else
        result="binding or briefing changed"
      fi
      [[ ! -e "$pending.sending" ]] || result="delivery unconfirmed"
    fi
    codex_gate_alert "$result" || echo "formation: ERROR could not persist the gate alert for $worker" >&2
    exit 1
  } 205<"$pending"
)

remote_codex_hold() (
  umask 077
  set -C
  jq -cn --arg id "$id" --arg host "$host" --arg pane "$pane" --arg sid "$sid" \
    --arg parent "$parent_id" --arg route "$parent_pane" --arg target "$target" \
    --arg path "$briefing" --arg digest "$briefing_digest" --arg copy "$copy" \
    '{id:$id,host:$host,pane_id:$pane,session_id:$sid,parent_id:$parent,parent_pane:$route,
      target:$target,briefing:$path,digest:$digest,copy:$copy}' >"$pending"
)

remote_codex_bound() {
  local row
  row="$(remote_recipient "$id")" && formation_route_ready "$id" &&
    jq -e --argjson row "$row" --arg target "$target" --arg parent "$parent" --arg route "$route" '
      .target == $target and .parent_id == $parent and .parent_pane == $route and
      $row.state == "active" and $row.origin == "spawn" and $row.cli == "codex" and
      $row.id == .id and $row.host == .host and $row.pane_id == .pane_id and
      $row.session_id == .session_id and $row.parent_id == .parent_id and $row.parent_pane == .parent_pane
    ' "${1:-$pending}" >/dev/null
}

remote_codex_attempt() {
  local nonce="$sid" thread binding reply seed actual
  local uuid='^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$'
  local -a args
  result="changed binding"
  remote_codex_bound || return 1
  if [[ "$1" == spawn ]]; then
    remote_launch
    if [[ "$remote_reply" != 'ok verb=launch started=1' ]]; then
      result="launch unconfirmed"
      [[ "$remote_reply" == 'refused=2 verb=launch '* ]] || return 75
      return 1
    fi
  else
    nonce="$(python3 -I -c 'import uuid; print(uuid.uuid4())')" || return 1
  fi
  args=("$id" "$sid" "$host" "$pane" "$parent" "$nonce")
  binding="worker=$id host=$host spawn=$sid pane=$pane nonce=$nonce"
  remote_host_call gate "${args[@]}" < <(:)
  result="gate unconfirmed"
  [[ "$remote_reply" == "ok verb=gate $binding "* ]] || return 75
  reply="${remote_reply#"ok verb=gate $binding "}"
  # Never copy arbitrary helper, pane or rollout text into the mailbox.
  case "$reply" in
    held=queue_refused) result="probe refused"; return 1 ;;
    'held=DENY=fail ALLOW=pass'|'held=DENY=pass ALLOW=fail'|'held=DENY=fail ALLOW=fail'|\
    'held=review-required'|'held=timeout'|'held=changed-pane'|'held=wrong-thread'|'held=interrupted')
      result="${reply#held=}"; return 1 ;;
    held=*) result="invalid evidence"; return 1 ;;
  esac
  copy="$(jq -er .copy "$pending")" || return 1
  thread="${reply#"briefing=$copy thread="}"
  [[ "$reply" == "briefing=$copy thread=$thread" && "$thread" =~ $uuid ]] || return 75

  result="binding or briefing changed"
  remote_codex_bound || return 1
  briefing="$(jq -er .briefing "$pending")" || return 1
  remote_read_briefing || return 1
  actual="$(printf '%s' "$content" | h_sha256 -)" || return 1
  [[ "$actual" == "$(jq -er .digest "$pending")" ]] || return 1
  remote_bootstrap
  mv "$pending" "$pending.sending" || return 1
  result="delivery unconfirmed"
  remote_host_call deliver "${args[@]}" "$thread" < <(
    printf 'FORMATION-CODEX 1\n%s thread=%s\nlen=%s\nblen=%s\nsha256=%s\n\n%s%s' \
      "$binding" "$thread" "${#seed}" "${#content}" "$actual" "$seed" "$content")
  if [[ "$remote_reply" == "ok verb=deliver $binding thread=$thread held=queue_refused" ||
        "$remote_reply" == "ok verb=deliver $binding thread=$thread held=binding" ]]; then
    mv "$pending.sending" "$pending" || return 75
    result="queue refused"
    [[ "$remote_reply" != *' held=binding' ]] || result="changed binding"
    return 1
  fi
  [[ "$remote_reply" == "ok verb=deliver $binding thread=$thread" ]] || return 75
  remote_codex_bound "$pending.sending" || return 75
  rm -f -- "$pending.sending" || return 75
  echo "formation: Codex gate passed $id host=$host pane=$pane DENY=pass ALLOW=pass, briefing queued." >&2
}

remote_codex_gate() {
  local worker="$id" parent="$parent_id" route="$parent_pane" result="missing hold" rc=0
  local pending="$FORMATION_DIR/remote-codex-$sid"
  local target="$remote_ssh|$remote_back|$remote_helper|$remote_client|$remote_tmux|$remote_ingest|$remote_cwd"
  if [[ "$1" == retry && ( ! -f "$pending" || -e "$pending.sending" ) ]]; then
    echo "formation: no pending Codex gate for $id. Check for prior or unconfirmed delivery. Do not resend." >&2
    return 2
  fi
  trap 'trap "" INT TERM; result=interrupted; [[ ! -e "$pending.sending" ]] || result="delivery unconfirmed"
    codex_gate_alert "$result" "$host" || :; echo "spawn=$sid" >&2; exit 75' INT TERM
  if [[ "$1" == spawn ]] && ! remote_codex_hold; then
    rc=1
  else
    {
      h_flock -x 205 0 || { echo "formation: gate already running for $id" >&2; return 2; }
      remote_codex_attempt "$1" || rc=$?
    } 205<"$pending" || rc=1
  fi
  trap - INT TERM
  if [[ "$rc" != 0 ]]; then
    codex_gate_alert "$result" "$host" || echo "formation: ERROR could not persist the gate alert for $id" >&2
    echo "spawn=$sid" >&2
  fi
  return "$rc"
}

remote_codex_retry() {
  set +x +a
  local LC_ALL=C id="$1" parent_id="$2" parent_pane="$3" row host pane sid briefing copy content=''
  local remote_ssh remote_back remote_helper remote_client remote_tmux remote_ingest remote_cwd remote_clis remote_timeout remote_reply
  declare +x content
  remote_require_stores || return $?
  row="$(remote_recipient "$id")" || return 2
  if [[ ! "$parent_pane" =~ ^%[0-9]+$ ]] || ! jq -e --arg p "$parent_id" --arg r "$parent_pane" '
      .state == "active" and .origin == "spawn" and .cli == "codex" and
      .parent_id == $p and .parent_pane == $r' <<<"$row" >/dev/null; then
    echo "formation: only the spawning parent can retry a held remote Codex worker" >&2
    return 2
  fi
  host="$(jq -r .host <<<"$row")"
  pane="$(jq -r .pane_id <<<"$row")"
  sid="$(jq -r .session_id <<<"$row")"
  [[ "$pane" =~ ^%[0-9]+$ && "$sid" =~ ^[a-f0-9-]{36}$ ]] || return 2
  local held="$FORMATION_DIR/remote-codex-$sid"
  if [[ -f "$held" ]] && ! jq -e --arg p "$parent_id" --arg r "$parent_pane" '
      .parent_id == $p and .parent_pane == $r' "$held" >/dev/null; then
    echo "formation: remote Codex gate belongs to a different parent" >&2
    return 2
  fi
  remote_load_host "$host" || return 2
  remote_codex_gate retry
}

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
  if [[ -z "$row" && -f "$REMOTE_REGISTRY" ]]; then
    remote_codex_retry "$1" "$parent" "$route"
    return $?
  fi
  if [[ -z "$row" ]] || ! jq -e --arg parent "$parent" --arg route "$route" '
      .cli == "codex" and .briefing == "" and .parent_id == $parent and
      (.parent_pane // "") == $route' <<<"$row" >/dev/null; then
    echo "formation: only the spawning parent can retry a held local Codex worker" >&2
    return 2
  fi
  pane="$(jq -r .pane_id <<<"$row")"
  sid="$(jq -r .session_id <<<"$row")"
  [[ "$pane" =~ ^%[0-9]+$ && "$sid" =~ ^[0-9a-f-]{36}$ ]] || return 2
  mailbox_bind_tmux "$row" || return $?
  codex_start_gate retry "$1" "$pane" "$sid" "$parent" "$route" || return $?
  start_mailbox_relay "$1" "$pane" "codex-$1" codex
}
