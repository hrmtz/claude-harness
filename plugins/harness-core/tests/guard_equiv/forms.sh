#!/bin/bash
# forms.sh GUARD CMDFILE OUTFILE
# Builds SCRUBBED and DEOBF with the guard's own perl/sed text (copied verbatim),
# writes DEOBF to OUTFILE and prints "FORMS_OK <hit>", hit = which forms the
# catalog matches: S, D, SD or -. Any failing step exits 3 with no marker.
set -u
F=$1
CMD=$(cat "$2") || exit 3
lines=$(grep -n '^declare -a PATTERNS_REASONS=($' "$F") || exit 3
[ "$(printf '%s\n' "$lines" | wc -l)" -eq 1 ] || exit 3
start=${lines%%:*}
case $start in ''|*[!0-9]*) exit 3 ;; esac
end=$(awk -v s="$start" 'NR>s && /^\)$/ {print NR; exit}' "$F") || exit 3
case $end in ''|*[!0-9]*) exit 3 ;; esac
decl=$(sed -n "${start},${end}p" "$F") || exit 3
eval "$decl" || exit 3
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
    # a whole input to grep -c: no early exit, so no SIGPIPE on the writer
    n=$(echo "$v" | grep -cE "${P[@]/#/--regexp=}")
    rc=$?
    case $rc:$n in
        0:[1-9]*) hit+=$form ;;
        1:0) ;;
        *) exit 3 ;;
    esac
done
printf '%s' "$DEOBF" > "$3" || exit 3
echo "FORMS_OK ${hit:--}"
