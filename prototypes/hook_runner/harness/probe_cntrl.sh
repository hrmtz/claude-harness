#!/bin/bash
# Which code points does bash's `[[ $x =~ ^([^[:cntrl:]]|$'\t')*$ ]]` reject in
# C.UTF-8? (#487 meta-allow shape). Prints the rejected ones (container only).
export LC_ALL=C.UTF-8
for cp in $(seq 0 1 255) 1564 5760 6158 8203 8204 8205 8206 8207 8232 8233 8234 8238 8239 8287 8288 8294 8297 \
          12288 55295 57344 63743 65279 65529 65532 65533 917505 917631 983040 1114109; do
    [ "$cp" -eq 0 ] && continue
    printf -v ch "\\U$(printf '%08x' "$cp")"
    x="ls${ch}x"
    [[ "$x" =~ ^([^[:cntrl:]]|$'\t')*$ ]] || printf '%04x ' "$cp"
done
echo
for b in '\x80' '\xff' '\xc3' '\xed\xa0\x80'; do
    printf -v x "ls$b"
    [[ "$x" =~ ^([^[:cntrl:]]|$'\t')*$ ]] && echo "invalid $b accepted" || echo "invalid $b rejected"
done
