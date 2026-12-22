#!/bin/bash
# Follow-up probe: where grep -Iq stops looking for NULs, whether "." matches
# an invalid byte, and what grep -oE prints for invalid UTF-8 input.
d=$(mktemp -d)
for kib in 30 31 32 33 60 64 90 95 96 97 100 127 128 129; do
    { printf 'line\n'; head -c $((kib * 1024 - 5)) /dev/zero | tr '\0' 'x'; printf '\0\n'; } >"$d/f"
    grep -Iq . -- "$d/f" 2>/dev/null
    echo "nul_at_${kib}KiB rc=$?"
done
for kib in 30 32 33 96 97 128 129; do
    { head -c $((kib * 1024)) /dev/zero | tr '\0' '\n'; printf 'x\n\0\n'; } >"$d/g"
    grep -Iq . -- "$d/g" 2>/dev/null
    echo "blank_then_text_then_nul_${kib}KiB rc=$?"
done
printf '\xe9\n' >"$d/h"; grep -Iq . -- "$d/h"; echo "invalid_only rc=$?"
printf '\xe9\xe9\nx\n' >"$d/h"; grep -Iq . -- "$d/h"; echo "invalid_then_x rc=$?"
k='ghp_'"$(printf 'A%.0s' $(seq 36))"
printf '%s\ncaf\xe9\n' "$k" | grep -oE 'ghp_[a-zA-Z0-9]{30,}' >"$d/o" 2>"$d/e"; echo "match_then_invalid rc=$? out=$(wc -c <"$d/o") err=$(cat "$d/e")"
printf 'caf\xe9\n%s\n' "$k" | grep -oE 'ghp_[a-zA-Z0-9]{30,}' >"$d/o" 2>"$d/e"; echo "invalid_then_match rc=$? out=$(wc -c <"$d/o") err=$(cat "$d/e")"
printf 'caf\xe9 %s\n' "$k" | grep -oE 'ghp_[a-zA-Z0-9]{30,}' >"$d/o" 2>"$d/e"; echo "same_line rc=$? out=$(wc -c <"$d/o") err=$(cat "$d/e")"
printf 'caf\xe9\nplain\n' | grep -oE 'ghp_[a-zA-Z0-9]{30,}' >"$d/o" 2>"$d/e"; echo "invalid_nomatch rc=$? out=$(wc -c <"$d/o")"
rm -rf "$d"
