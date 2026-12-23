#!/bin/bash
# forms.sh GUARD CMDFILE -> prints which form the catalog matches: "S", "D", "SD" or "-".
# SCRUBBED/DEOBF are built with the guard's own perl/sed text (copied verbatim).
F=$1
CMD=$(cat "$2")
start=$(grep -n '^declare -a PATTERNS_REASONS=($' "$F" | cut -d: -f1)
end=$(awk -v s="$start" 'NR>s && /^\)$/ {print NR; exit}' "$F")
eval "$(sed -n "${start},${end}p" "$F")"
SCRUBBED=$(perl -0777 -pe '
        s/(--?(?:m|message|b|body|title))\s+"(?:[^"\\]|\\.)*"/${1} _MSG_REDACTED_/g;
        s/(--?(?:m|message|b|body|title))\s+'\''(?:[^'\''\\]|\\.)*'\''/${1} _MSG_REDACTED_/g;
    ' <<< "$CMD")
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
')
pat() { printf '%s\n' "${PATTERNS_REASONS[@]%%:::*}"; }
out=""
echo "$SCRUBBED" | grep -qE -f <(pat) && out+=S
echo "$DEOBF" | grep -qE -f <(pat) && out+=D
printf '%s\n' "${out:--}"
# DEOBF text for the twin case, NUL-separated after the marker line
printf '%s' "$DEOBF" > "$2.deobf"
