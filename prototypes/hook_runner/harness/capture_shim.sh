#!/bin/bash
# Stand-in for bash_command_guard.sh in the container's throwaway repo copy.
# Each call of the existing guard tests is answered by today's guard (renamed
# bash_command_guard.real.sh, run unchanged) and, on the same stdin, working
# directory and environment, by harness-check. Only today's answer goes back
# to the test. Absolute paths: some tests put failing stand-ins first on PATH.
#
# harness-check starts first, in its own session, so it neither slows the
# old run the test times nor dies when a test kills the guard's group; a
# call whose old run is killed leaves old.rc missing, which fails the gate
# unless pinned. With stand-in tools first on PATH ("standin" marker) harness-check
# answers twice: in the same environment (new.*) and with the fault
# faults.py derives from those files (new_fault.*).
d=/work/capture/$(/usr/bin/date +%s%N)-$$
/usr/bin/mkdir -p "$d"
# The started list: summarize.py requires every listed call's files.
printf '%s\t%s\n' "${d##*/}" "$(/usr/bin/cat /work/capture/.current_test 2>/dev/null)" >>/work/capture/started.tsv
/usr/bin/cat >"$d/stdin"
/usr/bin/env -0 >"$d/env"
printf '%s' "$PWD" >"$d/cwd"
/usr/bin/cat /work/capture/.current_test >"$d/test" 2>/dev/null
first=${PATH%%:*}
fault=
case $first in
    /usr/local/sbin|/usr/local/bin|/usr/sbin|/usr/bin|/sbin|/bin|'') ;;
    *)
        : >"$d/standin"
        /usr/bin/mkdir -p "$d/stubs"
        /usr/bin/find "$first" -maxdepth 1 -type f -size -64k -exec /usr/bin/cp -p {} "$d/stubs/" \; 2>/dev/null
        fault=$(/usr/bin/python3 -I /repo/prototypes/hook_runner/harness/faults.py "$d/stubs" 2>"$d/fault.err")
        printf '%s' "$?" >"$d/fault.rc"
        printf '%s' "$fault" >"$d/fault"
        ;;
esac
# A new session, so a test that kills the guard's process group leaves this run alone.
/usr/bin/python3 -c 'import os, sys; os.setsid(); os.execv(sys.argv[1], sys.argv[1:])' /bin/bash -c '
    answer() {  # side [fault]
        HARNESS_CHECK_FAULT=$2 /work/bin/harness-check explain <"$d/stdin" >"$d/$1.explain" 2>/dev/null
        HARNESS_CHECK_FAULT=$2 /work/bin/harness-check bash-guard <"$d/stdin" >"$d/$1.out" 2>"$d/$1.err"
        printf "%s" "$?" >"$d/$1.rc.tmp" && /usr/bin/mv "$d/$1.rc.tmp" "$d/$1.rc"
    }
    d=$1
    answer new ""
    [ -e "$d/standin" ] && [ "$(/usr/bin/cat "$d/fault.rc")" = 0 ] && answer new_fault "$2"
    exit 0
' _ "$d" "$fault" </dev/null >/dev/null 2>&1 &
real="$(/usr/bin/dirname "$0")/bash_command_guard.real.sh"
/bin/bash "$real" "$@" <"$d/stdin" >"$d/old.out" 2>"$d/old.err"
rc=$?
printf '%s' "$rc" >"$d/old.rc"
/usr/bin/cat "$d/old.out"
/usr/bin/cat "$d/old.err" >&2
exit "$rc"
