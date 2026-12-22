#!/bin/bash
# Peak RSS of each tiny guard on Linux via GNU time (fork+exec from a small C
# process, so the floor is time's own RSS, printed as the baseline).
# Run inside the container: rss_linux.sh RUNS BINARY...
set -eu
runs=$1
shift
deny='{"tool_input":{"command":"printenv HOME"}}'
for b in "$@"; do
    for _ in $(seq "$runs"); do
        printf '%s' "$deny" | /usr/bin/time -f %M "$b" 2>&1 >/dev/null
    done | sort -n | awk -v b="$(basename "$b")" '{a[NR]=$1} END {print b "\tmedian_maxrss_kib\t" a[int((NR+1)/2)]}'
done
printf 'baseline_true\tmaxrss_kib\t%s\n' "$( { /usr/bin/time -f %M true; } 2>&1)"
