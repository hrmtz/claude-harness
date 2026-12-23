#!/bin/bash
# count.sh GUARD 'command' -> "grep=<n> pids=<n> exit=<rc>"
# grep: calls logged by a PATH shim in front of the real grep.
# pids: process IDs consumed by one guard run without shims, read as the delta
#       of $$ of two trivial children (meaningful only in a PID namespace where
#       nothing else starts processes, i.e. the container; minus 1 for the probe).
G=$1; C=$2
W=$(mktemp -d)
mkdir -p "$W/shim" "$W/home"
REAL=$(command -v grep)
printf '#!/bin/sh\necho x >> "%s/log"\nexec "%s" "$@"\n' "$W" "$REAL" > "$W/shim/grep"
chmod +x "$W/shim/grep"
P=$(python3 -c 'import json,sys; print(json.dumps({"tool_name":"Bash","tool_input":{"command":sys.argv[1]},"hook_event_name":"PreToolUse","cwd":"/"}))' "$C")
: > "$W/log"
printf '%s' "$P" > "$W/payload"
HOME="$W/home" PATH="$W/shim:$PATH" bash "$G" < "$W/payload" >/dev/null 2>&1
rc=$?
n=$(wc -l < "$W/log" | tr -d ' ')
a=$(sh -c 'echo $$')
HOME="$W/home" bash "$G" < "$W/payload" >/dev/null 2>&1
b=$(sh -c 'echo $$')
echo "grep=$n pids=$((b - a - 1)) exit=$rc"
rm -rf "$W"
