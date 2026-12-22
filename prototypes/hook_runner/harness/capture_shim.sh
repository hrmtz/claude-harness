#!/bin/bash
# Stand-in for bash_command_guard.sh in the container's throwaway repo copy.
# Each call of the existing guard tests is answered by today's guard (renamed
# bash_command_guard.real.sh, run unchanged) and, on the same stdin, working
# directory and environment, by harness-check. Only today's answer goes back
# to the test. Absolute paths: some tests put failing stand-ins first on PATH.
#
# harness-check starts first, in its own session, so it neither slows the
# old run the test times nor dies when a test kills the guard's group; a
# call whose old run is killed still leaves a record with old.rc missing,
# which collect_capture.py reports. Stand-in tools first on PATH become
# harness-check faults through faults.py, which reads only those files.
d=/work/capture/$(/usr/bin/date +%s%N)-$$
/usr/bin/mkdir -p "$d"
/usr/bin/cat >"$d/stdin"
/usr/bin/env -0 >"$d/env"
printf '%s' "$PWD" >"$d/cwd"
/usr/bin/cat /work/capture/.current_test >"$d/test" 2>/dev/null
first=${PATH%%:*}
fault=
case $first in
    /usr/local/sbin|/usr/local/bin|/usr/sbin|/usr/bin|/sbin|/bin|'') ;;
    *)
        /usr/bin/mkdir -p "$d/stubs"
        /usr/bin/find "$first" -maxdepth 1 -type f -size -64k -exec /usr/bin/cp -p {} "$d/stubs/" \; 2>/dev/null
        fault=$(/usr/bin/python3 -I /repo/prototypes/hook_runner/harness/faults.py "$d/stubs" 2>"$d/fault.err")
        printf '%s' "$?" >"$d/fault.rc"
        printf '%s' "$fault" >"$d/fault"
        ;;
esac
# A new session, so a test that kills the guard's process group leaves this run alone.
HARNESS_CHECK_FAULT=$fault /usr/bin/python3 -c 'import os, sys; os.setsid(); os.execv(sys.argv[1], sys.argv[1:])' /bin/bash -c '
    /work/bin/harness-check bash-guard <"$1/stdin" >"$1/new.out" 2>"$1/new.err"
    printf "%s" "$?" >"$1/new.rc.tmp" && /usr/bin/mv "$1/new.rc.tmp" "$1/new.rc"
    /work/bin/harness-check explain <"$1/stdin" >"$1/new.explain" 2>/dev/null
' _ "$d" </dev/null >/dev/null 2>&1 &
real="$(/usr/bin/dirname "$0")/bash_command_guard.real.sh"
/bin/bash "$real" "$@" <"$d/stdin" >"$d/old.out" 2>"$d/old.err"
rc=$?
printf '%s' "$rc" >"$d/old.rc"
/usr/bin/cat "$d/old.out"
/usr/bin/cat "$d/old.err" >&2
exit "$rc"
