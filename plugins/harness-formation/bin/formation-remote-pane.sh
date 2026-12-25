#!/bin/bash
# Host 2 (Bash 3.2). Only the parent of the locked body holds the lock fd.
set +x +a
set -uo pipefail
umask 077
unset token

D="${FORMATION_REMOTE_DIR:-$HOME/.formation-remote}"
mux="${1:-}"
helper="$0"
[[ "$helper" == /* ]] || helper="$PWD/$helper"
uuid_re='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
pane_re='^([1-9][0-9]*) (%[0-9]+)$'

# Some regcomp implementations limit repetition counts to 255.
valid_path() {
  local LC_ALL=C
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
    my $end = time + shift;
    until (flock($fh, LOCK_EX | LOCK_NB)) {
      exit 75 if time >= $end;
      select undef, undef, undef, 0.05;
    }
    $ENV{FORMATION_PANE_LOCKED} = 1;
    my $rc = system { $ARGV[0] } @ARGV;
    exit(($rc == -1 || ($rc & 127)) ? 1 : $rc >> 8);
  ' "$D/lock" "$lock_wait" /bin/bash "$helper" "$mux" _locked "$@" || rc=$?
  case "$rc" in
    74) refuse io ;;
    75) refuse lock_timeout ;;
  esac
  return "$rc"
}

paths() {
  local LC_ALL=C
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

# tmux passes stdout to the server. A stopped server can hold a pipe open past the alarm.
mux_call() {
  local output rc=0
  output="$(mktemp "$D/mux.XXXXXXXX")" || return 127
  perl -e '$SIG{ALRM} = "DEFAULT"; alarm 5; exec { $ARGV[0] } @ARGV or exit 127' \
    "$mux" "$@" <"${mux_in:-/dev/null}" >"$output" || rc=$?
  if [[ "$rc" == 0 && -s "$output" ]]; then cat "$output" || rc=127; fi
  rm -f "$output" || return 127
  return "$rc"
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
    live="$(mux_call display-message -p -t "$pane" '#{pid} #{pane_id}')" || {
      # No server on this socket. The old pid may already belong to another process.
      [[ $? == 1 ]] || return 1
      live=''
    }
    if [[ "$live" == "$stored" ]]; then
      if [[ -z "$created" ]]; then
        tag="$(mux_call show-options -p -q -v -t "$pane" @formation_spawn_id)" || return 1
      fi
      if [[ -n "$created" || "$tag" == "$spawn" ]]; then
        mux_call kill-pane -t "$pane" || return 2
      fi
    fi
  fi
  if [[ -d "$state" ]]; then rm -r "$state" || return 1; fi
  rm -f "$briefing" || return 1
  rm -f "$claim" || return 1
}

# The configured tmux only. Another socket never answers, so a recycled pane id
# there cannot match. Session text is the number; the caller stores "$<n>".
# Return 0 and print the receipt when the pane is alive. Return 2 only when
# tmux proves it is gone: not in the list, dead, or no server. Return 1 when
# the answer is missing. display-message -t of a missing pane can exit 0.
probe_manual() {
  local pane="$1" outf errf rc=0 line id flag found='' errtext=''
  local live pid got session dead start
  [[ "$pane" =~ ^%[0-9]+$ ]] || return 1
  outf="$(mktemp "$D/mux.XXXXXXXX")" || return 1
  errf="$(mktemp "$D/mux.XXXXXXXX")" || { rm -f "$outf"; return 1; }
  LC_ALL=C mux_call list-panes -a -F '#{pane_id} #{pane_dead}' >"$outf" 2>"$errf" || rc=$?
  if [[ "$rc" != 0 ]]; then
    if [[ "$rc" == 1 ]]; then
      IFS= read -r -d '' errtext <"$errf" || true
      # A stopped macOS server keeps the socket and says "no server running".
      case "$errtext" in
        *"No such file or directory"*|*"Connection refused"*|*"no server running"*)
          rm -f "$outf" "$errf"
          return 2 ;;
      esac
    fi
    rm -f "$outf" "$errf"
    return 1
  fi
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -n "$line" ]] || continue
    id="${line%% *}"
    flag="${line#* }"
    [[ "$id" == "$pane" ]] || continue
    if [[ "$flag" == 1 ]]; then
      rm -f "$outf" "$errf"
      return 2
    fi
    [[ "$flag" == 0 ]] || { rm -f "$outf" "$errf"; return 1; }
    found=1
    break
  done <"$outf"
  rm -f "$outf" "$errf"
  [[ "$found" == 1 ]] || return 2
  live="$(mux_call display-message -p -t "$pane" '#{pid} #{pane_id} #{session_id} #{pane_dead} #{start_time}')" || return 1
  read -r pid got session dead start <<<"$live" || return 1
  [[ "$pid" =~ ^[1-9][0-9]*$ && "$got" == "$pane" && "$session" =~ ^\$[0-9]+$ &&
     "$dead" == 0 && "$start" =~ ^[1-9][0-9]*$ ]] || return 1
  printf 'ok verb=probe server=%s session=%s pane=%s start=%s\n' \
    "$pid" "${session#\$}" "$got" "$start"
}

# Return 2 when tmux answers and this pane id is not alive on this server
# with this pid and session. Return 1 when the arguments or the answer are
# unusable. Never selects a pane or a session by name.
manual_pane_matches() {
  local pane="$1" want_pid="$2" want_session="$3" live pid got session dead
  [[ "$pane" =~ ^%[0-9]+$ && "$want_pid" =~ ^[1-9][0-9]*$ && "$want_session" =~ ^[0-9]+$ ]] || return 1
  live="$(mux_call display-message -p -t "$pane" '#{pid} #{pane_id} #{session_id} #{pane_dead}')" || return 2
  read -r pid got session dead <<<"$live" || return 2
  [[ "$pid" == "$want_pid" && "$got" == "$pane" && "$session" == "\$$want_session" && "$dead" == 0 ]] || return 2
}

# Kill this pane id only while the server pid and session id still match.
kill_manual() {
  manual_pane_matches "$1" "$2" "$3" || return
  mux_call kill-pane -t "$1" || return 2
}

# No spawn claim. The same tuple as kill_manual must match before any keystroke.
manual_wake_pane() {
  local pane="$1" want_pid="$2" want_session="$3" from="$4" cli="$5" word rc=0
  [[ "$from" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ &&
     "$cli" =~ ^(claude|codex|kimi|grok|agy|qwen)$ ]] || refuse arguments
  manual_pane_matches "$pane" "$want_pid" "$want_session" || {
    [[ $? == 2 ]] && refuse mismatch
    refuse unknown
  }
  # shellcheck source-path=SCRIPTDIR
  # shellcheck source=../lib/wake.sh
  source "${helper%/*}/../lib/wake.sh" || refuse io
  # shellcheck disable=SC2317,SC2329 # Called by wake.sh after this override.
  formation_tmux() {
    mux_in=/dev/null
    [[ "$1" != load-buffer ]] || mux_in=/dev/stdin
    mux_call "$@"
  }
  if [[ "$cli" == claude || "$cli" == codex ]]; then
    FORMATION_NUDGE_CLI="$cli"
  else
    FORMATION_NUDGE_CLI=""
  fi
  export FORMATION_NUDGE_CLI
  word="$(formation_wake_nudge "$pane" "$from")" || rc=$?
  [[ "$rc" == 0 && "$word" =~ ^(landed|busy|not_landed|unconfirmed)$ ]] || refuse io
  printf 'ok verb=manual_wake result=%s pane=%s\n' "$word" "$pane"
}

manual_peek_pane() {
  local pane="$1" want_pid="$2" want_session="$3" lines="${4:-}"
  if [[ -n "$lines" ]]; then
    [[ "$lines" =~ ^[1-9][0-9]{0,2}$ && "$lines" -le 200 ]] || refuse arguments
  fi
  manual_pane_matches "$pane" "$want_pid" "$want_session" || {
    [[ $? == 2 ]] && refuse mismatch
    refuse unknown
  }
  # shellcheck source-path=SCRIPTDIR
  # shellcheck source=../lib/wake.sh
  source "${helper%/*}/../lib/wake.sh" || refuse io
  if [[ -n "$lines" ]]; then
    mux_call capture-pane -p -J -t "$pane" -S "-$lines" | formation_frame_capture || refuse io
  else
    mux_call capture-pane -p -J -t "$pane" | formation_frame_capture || refuse io
  fi
  printf 'ok verb=manual_peek\n'
}

rollback_pending() {
  printf 'refused=2 verb=open reason=rollback_pending spawn=%s\n' "$spawn"
  exit 2
}

rollback() {
  # SIGALRM (128 + 14) leaves the result of a tmux mutation unknown.
  [[ $? != 142 ]] || rollback_pending
  close_pane "$created" || rollback_pending
  refuse io
}

# Limit the byte locale to parsing. The tmux server and login shell inherit the caller's locale.
read_open() {
  local LC_ALL=C header line key seen=' ' count=0
  declare +x header line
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
     "$host" =~ ^[a-z0-9][a-z0-9-]{0,62}$ && "$cli" =~ ^(claude|codex|kimi|grok|agy)$ &&
     "$back" =~ ^[A-Za-z0-9][A-Za-z0-9._@-]{0,252}$ && "$tmux" == "$mux" &&
     "$token" =~ ^[0-9a-f]{64}$ && "${#body}" == "$blen" ]] || refuse frame
  # Zero length is the Codex gate handshake. Either end of an old/new pair refuses it.
  if [[ "$cli" == codex ]]; then
    [[ "$blen" == 0 ]] || refuse frame
  else
    [[ "$blen" =~ ^[1-9][0-9]{0,5}$ && "$blen" -le 262144 ]] || refuse frame
  fi
  valid_path "$ingest" || refuse path
  valid_path "$client" || refuse path
  valid_path "$briefing" || refuse path
  [[ -z "$cwd" ]] || valid_path "$cwd" || refuse path
}

# In an untrusted folder Grok and agy wait at a dialog, and Grok skips its
# global hooks, including the Bash guard. Anything but a recorded grant fails.
# ponytail: exact folder only. Grok also accepts subfolders of a trusted repo.
folder_trusted() {
  local home file
  [[ "$cli" == grok || "$cli" == agy ]] || return 0
  work="$(cd "${cwd:-$HOME}" && pwd -P)" && home="$(cd "$HOME" && pwd -P)" || return 1
  case "$cli" in
    grok)
      # Grok counts the home directory as trusted.
      [[ "$work" != "$home" ]] || return 0
      file="${GROK_HOME:-$HOME/.grok}/trusted_folders.toml" ;;
    agy) file="$HOME/.gemini/antigravity-cli/settings.json" ;;
  esac
  perl -e '
    my ($cli, $dir, $file) = @ARGV;
    open my $in, "<", $file or exit 1;
    local $/;
    my $text = <$in> // "";
    if ($cli eq "grok") {
      exit 0 if $text =~ /^\[folders\."\Q$dir\E"\][ \t]*\n(?:(?!\[).*\n)*?trusted[ \t]*=[ \t]*true[ \t]*$/m;
      exit 1;
    }
    require JSON::PP;
    my $all = JSON::PP->new->decode($text)->{trustedWorkspaces};
    exit !(ref $all eq "ARRAY" && grep { $_ eq $dir } @$all);
  ' "$cli" "$work" "$file"
}

open_pane() {
  local body created='' pane account="$1" selection work=''
  local id parent host cli back ingest client tmux cwd spawn token blen
  declare +x token body
  read_open
  [[ ! -e "$claim" && ! -L "$claim" && ! -e "$state" && ! -L "$state" &&
     ! -e "$briefing" && ! -L "$briefing" ]] || refuse exists
  if [[ -n "$account" ]]; then
    [[ "$cli" == claude ]] || refuse account
    selection="$(python3 -I "${helper%/*}/../lib/claude_accounts.py" --resolve worker "$account")" || refuse account
    [[ "$selection" == "$account:" || "$selection" == "$account:/"* ]] || refuse account
  fi
  folder_trusted || refuse untrusted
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
  if [[ -n "$account" ]]; then
    printf '%s\n' "${selection#*:}" >"$state/claude-dir" || rollback
  fi
  if [[ -n "$work" ]]; then printf '%s\n' "$work" >"$state/work" || rollback; fi
  if [[ "$cli" == kimi ]]; then : >"$state/unseeded" || rollback; fi
  printf '%s\n' "$token" >"$state/token" || rollback
  unset token
  if [[ "$cli" != codex ]]; then
    printf '%s' "$body" >"$briefing" || rollback
    [[ "$(wc -c <"$briefing")" -eq "$blen" ]] || rollback
  fi

  set --
  if [[ -n "$cwd" ]]; then set -- -c "$cwd"; fi
  created="$(mux_call new-session -d -s "formation-$id" -n "$cli-$id" "$@" -P -F '#{pid} #{pane_id}' \
    -e "FORMATION_SELF=$id" -e "FORMATION_PARENT=$parent" -e "FORMATION_HOST_LABEL=$host" \
    -e "FORMATION_REMOTE_TARGET=$back" -e "FORMATION_REMOTE_INGEST_CMD=$ingest" \
    -e "FORMATION_REMOTE_CLIENT=$client" -e "FORMATION_REMOTE_TMUX=$mux" \
    -e "FORMATION_REMOTE_DIR=$D" -e FORMATION_REMOTE_TOKEN= \
    /bin/bash "$helper" "$mux" run "$id" "$spawn")" || rollback
  [[ "$created" =~ $pane_re ]] || rollback
  pane="${BASH_REMATCH[2]}"
  mux_call set-option -p -t "$pane" @formation_spawn_id "$spawn" || rollback
  printf '%s\n' "$created" >"$state/pane" || rollback
  mux_call set-option -p -t "$pane" @formation_identity_locked "$id" || rollback
  mux_call set-option -p -t "$pane" @harness_chassis "$cli" || rollback
  if [[ "$cli" == codex ]]; then
    mux_call set-option -p -t "$pane" @formation_cli codex \; \
      set-option -p -t "$pane" @formation_parent_id "$parent" \; \
      set-option -p -t "$pane" @formation_host "$host" \; \
      set-option -p -t "$pane" @formation_gate "$spawn" || rollback
  fi
  trap '' PIPE
  printf 'ok verb=open spawn=%s pane=%s briefing=%s\n' "$spawn" "$pane" "$briefing" || rollback
}

launch_pane() {
  local LC_ALL=C header body len config_dir work
  owns_claim || refuse owner
  [[ ! -e "$state/expired" ]] || refuse expired
  [[ ! -e "$state/go" ]] || refuse launched
  read_frame 'FORMATION-LAUNCH 1' 65601
  [[ "$header" =~ ^len=([1-9][0-9]{0,4})$ ]] || refuse len
  len="${BASH_REMATCH[1]}"
  [[ "$len" -le 65536 && "${#body}" == "$len" && "$body" != *$'\n'* ]] || refuse command
  # Apply the pin after login startup, which can override the tmux environment.
  if [[ -f "$state/claude-dir" ]]; then
    IFS= read -r config_dir <"$state/claude-dir" || refuse account
    if [[ -n "$config_dir" ]]; then
      printf -v body 'export CLAUDE_CONFIG_DIR=%q || exit 1\n%s' "$config_dir" "$body"
    else
      body=$'unset CLAUDE_CONFIG_DIR || exit 1\n'"$body"
    fi
  fi
  # Login startup can also change directory. Launch in the folder open checked.
  if [[ -f "$state/work" ]]; then
    IFS= read -r work <"$state/work" && [[ "$work" == /* ]] || refuse io
    printf -v body 'if cd -- %q; then\n%s\nelse (exit 1); fi' "$work" "$body"
  fi
  # A paste can land just after Kimi exits. Until one is confirmed, no login
  # shell may read this terminal.
  # Keep the login PATH but parse bash %q words independently of zsh startup options.
  # shellcheck disable=SC2016
  printf 'if [ -n "${ZSH_VERSION-}" ]; then
  emulate -R zsh
  setopt no_equals no_aliases
fi
set +e
: > "%s/started" || exit 1
%s
echo "$?" > "%s/exited"
while [ -e "%s/unseeded" ]; do sleep 1; done
exec "${SHELL:-/bin/zsh}" -l
' "$state" "$body" "$state" "$state" >"$state/run.tmp" || refuse io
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
  live="$(mux_call display-message -p -t "$pane" '#{pid} #{pane_id} #{pane_dead} #{pane_pid}')" || return 1
  pid="${live##* }"
  [[ "$live" == "$stored 0 $pid" && "$pid" =~ ^[1-9][0-9]*$ ]] && kill -0 "$pid"
}

wait_started() {
  local end=$((SECONDS + 10))
  while [[ ! -e "$state/started" && "$SECONDS" -lt "$end" ]]; do sleep 0.1; done
  if [[ ! -e "$state/started" ]]; then
    echo 'ok verb=launch started=unknown'
    return
  fi
  sleep 3 || exit 1
  [[ ! -e "$state/exited" ]] || refuse cli_exited
  if [[ -e "$state/started" ]] && pane_alive; then
    echo 'ok verb=launch started=1'
  else
    echo 'ok verb=launch started=unknown'
  fi
}

# Kimi has no prompt argument. Hold no lock: the TUI may take 30 s to draw.
seed_pane() {
  local LC_ALL=C header body len pane mux_in reason=not_ready
  read_frame 'FORMATION-SEED 1' 65601
  [[ "$header" =~ ^len=([1-9][0-9]{0,4})$ ]] || refuse len
  len="${BASH_REMATCH[1]}"
  [[ "$len" -le 65536 && "${#body}" == "$len" ]] || refuse frame
  pane_alive || refuse owner
  read -r _ pane <"$state/pane" || refuse io
  [[ "$(mux_call show-options -p -q -v -t "$pane" @formation_spawn_id)" == "$spawn" ]] || refuse owner
  # shellcheck source-path=SCRIPTDIR
  # shellcheck source=../lib/wake.sh
  source "${helper%/*}/../lib/wake.sh" || refuse io
  # shellcheck disable=SC2317,SC2329 # Called by wake.sh.
  formation_tmux() {
    [[ -e "$state/started" && ! -e "$state/exited" ]] || return 1
    mux_in=/dev/null
    [[ "$1" != load-buffer ]] || mux_in=/dev/stdin
    mux_call "$@"
  }
  if tmux_wait_prompt "$pane" kimi; then
    reason=unsubmitted
    if tmux_send_kimi_bootstrap "$pane" "$body"; then reason=''; fi
  fi
  [[ ! -e "$state/exited" ]] || reason=cli_exited
  [[ -z "$reason" ]] || refuse "$reason"
  rm -f "$state/unseeded" || refuse io
  echo 'ok verb=seed'
}

# The parent's tmux_binding is not this host. Probe the default socket and
# refuse before tmux can create a server on a missing path.
bind_child() {
  local expect="$1" mode="$2" stored pane pid live tag sock
  if [[ "$mode" == wake ]]; then
    [[ -e "$state/started" && ! -e "$state/exited" ]] || refuse owner
  else
    [[ ! -e "$state/exited" ]] || refuse owner
  fi
  owns_claim || refuse owner
  [[ -f "$state/pane" ]] || refuse io
  stored="$(<"$state/pane")" || refuse io
  [[ "$stored" =~ $pane_re ]] || refuse pane
  pid="${BASH_REMATCH[1]}"
  pane="${BASH_REMATCH[2]}"
  [[ "$pane" == "$expect" ]] || refuse pane
  sock="${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)/default"
  if [[ ! -S "$sock" && -n "${TMPDIR:-}" && -S "$TMPDIR/tmux-$(id -u)/default" ]]; then
    sock="$TMPDIR/tmux-$(id -u)/default"
  fi
  [[ -S "$sock" ]] || refuse stale
  live="$(mux_call display-message -p -t "$pane" '#{pid} #{pane_id} #{pane_dead}')" || refuse stale
  [[ "$live" == "$pid $pane 0" ]] || refuse pane
  tag="$(mux_call show-options -p -q -v -t "$pane" @formation_spawn_id)" || refuse session
  [[ "$tag" == "$spawn" ]] || refuse session
}

wake_child() {
  local pane="$1" from="$2" cli="$3" word rc=0
  [[ "$pane" =~ ^%[0-9]+$ && "$from" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ &&
     "$cli" =~ ^(claude|codex|kimi|grok|agy|qwen)$ ]] || refuse arguments
  bind_child "$pane" wake
  # shellcheck source-path=SCRIPTDIR
  # shellcheck source=../lib/wake.sh
  source "${helper%/*}/../lib/wake.sh" || refuse io
  # shellcheck disable=SC2317,SC2329 # Called by wake.sh after this override.
  formation_tmux() {
    [[ -e "$state/started" && ! -e "$state/exited" ]] || return 1
    mux_in=/dev/null
    [[ "$1" != load-buffer ]] || mux_in=/dev/stdin
    mux_call "$@"
  }
  if [[ "$cli" == claude || "$cli" == codex ]]; then
    FORMATION_NUDGE_CLI="$cli"
  else
    FORMATION_NUDGE_CLI=""
  fi
  export FORMATION_NUDGE_CLI
  word="$(formation_wake_nudge "$pane" "$from")" || rc=$?
  [[ "$rc" == 0 && "$word" =~ ^(landed|busy|not_landed|unconfirmed)$ ]] || refuse io
  printf 'ok verb=wake result=%s pane=%s\n' "$word" "$pane"
}

peek_child() {
  local pane="$1" lines="${2:-}"
  [[ "$pane" =~ ^%[0-9]+$ ]] || refuse arguments
  if [[ -n "$lines" ]]; then
    [[ "$lines" =~ ^[1-9][0-9]{0,2}$ && "$lines" -le 200 ]] || refuse arguments
  fi
  bind_child "$pane" peek
  # shellcheck source-path=SCRIPTDIR
  # shellcheck source=../lib/wake.sh
  source "${helper%/*}/../lib/wake.sh" || refuse io
  if [[ -n "$lines" ]]; then
    mux_call capture-pane -p -J -t "$pane" -S "-$lines" | formation_frame_capture || refuse io
  else
    mux_call capture-pane -p -J -t "$pane" | formation_frame_capture || refuse io
  fi
  printf 'ok verb=peek\n'
}

shift || exit 2
lock_wait=20
if [[ "${1:-}" =~ ^[0-9]+$ ]]; then lock_wait="$1"; shift; fi
inside=0
if [[ "${1:-}" == _locked && "${FORMATION_PANE_LOCKED:-}" == 1 ]]; then inside=1; shift; fi
unset FORMATION_PANE_LOCKED
verb="${1:-}"
if [[ "$verb" != run ]]; then
  unset FORMATION_REMOTE_TOKEN
  exec 2>/dev/null
fi
case "$verb" in
  probe) [[ $# == 2 ]] || refuse arguments ;;
  kill) [[ $# == 4 ]] || refuse arguments ;;
  manual_wake) [[ $# == 6 ]] || refuse arguments ;;
  manual_peek) [[ $# == 4 || $# == 5 ]] || refuse arguments ;;
  open) [[ $# == 1 || ( $# == 2 && "$2" =~ ^[a-z0-9-]{1,32}$ ) ]] || refuse arguments ;;
  run|run-check|launch|seed|close|gate|deliver|wake|peek)
    case "$verb:$#" in
      gate:7|deliver:8|run:3|run-check:3|launch:3|seed:3|close:3|wake:6|peek:4|peek:5) ;;
      *) refuse arguments ;;
    esac
    id="$2" spawn="$3"
    paths ;;
  *) verb=unknown; refuse arguments ;;
esac
[[ "$lock_wait" =~ ^([1-9]|1[0-9]|20)$ ]] || refuse arguments
valid_path "$mux" || refuse path
[[ -x "$mux" ]] || refuse path
valid_path "$D" || refuse path
if [[ "$inside" == 0 ]]; then
  mkdir -p "$D" || refuse io
  case "$verb" in
    run) run_pane ;;
    run-check) refuse arguments ;;
    launch) locked "$@" || exit $?; wait_started ;;
    seed) seed_pane ;;
    gate|deliver)
      owns_claim || refuse owner
      exec python3 -IB "${helper%/*}/../lib/remote_codex_gate.py" "$verb" "$D" "$mux" "${@:2}" ;;
    *) locked "$@" ;;
  esac
else
  case "$verb" in
    open) open_pane "${2:-}" ;;
    launch) launch_pane ;;
    run-check)
      owns_claim || exit 2
      [[ ! -e "$state/go" ]] || exit 0
      touch "$state/expired" || exit 2
      rm -f "$state/token" || exit 2
      exit 3 ;;
    close)
      close_pane || { [[ $? == 2 ]] && refuse busy; refuse io; }
      echo 'ok verb=close' ;;
    probe)
      probe_manual "$2" || { [[ $? == 2 ]] && refuse absent; refuse unknown; } ;;
    kill)
      kill_manual "$2" "$3" "$4" || { [[ $? == 2 ]] && refuse mismatch; refuse io; }
      echo 'ok verb=kill' ;;
    manual_wake) manual_wake_pane "$2" "$3" "$4" "$5" "$6" ;;
    manual_peek) manual_peek_pane "$2" "$3" "$4" "${5:-}" ;;
    wake) wake_child "$4" "$5" "$6" ;;
    peek) peek_child "$4" "${5:-}" ;;
    *) refuse arguments ;;
  esac
fi
