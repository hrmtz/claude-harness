#!/bin/bash
# Host 2 (Bash 3.2). Only the parent of the locked body holds the lock fd.
set +x +a
set -uo pipefail
umask 077
export LC_ALL=C
unset token

D="${FORMATION_REMOTE_DIR:-$HOME/.formation-remote}"
mux="${1:-}"
helper="$0"
[[ "$helper" == /* ]] || helper="$PWD/$helper"
uuid_re='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
pane_re='^([1-9][0-9]*) (%[0-9]+)$'

# Some regcomp implementations limit repetition counts to 255.
valid_path() {
  [[ "$1" =~ ^/[A-Za-z0-9._/@+-]+$ && ${#1} -le 1024 ]]
}

refuse() {
  printf 'refused=2 verb=%s reason=%s\n' "$verb" "$1"
  exit 2
}

locked() {
  local rc=0
  perl '-MFcntl=:flock' -e '
    open my $fh, ">>", shift or exit 74;
    my $end = time + 20;
    until (flock($fh, LOCK_EX | LOCK_NB)) {
      exit 75 if time >= $end;
      select undef, undef, undef, 0.05;
    }
    $ENV{FORMATION_PANE_LOCKED} = 1;
    my $rc = system { $ARGV[0] } @ARGV;
    exit(($rc == -1 || ($rc & 127)) ? 1 : $rc >> 8);
  ' "$D/lock" /bin/bash "$helper" "$mux" _locked "$@" || rc=$?
  case "$rc" in
    74) refuse io ;;
    75) refuse lock_timeout ;;
  esac
  return "$rc"
}

paths() {
  [[ "$id" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$ && "$spawn" =~ $uuid_re ]] || refuse identity
  claim="$D/w/$id"
  state="$D/s/$spawn"
  briefing="$D/b/$spawn.md"
}

owns_claim() {
  [[ -f "$claim" && "$(<"$claim")" == "$spawn" ]]
}

# EOF is the only valid terminator. A successful read hit NUL or the size limit.
read_frame() {
  local raw='' rc=0
  declare +x raw
  IFS= read -r -d '' -n "$2" raw || rc=$?
  [[ "$rc" == 1 && "$raw" == "$1"$'\n'*$'\n\n'* ]] || refuse frame
  header="${raw%%$'\n\n'*}"
  header="${header#*$'\n'}"
  body="${raw#*$'\n\n'}"
}

# An open rollback can identify its own new pane even if the first option failed.
close_pane() {
  local created="${1:-}" stored live pane tag
  owns_claim || return 0
  stored="$created"
  if [[ -z "$stored" && -f "$state/pane" ]]; then
    stored="$(<"$state/pane")" || return 1
  fi
  if [[ -n "$stored" ]]; then
    [[ "$stored" =~ $pane_re ]] || return 1
    pane="${BASH_REMATCH[2]}"
    if ! live="$("$mux" display-message -p -t "$pane" '#{pid} #{pane_id}')"; then
      # A failed query cannot establish that a still-running server lost its pane.
      if kill -0 "${stored%% *}"; then return 1; fi
      live=''
    fi
    if [[ "$live" == "$stored" ]]; then
      if [[ -z "$created" ]]; then
        tag="$("$mux" show-options -p -q -v -t "$pane" @formation_spawn_id)" || return 1
      fi
      if [[ -n "$created" || "$tag" == "$spawn" ]]; then
        "$mux" kill-pane -t "$pane" || return 1
      fi
    fi
  fi
  if [[ -d "$state" ]]; then rm -r "$state" || return 1; fi
  rm -f "$briefing" && rm -f "$claim"
}

rollback_pending() {
  printf 'refused=2 verb=open reason=rollback_pending spawn=%s\n' "$spawn"
  exit 2
}

rollback() {
  close_pane "$created" || rollback_pending
  refuse io
}

open_pane() {
  local header body line key seen=' ' count=0 created='' pane
  local id parent host cli back ingest client tmux cwd spawn token blen
  declare +x token header line
  read_frame 'FORMATION-PANE 1' 270337
  while [[ -n "$header" ]]; do
    line="${header%%$'\n'*}"
    if [[ "$header" == *$'\n'* ]]; then header="${header#*$'\n'}"; else header=''; fi
    key="${line%%=*}"
    case "$key" in
      id|parent|host|cli|back|ingest|client|tmux|cwd|spawn|token|blen) ;;
      *) refuse header ;;
    esac
    [[ "$line" == *=* && "$seen" != *" $key "* ]] || refuse header
    seen="$seen$key "
    count=$((count + 1))
    printf -v "$key" '%s' "${line#*=}"
  done
  [[ "$count" == 12 ]] || refuse header
  paths
  [[ "$parent" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ &&
     "$host" =~ ^[a-z0-9][a-z0-9-]{0,62}$ && "$cli" =~ ^(claude|codex)$ &&
     "$back" =~ ^[A-Za-z0-9][A-Za-z0-9._@-]{0,252}$ && "$tmux" == "$mux" &&
     "$token" =~ ^[0-9a-f]{64}$ && "$blen" =~ ^[1-9][0-9]{0,5}$ &&
     "$blen" -le 262144 && "${#body}" == "$blen" ]] || refuse frame
  valid_path "$ingest" || refuse path
  valid_path "$client" || refuse path
  valid_path "$briefing" || refuse path
  [[ -z "$cwd" ]] || valid_path "$cwd" || refuse path
  [[ ! -e "$claim" && ! -L "$claim" && ! -e "$state" && ! -L "$state" &&
     ! -e "$briefing" && ! -L "$briefing" ]] || refuse exists
  mkdir -p "$D/w" "$D/s" "$D/b" || refuse io
  set -C
  exec 9>"$claim" || refuse io
  set +C
  if ! printf '%s\n' "$spawn" >&9; then
    rm -f "$claim" || rollback_pending
    refuse io
  fi
  exec 9>&-
  mkdir "$state" || rollback
  printf '%s\n' "$token" >"$state/token" || rollback
  unset token line
  printf '%s' "$body" >"$briefing" || rollback
  [[ "$(wc -c <"$briefing")" -eq "$blen" ]] || rollback

  set --
  if [[ -n "$cwd" ]]; then set -- -c "$cwd"; fi
  created="$("$mux" new-session -d -s "formation-$id" -n "$cli-$id" "$@" -P -F '#{pid} #{pane_id}' \
    -e "FORMATION_SELF=$id" -e "FORMATION_PARENT=$parent" -e "FORMATION_HOST_LABEL=$host" \
    -e "FORMATION_REMOTE_TARGET=$back" -e "FORMATION_REMOTE_INGEST_CMD=$ingest" \
    -e "FORMATION_REMOTE_CLIENT=$client" -e "FORMATION_REMOTE_TMUX=$mux" \
    -e "FORMATION_REMOTE_DIR=$D" -e FORMATION_REMOTE_TOKEN= \
    /bin/bash "$helper" "$mux" run "$id" "$spawn")" || rollback
  [[ "$created" =~ $pane_re ]] || rollback
  pane="${BASH_REMATCH[2]}"
  "$mux" set-option -p -t "$pane" @formation_spawn_id "$spawn" || rollback
  printf '%s\n' "$created" >"$state/pane" || rollback
  "$mux" set-option -p -t "$pane" @formation_identity_locked "$id" || rollback
  "$mux" set-option -p -t "$pane" @harness_chassis "$cli" || rollback
  trap '' PIPE
  printf 'ok verb=open spawn=%s pane=%s briefing=%s\n' "$spawn" "$pane" "$briefing" || rollback
}

launch_pane() {
  local header body len
  owns_claim || refuse owner
  [[ ! -e "$state/expired" ]] || refuse expired
  [[ ! -e "$state/go" ]] || refuse launched
  read_frame 'FORMATION-LAUNCH 1' 65601
  [[ "$header" =~ ^len=([1-9][0-9]{0,4})$ ]] || refuse len
  len="${BASH_REMATCH[1]}"
  [[ "$len" -le 65536 && "${#body}" == "$len" && "$body" != *$'\n'* ]] || refuse command
  # shellcheck disable=SC2016 # The launcher records the CLI's exit status.
  printf ': > "%s/started" || exit 1\n%s\necho "$?" > "%s/exited"\nexec "${SHELL:-/bin/zsh}" -l\n' \
    "$state" "$body" "$state" >"$state/run.tmp" || refuse io
  mv "$state/run.tmp" "$state/run.sh" || refuse io
  : >"$state/go" || refuse io
}

run_pane() {
  local end=$((SECONDS + 120)) rc=0 shell=/bin/zsh
  [[ -x "$shell" ]] || shell=/bin/bash
  while [[ ! -e "$state/go" && "$SECONDS" -lt "$end" ]]; do sleep 0.1; done
  locked run-check "$id" "$spawn" || rc=$?
  case "$rc" in
    0) exec "$shell" -l "$state/run.sh" ;;
    3) echo 'formation: launch expired'; exec "${SHELL:-$shell}" -l ;;
    *) exit "$rc" ;;
  esac
}

pane_alive() {
  local stored pane live pid
  owns_claim && [[ -f "$state/pane" ]] || return 1
  stored="$(<"$state/pane")"
  [[ "$stored" =~ $pane_re ]] || return 1
  pane="${BASH_REMATCH[2]}"
  live="$("$mux" display-message -p -t "$pane" '#{pid} #{pane_id} #{pane_dead} #{pane_pid}')" || return 1
  pid="${live##* }"
  [[ "$live" == "$stored 0 $pid" && "$pid" =~ ^[1-9][0-9]*$ ]] && kill -0 "$pid"
}

wait_started() {
  local end=$((SECONDS + 10))
  while [[ ! -e "$state/started" && "$SECONDS" -lt "$end" ]]; do sleep 0.1; done
  sleep 3 || exit 1
  [[ ! -e "$state/exited" ]] || refuse cli_exited
  if [[ -e "$state/started" ]] && pane_alive; then
    echo 'ok verb=launch started=1'
  else
    echo 'ok verb=launch started=unknown'
  fi
}

shift || exit 2
inside=0
if [[ "${1:-}" == _locked && "${FORMATION_PANE_LOCKED:-}" == 1 ]]; then inside=1; shift; fi
unset FORMATION_PANE_LOCKED
verb="${1:-}"
if [[ "$verb" != run ]]; then
  unset FORMATION_REMOTE_TOKEN
  exec 2>/dev/null
fi
case "$verb" in
  open) [[ $# == 1 ]] || refuse arguments ;;
  run|run-check|launch|close)
    [[ $# == 3 ]] || refuse arguments
    id="$2" spawn="$3"
    paths ;;
  *) verb=unknown; refuse arguments ;;
esac
valid_path "$mux" || refuse path
[[ -x "$mux" ]] || refuse path
valid_path "$D" || refuse path
if [[ "$inside" == 0 ]]; then
  mkdir -p "$D" || refuse io
  case "$verb" in
    run) run_pane ;;
    run-check) refuse arguments ;;
    launch) locked "$@" || exit $?; wait_started ;;
    *) locked "$@" ;;
  esac
else
  case "$verb" in
    open) open_pane ;;
    launch) launch_pane ;;
    run-check)
      owns_claim || exit 2
      [[ ! -e "$state/go" ]] || exit 0
      touch "$state/expired" || exit 2
      exit 3 ;;
    close) close_pane || refuse busy; echo 'ok verb=close' ;;
    *) refuse arguments ;;
  esac
fi
