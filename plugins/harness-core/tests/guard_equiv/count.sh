#!/bin/bash
# count.sh GUARD 'command' -> "grep=<n> pids=<n>"
# grep: calls logged by a PATH shim in front of the real grep.
# pids: process IDs consumed by one guard run without shims, read as the delta
#       of $$ of two trivial children (meaningful only in a PID namespace where
#       nothing else starts processes, i.e. the container; minus 1 for the probe).
# Both runs must allow the command (exit 0, empty stdout), else nothing is printed
# and the exit status is 1: a count from a failed run is not a count.
set -eu
G=$1; C=$2
W=$(mktemp -d)
mkdir "$W/shim" "$W/home"
REAL=$(command -v grep)
printf '#!/bin/sh\necho x >> "%s/log"\nexec "%s" "$@"\n' "$W" "$REAL" > "$W/shim/grep"
chmod +x "$W/shim/grep"
P=$(python3 -c 'import json,sys; print(json.dumps({"tool_name":"Bash","tool_input":{"command":sys.argv[1]},"hook_event_name":"PreToolUse","cwd":"/"}))' "$C")
: > "$W/log"
printf '%s' "$P" > "$W/payload"
rc=0
HOME="$W/home" PATH="$W/shim:$PATH" bash "$G" < "$W/payload" > "$W/out1" 2>/dev/null || rc=$?
[ "$rc" -eq 0 ] && [ ! -s "$W/out1" ] || { echo "shim run did not allow (exit $rc)" >&2; rm -rf "$W"; exit 1; }
n=$(wc -l < "$W/log" | tr -d ' ')
a=$(sh -c 'echo $$')
HOME="$W/home" bash "$G" < "$W/payload" > "$W/out2" 2>/dev/null || rc=$?
b=$(sh -c 'echo $$')
[ "$rc" -eq 0 ] && [ ! -s "$W/out2" ] || { echo "plain run did not allow (exit $rc)" >&2; rm -rf "$W"; exit 1; }
echo "grep=$n pids=$((b - a - 1))"
rm -rf "$W"
