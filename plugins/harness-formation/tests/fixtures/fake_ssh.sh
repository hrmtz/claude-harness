#!/bin/bash
# Local transport for test_remote_ingest.sh. No arguments means a raw frame.
set -eu
[[ "${FORMATION_TEST_FIXTURE:-}" == 1 && -n "${TMUX_TMPDIR:-}" &&
   "$FORMATION_HOME" == "$TMUX_TMPDIR/data" && "$HOME" == "$TMUX_TMPDIR/home" ]] || exit 99
if (( $# )); then
  printf -v command_path '%q' "$FORMATION_REMOTE_INGEST_CMD"
  [[ $# == 12 && "$*" == "-T -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 host 1 $command_path remote-ingest" ]]
  [[ -z "${FORMATION_REMOTE_TOKEN+x}" ]]
  frame="$(readlink "/proc/$$/fd/0")"
  [[ "$frame" == "$TMPDIR"/formation-remote.*/frame && -n "$(find "$frame" -perm 0600)" ]]
  cksum <"$frame" >>"$HOME/attempts"
  printf '%s\n' "$$" >>"$HOME/senders"
fi

ingest() {
  local -a extra=()
  if [[ "${POISON:-}" == 1 ]]; then
    extra=(FORMATION_SELF=wrong FORMATION_SESSION_ID=wrong FORMATION_PARENT=wrong
      FORMATION_PARENT_PANE=%99 MAILBOX_CALLER_CONTEXT=worker MAILBOX_IDENTITY_NOTE=wrong
      TMUX="$HOME/bad,1,0" TMUX_PANE=%99 FORMATION_MAILBOX="$HOME/bad/log"
      FORMATION_REGISTRY="$HOME/bad/registry" FORMATION_REQUEST_DIR="$HOME/bad"
      FORMATION_REQUEST_LOG="$HOME/bad/events" FORMATION_REFUSE_LOG="$HOME/bad/refuse")
  fi
  # This transport runs under the test driver, which may itself be in a pane.
  env -i PATH=/usr/bin:/bin HOME="$HOME" LANG=C.UTF-8 FORMATION_TEST_FIXTURE=1 FORMATION_TEST_OPERATOR=1 \
    FORMATION_HOME="$FORMATION_HOME" TMUX_TMPDIR="$TMUX_TMPDIR" \
    FORMATION_REMOTE_READ_TIMEOUT_S="${FORMATION_REMOTE_READ_TIMEOUT_S:-10}" \
    "${extra[@]}" "$FORMATION_REMOTE_INGEST_CMD" remote-ingest
}

case "${FAULT:-}" in
  drop|drop-close)
    if [[ ! -s "$HOME/committed" ]]; then
      ingest >"$HOME/committed"
      if [[ "$FAULT" == drop-close ]]; then
        for _ in {1..300}; do [[ ! -e "$HOME/closed" ]] || break; sleep 0.02; done
      fi
      exit 255
    fi
    ingest ;;
  noisy)
    printf 'login noise\nrefused=8 reason=test\n\033]0;fixture\007'
    rc=0; ingest || rc=$?
    echo 'logout noise'
    exit "$rc" ;;
  mismatch)
    echo 'refused=8 reason=motd'
    ingest >/dev/null
    exit 1 ;;
  truncate) head -c -1 | ingest ;;
  trickle)
    {
      while IFS= read -r line; do printf '%s\n' "$line"; [[ -n "$line" ]] || break; done
      while IFS= read -r -n 1 c; do printf '%s' "$c"; sleep 0.15; done
    } | ingest ;;
  hang) trap '' TERM; exec sleep 60 ;;
  garbled) echo 'ok seq=none' ;;
  empty) exit 0 ;;
  126|127|255) exit "$FAULT" ;;
  *) ingest ;;
esac
