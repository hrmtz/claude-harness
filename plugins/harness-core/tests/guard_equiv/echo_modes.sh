#!/bin/bash
# echo_modes.sh: the single catalog pass must see every line guard_match sees,
# whatever echo does (xpg_echo, POSIX mode, `\c`, a lone -n). Prints one line
# per (S, D) pair where "any guard_match hit" and the single pass disagree in
# the unsafe direction (a guard_match hit the single pass missed), then "ok N"
# or exits 1. Run under each mode: plain, `shopt -s xpg_echo` (set via
# BASHOPTS on bash >= 4.1), POSIXLY_CORRECT=1.
[ "${XPG:-}" = 1 ] && shopt -s xpg_echo
pats=('^abc$' '^-n$' '^x\\y$' '^a	b$' '^$' 'c$' '^d' 'zz' '^abc.?def$' '^-e$')
inputs=('abc' 'abc\c' 'x\y' 'x\\y' 'a\tb' '-n' '-e' '-n -e' 'abc\ndef' 'c\cd' '' 'zz\c' $'abc\ndef' 'd\c')
gm() { echo "$1" | grep -qE -- "$2"; }
n=0; bad=0
for s in "${inputs[@]}"; do
    for d in "${inputs[@]}"; do
        n=$((n + 1))
        old=1
        for p in "${pats[@]}"; do
            gm "$s" "$p" || gm "$d" "$p"
            [ $? -eq 0 ] && { old=0; break; }
        done
        if [ "${FORM:-}" = printf ]; then  # known-wrong form, to show the check bites
            printf '%s\n' "$s" "$d" | grep -qE "${pats[@]/#/-e}"
        else
            { echo "$s"; echo; echo "$d"; } | grep -qE "${pats[@]/#/-e}"
        fi
        new=$?
        if [ "$old" -eq 0 ] && [ "$new" -ne 0 ]; then
            printf 'MISS S=%q D=%q\n' "$s" "$d"; bad=1
        fi
    done
done
[ "$bad" -eq 0 ] && echo "ok $n" || exit 1
