#!/bin/bash
# Share the per-user lock with the Vast.ai follow-up hook and Stage 1 through replacement.
source "$(dirname "${BASH_SOURCE[0]}")/portable.sh"
mkdir -p "$HOME/.local/state/harness"
exec 9>>"$HOME/.local/state/harness/crontab.lock"
h_flock -x 9 0 || { echo "error: crontab edit in progress" >&2; exit 1; }
