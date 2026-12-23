#!/bin/bash
# Exercise the chichibu pipeline with a real Git failure before any log access.
set -euo pipefail
umask 077
base=$(mktemp -d /tmp/stage7b-diagnostic.XXXXXXXX)
trap 'rm -f "$base/stderr" "$base/progress"; rmdir "$base/report" "$base"' EXIT
rc=0
HOME="$base" python3 -IB -u "$(dirname "$0")/replay.py" \
    --dev 0000000000000000000000000000000000000000 \
    --build "$base/build" --fixture "$base/fixture" --out "$base/report" \
    2>"$base/stderr" | tee "$base/progress" >/dev/null || rc=$?
test "$rc" -eq 2
test ! -s "$base/progress"
cmp -s "$base/stderr" - <<'EXPECTED'
step=resolve-dev argv[0]=git rc=128
replay failed subprocess-failed
EXPECTED
