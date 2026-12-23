#!/bin/bash
# forms.sh GUARD CMDFILE OUTFILE
# Builds SCRUBBED and DEOBF with the guard's own perl/sed text (copied verbatim),
# writes DEOBF to OUTFILE and prints "FORMS_OK <hit>", hit = which forms the
# catalog matches: S, D, SD or -. Any failing step exits non-zero, no marker.
set -u
F=$1
CMD=$(cat "$2") || exit 3
start=$(grep -n '^declare -a PATTERNS_REASONS=($' "$F" | cut -d: -f1) || exit 3
end=$(awk -v s="$start" 'NR>s && /^\)$/ {print NR; exit}' "$F") || exit 3
[ -n "$start" ] && [ -n "$end" ] || exit 3
eval "$(sed -n "${start},${end}p" "$F")" || exit 3
[ "${#PATTERNS_REASONS[@]}" -gt 0 ] || exit 3
SCRUBBED=$(perl -0777 -pe '
        s/(--?(?:m|message|b|body|title))\s+"(?:[^"\\]|\\.)*"/${1} _MSG_REDACTED_/g;
        s/(--?(?:m|message|b|body|title))\s+'\''(?:[^'\''\\]|\\.)*'\''/${1} _MSG_REDACTED_/g;
    ' <<< "$CMD") || exit 3
DEOBF=$(echo "$SCRUBBED" | sed -E '
    s/\$\{IFS\}/ /g;
    s/\$IFS([^A-Za-z0-9_]|$)/ \1/g;
    s/\\0?56/./g;
    s/\\x2[eE]/./g;
    s/\$\{[A-Za-z_][A-Za-z0-9_]*:?[-=+]([^}]*)\}/\1/g;
    s/\$\{[A-Za-z_][A-Za-z0-9_]*\}//g;
    s/\$'\''//g;
    s/\$"//g;
    s/['\''"]//g;
') || exit 3
P=("${PATTERNS_REASONS[@]%%:::*}")
hit=""
for form in S D; do
    if [ "$form" = S ]; then v=$SCRUBBED; else v=$DEOBF; fi
    echo "$v" | grep -qE "${P[@]/#/-e}"
    case $? in
        0) hit+=$form ;;
        1) ;;
        *) exit 3 ;;
    esac
done
printf '%s' "$DEOBF" > "$3" || exit 3
echo "FORMS_OK ${hit:--}"
