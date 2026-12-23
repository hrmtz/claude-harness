#!/bin/bash
# echo_modes.sh: the single catalog pass must see every line guard_match sees,
# whatever echo does (xpg_echo, POSIX mode, `\c`, a lone -n). Prints one line
# per (S, D) pair where "any guard_match hit" and the single pass disagree in
# the unsafe direction (a guard_match hit the single pass missed), then "ok N"
# or exits 1. Any grep status other than 0/1 stops it with exit 2. Run under
# each mode: plain, XPG=1 (shopt -s xpg_echo), POSIXLY_CORRECT=1; FORM=printf
# runs the earlier, known-wrong printf form to show the check bites.
[ "${XPG:-}" = 1 ] && shopt -s xpg_echo
pats=('^abc$' '^-n$' '^x\\y$' '^a	b$' '^$' 'c$' '^d' 'zz' '^abc.?def$' '^-e$')
inputs=('abc' 'abc\c' 'x\y' 'x\\y' 'a\tb' '-n' '-e' '-n -e' 'abc\ndef' 'c\cd' '' 'zz\c' $'abc\ndef' 'd\c')
gm() {
    echo "$1" | grep -qE -- "$2"
    case $? in 0) return 0 ;; 1) return 1 ;; *) echo "grep failed in guard_match form" >&2; exit 2 ;; esac
}
n=0; bad=0
for s in "${inputs[@]}"; do
    for d in "${inputs[@]}"; do
        n=$((n + 1))
        old=1
        for p in "${pats[@]}"; do
            if gm "$s" "$p" || gm "$d" "$p"; then old=0; break; fi
        done
        # the guard's own line, with its patterns
        if [ "${FORM:-}" = printf ]; then
            printf '%s\n' "$s" "$d" | grep -qE "${pats[@]/#/--regexp=}"; rc=("${PIPESTATUS[@]}")
        else
            { echo "$s"; echo; echo "$d"; } 2>/dev/null | grep -qE "${pats[@]/#/--regexp=}"; rc=("${PIPESTATUS[@]}")
        fi
        case "${rc[1]}:${rc[0]}" in
            1:0) new=1 ;;
            0:*|1:*) new=0 ;;
            *) echo "grep failed in single-pass form" >&2; exit 2 ;;
        esac
        if [ "$old" -eq 0 ] && [ "$new" -ne 0 ]; then
            printf 'MISS S=%q D=%q\n' "$s" "$d"; bad=1
        fi
    done
done
[ "$bad" -eq 0 ] && echo "ok $n" || exit 1
