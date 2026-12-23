#!/bin/bash
set -euo pipefail
umask 077
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$(dirname "$0")/../../.."
[[ -x scripts/agent-session-backup && -x scripts/backup_jsonl_to_r2.sh ]]
source plugins/harness-core/lib/portable.sh
exec 9<scripts/agent-session-backup
h_flock -s 9 0
exec 9<&-
git diff --quiet HEAD -- scripts/ops/stage1 scripts/agent-session-backup scripts/backup_jsonl_to_r2.sh plugins/harness-core/lib/portable.sh
git rev-parse HEAD
for tool in age sops python3 git; do command -v "$tool"; done
python3 -I -c 'import sqlite3, sys; assert sys.version_info >= (3, 9) and hasattr(sqlite3.Connection, "backup")'
case "$(uname -s)" in
  Darwin)
    for tool in perl plutil launchctl; do command -v "$tool"; done
    if ! command -v rclone; then command -v brew; echo 'rclone=absent'; exit 0; fi ;;
  Linux)
    for tool in rclone pg_dump pg_restore createdb dropdb; do command -v "$tool"; done
    /usr/bin/python3 -I -c 'import sys; assert sys.version_info >= (3, 9)'
    [[ -x "/usr/bin/timeout" && -x "/usr/bin/flock" ]]
    h="$HOME/projects/hippocampus-mcp"
    [[ -x $h/.venv/bin/hippocampus && -r $h/config/diary_formation.env ]]
    "$h/.venv/bin/python3" -I -c 'import anthropic, psycopg2, sys; assert sys.version_info >= (3, 11)'
    pg_dump --version
    pg_restore --version ;;
  *) exit 2 ;;
esac
rclone version
echo 'tools=ok'
