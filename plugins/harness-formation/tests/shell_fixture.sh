# Source with the test's temporary directory before tmux snapshots the environment.
unset TMUX TMUX_PANE
export HOME="${1:?fixture directory required}" HISTFILE=/dev/null SHELL=/bin/bash TMUX_TMPDIR="$1"
