#!/bin/bash
# The pane can roll back even if the spawner dies before tmux returns its id.
mux="$1" channel="$2" spawner="$3" result=""
[[ "${TMUX:-}" =~ ^/.+,[0-9]+,[0-9]+$ && "${TMUX_PANE:-}" =~ ^%[0-9]+$ ]] || {
  echo "formation: REFUSED (exit 8): missing tmux spawn context" >&2
  exit 8
}
socket="${TMUX%,*,*}"

# The spawner and tmux server must share a PID namespace.
# Keep one wait-for client across timeouts so a release cannot fall between waits.
until IFS= read -r -t 1 result && [[ "$result" == released ]]; do
  if [[ "$result" == failed ]] || ! kill -0 "$spawner" 2>/dev/null || [[ "$(ps -o stat= -p "$spawner")" == *Z* ]]; then
    # The client can die or wake late after release. Check the server's decision.
    released="$("$mux" -S "$socket" display-message -p -t "$TMUX_PANE" '#{@formation_released_session}')" || continue
    if [[ "$released" == "${FORMATION_SESSION_ID:?}" ]]; then result=released; fi
    break
  fi
done < <("$mux" -S "$socket" wait-for "$channel" && echo released || echo failed)

if [[ "$result" == released ]]; then
  # Keep login startup, then let Bash parse its own %q words with the fresh pane id.
  exec "$SHELL" -lic '/bin/bash -c "$1" formation "$2"; exec "$SHELL" -l' formation "$5" "$TMUX_PANE"
fi

# The tmux server may have inherited a different Formation home.
(
  export FORMATION_HOME="${4:?}"
  source "${BASH_SOURCE[0]%/*}/../bin/formation"
  registry_remove "${FORMATION_SELF:?}" "${FORMATION_SESSION_ID:?}"
)
# Also remove a pane with remain-on-exit, never a recycled id on another server.
"$mux" -S "$socket" if-shell -F -t "$TMUX_PANE" "#{==:#{pane_pid},$$}" "kill-pane -t $TMUX_PANE"
exit 1
