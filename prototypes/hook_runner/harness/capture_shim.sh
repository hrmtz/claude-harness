#!/bin/bash
# Stand-in for bash_command_guard.sh in the container's throwaway repo copy.
# Each call of the existing guard tests is answered by today's guard (renamed
# bash_command_guard.real.sh, run unchanged) and, on the same stdin, working
# directory and environment, by harness-check. Only today's answer goes back
# to the test. Absolute paths: some tests put failing stand-ins first on PATH.
d=/work/capture/$(/usr/bin/date +%s%N)-$$
/usr/bin/mkdir -p "$d"
/usr/bin/cat >"$d/stdin"
/usr/bin/env -0 >"$d/env"
printf '%s' "$PWD" >"$d/cwd"
real="$(/usr/bin/dirname "$0")/bash_command_guard.real.sh"
/bin/bash "$real" "$@" <"$d/stdin" >"$d/old.out" 2>"$d/old.err"
printf '%s' "$?" >"$d/old.rc"
/work/bin/harness-check bash-guard <"$d/stdin" >"$d/new.out" 2>"$d/new.err"
printf '%s' "$?" >"$d/new.rc"
/work/bin/harness-check explain <"$d/stdin" >"$d/new.explain" 2>/dev/null
/usr/bin/cat "$d/old.out"
/usr/bin/cat "$d/old.err" >&2
exit "$(/usr/bin/cat "$d/old.rc")"
