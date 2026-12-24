#!/bin/bash
# Exercise the chichibu pipeline with a real Git failure before any log access.
set -euo pipefail
umask 077
here=$(dirname "$0")
guide=$here/../REPLAY_CHICHIBU.md
# One Bash procedure for every kit. A copied commit silently changed the baseline once.
awk '
  /^```bash$/ { printing=1; blocks++; next }
  /^```$/ { printing=0 }
  printing { print }
  END { if (blocks != 1 || printing) exit 1 }
' "$guide" | /bin/bash -n
if grep -Eq '(^|[^[:xdigit:]])[[:xdigit:]]{40}([^[:xdigit:]]|$)' "$guide"; then exit 1; fi
grep -Fq 'dev=${DEV_HEAD:?' "$guide"
grep -Fq -- '--dev "$dev"' "$guide"
grep -Fq -- '--workers "$workers"' "$guide"
grep -Fq -- '--resume "$RESUME"' "$guide"
grep -Fq -- '--count-only --log-root "$logs"' "$guide"
grep -Fq 'link=$(find "$LOG_ROOT" -type l -print -quit' "$guide"
# Check the log failure labels and BOM boundary before testing the Git failure.
python3 -IB "$here/test_replay.py" Logs.test_malformed_log_diagnostics_are_fixed_labels_only \
    Logs.test_brain_bom_first_row_and_single_prefix
base=$(mktemp -d /tmp/stage7b-diagnostic.XXXXXXXX)
trap 'rm -f "$base/stderr" "$base/progress" "$base/workers"; rmdir "$base/report" "$base"' EXIT
rc=0
HOME="$base" python3 -IB "$here/replay.py" --workers 0 --count-only 2>"$base/workers" || rc=$?
test "$rc" -eq 2
grep -Fq -- '--workers must be positive' "$base/workers"
rc=0
HOME="$base" python3 -IB -u "$here/replay.py" \
    --dev 0000000000000000000000000000000000000000 \
    --build "$base/build" --fixture "$base/fixture" --out "$base/report" \
    --lane "$(if [ "$(uname -s)" = Darwin ]; then echo YL; else echo CH; fi)" \
    2>"$base/stderr" | tee "$base/progress" >/dev/null || rc=$?
test "$rc" -eq 2
test ! -s "$base/progress"
cmp -s "$base/stderr" - <<'EXPECTED'
step=resolve-dev argv[0]=git rc=128
replay failed subprocess-failed
EXPECTED
