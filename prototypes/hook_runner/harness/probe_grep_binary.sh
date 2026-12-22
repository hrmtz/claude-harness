#!/bin/bash
# How `grep -Iq . FILE` (the guard's body-file text check) treats NULs,
# invalid UTF-8 and blank files in this container. Run inside the container.
d=$(mktemp -d)
printf 'hello\n' >"$d/text"
printf '\n\n\n' >"$d/blank"
printf '' >"$d/empty"
printf 'a\0b\n' >"$d/nul_early"
{ printf 'line\n'; head -c 40000 /dev/zero | tr '\0' 'x'; printf '\n\0\n'; } >"$d/nul_40k"
{ printf 'line\n'; head -c 200000 /dev/zero | tr '\0' 'x'; printf '\n\0\n'; } >"$d/nul_200k"
{ printf 'line\n'; head -c 2000000 /dev/zero | tr '\0' 'x'; printf '\n\0\n'; } >"$d/nul_2m"
printf 'caf\xe9\n' >"$d/latin1_only"
printf 'ok\ncaf\xe9\n' >"$d/latin1_second"
printf '\n\ncaf\xe9\n' >"$d/latin1_after_blank"
{ head -c 200000 /dev/zero | tr '\0' '\n'; printf 'x\n'; } >"$d/text_after_200k_newlines"
for f in text blank empty nul_early nul_40k nul_200k nul_2m latin1_only latin1_second latin1_after_blank text_after_200k_newlines; do
    grep -Iq . -- "$d/$f" 2>/dev/null
    echo "$f rc=$?"
done
rm -rf "$d"
