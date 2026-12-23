#!/bin/bash
# Send this file on stdin from the coordinator. No secrets or shell profiles.
set -euo pipefail
umask 077
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
[[ $(uname -s) == Darwin && $HOME == "/Users/$(id -un)" ]]
case "$1" in
  tools)
    [[ $2 =~ ^[0-9a-f]{40}$ ]]
    root="$HOME/projects/claude-harness"
    deploy="$HOME/.local/share/agent-session-backup/stage1"
    [[ ! -e $deploy ]]
    git -C "$root" fetch origin dev
    git -C "$root" merge-base --is-ancestor "$2" origin/dev
    git -C "$root" worktree add --detach "$deploy" "$2"
    exec /bin/bash "$deploy/scripts/ops/stage1/tools.sh" ;;
  install-rclone)
    if command -v rclone >/dev/null; then exit 2; fi
    brew install rclone
    exec /bin/bash "$HOME/.local/share/agent-session-backup/stage1/scripts/ops/stage1/tools.sh" ;;
  remove-rclone)
    exec brew uninstall rclone ;;
  *) exit 2 ;;
esac
