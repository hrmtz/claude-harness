#!/usr/bin/env bash
export FORMATION_TEST_FIXTURE=1 FORMATION_TEST_OPERATOR=1  # fixture state only; see mailbox_identity_registry (#335)
# Regression tests for gh #232 mailbox unread context advisory.

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="$HERE/../bin/formation"
HOOK="$HERE/../hooks/mailbox_unread_advisor.sh"
PASS=0
FAIL=0
ok()  { PASS=$((PASS+1)); printf 'ok - %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf 'bad - %s\n' "$1"; }

TEST_TMP="$(mktemp -d)" || exit 1
trap 'rm -rf "${TEST_TMP:?}"' EXIT
export HOME="$TEST_TMP/home"
export FORMATION_HOME="$TEST_TMP/formation-home"
export FORMATION_MAILBOX="$TEST_TMP/mailbox/log.jsonl"
export FORMATION_SELF="tester"
export XDG_RUNTIME_DIR="$TEST_TMP/runtime"
mkdir -p "$HOME" "$(dirname "$FORMATION_MAILBOX")" "$XDG_RUNTIME_DIR"

# Standalone identity path: never inherit the invoking test pane.
unset TMUX TMUX_PANE

FAKE_BIN="$TEST_TMP/bin"
mkdir -p "$FAKE_BIN"
ln -s "$BIN" "$FAKE_BIN/formation"
REAL_PATH="$PATH"
export PATH="$FAKE_BIN:$REAL_PATH"

cat >"$FORMATION_MAILBOX" <<'EOF'
{"seq":9,"ts":"2026-07-27T09:14:03Z","from":"worker-c","to":"tester","body":"second"}
{"seq":8,"ts":"2026-07-27T09:13:03Z","from":"worker-b","to":"someone-else","body":"other"}
{"seq":7,"ts":"2026-07-27T09:12:03Z","from":"worker-a","to":"tester","body":"first"}
EOF
mkdir -p "$(dirname "$FORMATION_MAILBOX")/cursor"
CURSOR="$(dirname "$FORMATION_MAILBOX")/cursor/tester.txt"
printf '5\n' >"$CURSOR"
CURSOR_BEFORE="$(cksum "$CURSOR")"

COUNT_OUT="$(formation inbox --count)"
CURSOR_AFTER="$(cksum "$CURSOR")"
if [[ "$COUNT_OUT" == "2 9 2026-07-27T09:12:03Z" ]]; then
  ok "inbox --count reports unread count, max seq, and oldest timestamp"
else
  bad "inbox --count output [$COUNT_OUT]"
fi
if [[ "$CURSOR_BEFORE" == "$CURSOR_AFTER" ]]; then
  ok "inbox --count leaves cursor byte-identical"
else
  bad "inbox --count changed cursor"
fi

# No tmux badge mutation is attempted on the standalone path.
if ! find "$FORMATION_HOME" -type f -name '*mail_pending*' -print -quit |
     grep -q .; then
  ok "inbox --count leaves badge state untouched"
else
  bad "inbox --count created badge state"
fi

printf '9\n' >"$CURSOR"
ZERO_OUT="$(formation inbox --count)"
if [[ "$ZERO_OUT" == "0 0 -" ]]; then
  ok "inbox --count reports zero unread"
else
  bad "zero unread output [$ZERO_OUT]"
fi

# Re-open the two fixture rows for hook cooldown tests.
printf '5\n' >"$CURSOR"
START='{"hook_event_name":"SessionStart","session_id":"issue-232-start"}'
printf '%s\n' '📬 formation inbox 2 件未読 (最古 2026-07-27T09:12:03Z) — `formation inbox` で読むこと (advisory、gh claude-harness#232)' >"$TEST_TMP/expected"
if bash "$HOOK" <<<"$START" >"$TEST_TMP/out" 2>"$TEST_TMP/err" &&
   cmp -s "$TEST_TMP/expected" "$TEST_TMP/out" && [[ ! -s "$TEST_TMP/err" ]] &&
   bash "$HOOK" <<<"$START" >"$TEST_TMP/out" && [[ ! -s "$TEST_TMP/out" ]] &&
   [[ "$(cksum "$CURSOR")" == "$CURSOR_BEFORE" ]]; then
  ok "SessionStart prints the exact reminder once and leaves the cursor alone"
else
  bad "SessionStart bytes, cooldown, exit status or cursor changed"
fi

state="$XDG_RUNTIME_DIR/claude-mailbox-advisor"
if bash "$HOOK" <<<'{"session_id":"eventless"}' >"$TEST_TMP/out" &&
   jq -e '.hookSpecificOutput.hookEventName == "UserPromptSubmit"' "$TEST_TMP/out" >/dev/null &&
   [[ -s "$state/eventless" ]] &&
   bash "$HOOK" <<<'{"hook_event_name":"SessionStart","session_id":"a\tb\nc"}' >"$TEST_TMP/out" &&
   cmp -s "$TEST_TMP/expected" "$TEST_TMP/out" && [[ -s "$state/a_b_c" ]]; then
  ok "missing events and escaped session IDs keep their own state files"
else
  bad "event and session fields shifted"
fi

PAYLOAD='{"hook_event_name":"UserPromptSubmit","session_id":"issue-232-test"}'
FIRST_HOOK="$(printf '%s' "$PAYLOAD" | bash "$HOOK")"
if printf '%s' "$FIRST_HOOK" |
   jq -e '.hookSpecificOutput.additionalContext | contains("件未読")' \
     >/dev/null 2>&1; then
  ok "hook injects unread additionalContext"
else
  bad "hook first injection missing [$FIRST_HOOK]"
fi

SECOND_HOOK="$(printf '%s' "$PAYLOAD" | bash "$HOOK")"
if [[ -z "$SECOND_HOOK" ]]; then
  ok "hook suppresses duplicate during cooldown"
else
  bad "hook repeated during cooldown [$SECOND_HOOK]"
fi

printf '%s\n' \
  '{"seq":10,"ts":"2026-07-27T09:15:03Z","from":"worker-d","to":"tester","body":"new"}' \
  >>"$FORMATION_MAILBOX"
THIRD_HOOK="$(printf '%s' "$PAYLOAD" | bash "$HOOK")"
if printf '%s' "$THIRD_HOOK" |
   jq -e '.hookSpecificOutput.additionalContext | contains("3 件未読")' \
     >/dev/null 2>&1; then
  ok "new max seq bypasses cooldown"
else
  bad "new max seq did not inject [$THIRD_HOOK]"
fi

# --- PostToolUse (gh #282 gap A: busy orchestrator, tool 境界注入) ---------
printf '5\n' >"$CURSOR"
PTU_PAYLOAD='{"hook_event_name":"PostToolUse","session_id":"issue-282-ptu"}'
PTU_FIRST="$(printf '%s' "$PTU_PAYLOAD" | bash "$HOOK")"
if printf '%s' "$PTU_FIRST" |
   jq -e '.hookSpecificOutput
          | (.hookEventName == "PostToolUse")
            and (.additionalContext | contains("件未読"))' \
     >/dev/null 2>&1; then
  ok "PostToolUse injects PostToolUse-shaped additionalContext"
else
  bad "PostToolUse first injection missing [$PTU_FIRST]"
fi

printf '%s\n' \
  '{"seq":11,"ts":"2026-07-27T09:16:03Z","from":"worker-e","to":"tester","body":"newer"}' \
  >>"$FORMATION_MAILBOX"
PTU_THROTTLED="$(printf '%s' "$PTU_PAYLOAD" | bash "$HOOK")"
if [[ -z "$PTU_THROTTLED" ]]; then
  ok "PostToolUse probe throttle suppresses immediate re-probe"
else
  bad "PostToolUse throttle leaked [$PTU_THROTTLED]"
fi

PTU_FRESH="$(printf '%s' "$PTU_PAYLOAD" |
  FORMATION_MAILBOX_ADVISOR_PROBE_INTERVAL=0 bash "$HOOK")"
if printf '%s' "$PTU_FRESH" |
   jq -e '.hookSpecificOutput.additionalContext | contains("件未読")' \
     >/dev/null 2>&1; then
  ok "PostToolUse new max seq injects once throttle window passes"
else
  bad "PostToolUse new seq did not inject [$PTU_FRESH]"
fi

MISSING_HOME="$TEST_TMP/missing-home"
mkdir -p "$MISSING_HOME"
ABSENT_OUT="$(
  printf '%s' "$PAYLOAD" |
    HOME="$MISSING_HOME" PATH="$TEST_TMP/no-formation" \
      /bin/bash "$HOOK" 2>/dev/null
)"
ABSENT_RC=$?
if [[ "$ABSENT_RC" -eq 0 && -z "$ABSENT_OUT" ]]; then
  ok "absent formation CLI fails open silently"
else
  bad "absent formation CLI rc=$ABSENT_RC output=[$ABSENT_OUT]"
fi

printf '%s ok, %s bad\n' "$PASS" "$FAIL"
[[ "$FAIL" -eq 0 ]]
