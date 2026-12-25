#!/bin/bash
# Compare fallback for a macOS runner setpgid EPERM (#858). Feeds compare_real
# a fake shell result. Does not run the guard.
set -euo pipefail
export LC_ALL=C

HERE="$(cd "$(dirname "$0")" && pwd)"
HC_GO_GUARD_COMPARE_LIB=1
# shellcheck source=test_go_guard_switch.sh
source "$HERE/test_go_guard_switch.sh"

work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT

fail_test() { printf 'FAIL %s\n' "$1" >&2; exit 1; }

SETPGID='2||plugins/harness-core/hooks/bash_command_guard.sh: child setpgid (8748 to 8748): Operation not permitted'
GO_DENY='2||bash command guard execution-output classification failed; refusing tool execution'
WANT_GO=$GO_DENY
calls=0
capture_shell() {
  calls=$((calls + 1))
  SHELL_RESULT=$WANT_SHELL
}
capture_go() { GO_RESULT=$WANT_GO; }

# Persistent setpgid, both sides deny: one retry, then pass, both texts shown.
WANT_SHELL=$SETPGID
fail=0
compare_real "equal deny" >"$work/out"
[[ "$calls" -eq 2 ]] || fail_test "equal deny calls=$calls, want one retry"
[[ "$fail" -eq 0 ]] || fail_test "equal decisions should pass"
grep -q '^ok   equal deny$' "$work/out" || fail_test "equal deny not ok"
# printf %q escapes spaces, so match the tokens that stay literal.
grep -F -q 'setpgid' "$work/out" || fail_test "shell text not printed"
grep -F -q 'execution-output' "$work/out" || fail_test "go text not printed"

# Same execution error, allow vs deny: still fail, still only one retry.
calls=0
fail=0
WANT_GO='0||'
compare_real "allow vs deny" >"$work/out"
[[ "$calls" -eq 2 ]] || fail_test "mismatch calls=$calls, want one retry"
[[ "$fail" -eq 1 ]] || fail_test "allow vs deny must fail"
grep -F -q 'setpgid' "$work/out" || fail_test "mismatch shell text not printed"
grep -F -q '0|allow' "$work/out" || fail_test "mismatch decisions not printed"

# First attempt errors, retry matches byte for byte: no decision fallback.
calls=0
fail=0
WANT_GO=$GO_DENY
capture_shell() {
  calls=$((calls + 1))
  if [[ "$calls" -eq 1 ]]; then SHELL_RESULT=$SETPGID; else SHELL_RESULT=$GO_DENY; fi
}
compare_real "retry clean" >"$work/out"
[[ "$calls" -eq 2 ]] || fail_test "retry clean calls=$calls"
[[ "$fail" -eq 0 ]] || fail_test "clean retry should pass"
grep -q '^ok   retry clean$' "$work/out" || fail_test "clean retry should be a byte match"

# A real refusal whose text differs is a decision. No retry, and it fails.
calls=0
fail=0
capture_shell() {
  calls=$((calls + 1))
  SHELL_RESULT='2||bash command guard other refusal'
}
compare_real "text mismatch" >"$work/out"
[[ "$calls" -eq 1 ]] || fail_test "decision text retried: calls=$calls"
[[ "$fail" -eq 1 ]] || fail_test "text mismatch must fail"

printf 'ok\n'
