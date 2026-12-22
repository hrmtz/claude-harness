#!/bin/bash
# Login shells, hooks and a pre-existing tmux server can have different PATHs.
if ! type -P tmux >/dev/null || ! type -P jq >/dev/null; then
  export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
fi
for _formation_tool in tmux jq; do
  type -P "$_formation_tool" >/dev/null || {
    echo "formation: $_formation_tool required on macOS (brew install $_formation_tool)" >&2
    return 8
  }
done
unset _formation_tool
