#!/bin/bash
# Go guard switch in the dispatcher (#788). Every line of the fallback contract:
# with the switch on, a missing or changed binary, a crash, a signal, the
# deadline, another exit status or unknown output discards Go's answer, logs one
# reason line and runs the shell guard on the same, complete input. Only the
# known answer forms pass through. Runs under macOS /bin/bash 3.2 and Linux.
# With HC_REAL_BIN pointing at a built harness-check, the real binary must
# answer byte for byte like the real shell guard for each CLI shape, Monitor
# included (#525). If the shell run dies with bash's setpgid EPERM (#858),
# that is an execution error, not a decision: retry the shell once, and if it
# still errors compare rc and allow/deny and print both texts.
set -euo pipefail
export LC_ALL=C

# Sourced by test_go_guard_switch_setpgid.sh (HC_GO_GUARD_COMPARE_LIB=1).
fail=0
check() {
  if [[ "$2" == "$3" ]]; then printf 'ok   %s\n' "$1"; else
    printf 'FAIL %s\n  expected: %q\n  actual:   %q\n' "$1" "$2" "$3"; fail=1; fi
}
# Bash itself failed to run the guard (macOS runner setpgid EPERM). A guard
# decision never carries this diagnostic.
shell_execution_error() {
  case "$1" in
    *"child setpgid"*"Operation not permitted"*) return 0 ;;
    *) return 1 ;;
  esac
}
# rc 0 is allow, rc 2 is deny. The message text is not part of the decision.
guard_decision() {
  local rc
  rc=${1%%|*}
  case "$rc" in
    0) printf '%s' '0|allow' ;;
    2) printf '%s' '2|deny' ;;
    *) printf '%s' "${rc}|other" ;;
  esac
}
# capture_shell sets SHELL_RESULT. An execution error retries that once.
# capture_go then sets GO_RESULT, so a following log check sees the Go run.
compare_real() {
  local name="$1" shell go ds dg
  capture_shell
  shell=$SHELL_RESULT
  if shell_execution_error "$shell"; then
    capture_shell
    shell=$SHELL_RESULT
  fi
  capture_go
  go=$GO_RESULT
  if shell_execution_error "$shell"; then
    ds=$(guard_decision "$shell")
    dg=$(guard_decision "$go")
    if [[ "$ds" == "$dg" ]]; then
      printf 'ok   %s\n  shell execution error; decisions match (%s)\n  shell: %q\n  go:    %q\n' \
        "$name" "$ds" "$shell" "$go"
    else
      printf 'FAIL %s\n  decisions: shell %s go %s\n  shell: %q\n  go:    %q\n' \
        "$name" "$ds" "$dg" "$shell" "$go"
      fail=1
    fi
  else
    check "$name" "$shell" "$go"
  fi
}
if [[ "${HC_GO_GUARD_COMPARE_LIB:-}" == 1 ]]; then
  return 0
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
SOURCE_HOOK="$HERE/../bin/harness-hook"
FIXTURE="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$FIXTURE"' EXIT

CORE="$FIXTURE/repo/plugins/harness-core"
FAKE_HOME="$FIXTURE/home"
mkdir -p "$CORE/bin" "$CORE/hooks" "$FAKE_HOME/.config/harness/enable" "$FAKE_HOME/.local/libexec/claude-harness"
cp "$SOURCE_HOOK" "$CORE/bin/harness-hook"
printf '%s\n' harness-core/hooks/bash_command_guard.sh >"$CORE/bin/harness-hook-gated"
# The stand-in shell guard reports how many input bytes it read.
printf '%s\n' '#!/bin/bash' 'n=$(wc -c | tr -d " ")' 'printf "shell read %s\n" "$n" >&2' 'exit 2' \
  >"$CORE/hooks/bash_command_guard.sh"
SOURCES="bash_command_guard.sh credential_file_read_guard.sh credential_patterns.sh guard_heredocs.py lib.sh"
for name in $SOURCES; do [[ -e "$CORE/hooks/$name" ]] || printf '# %s\n' "$name" >"$CORE/hooks/$name"; done
SWITCH="$FAKE_HOME/.config/harness/enable/go_guard"
BIN="$FAKE_HOME/.local/libexec/claude-harness/harness-check"
LOG="$FAKE_HOME/.claude/state/hook_logs/hooks.log"
case "$OSTYPE" in darwin*) OS=darwin ;; *) OS=linux ;; esac
case "$HOSTTYPE" in arm64|aarch64) ARCH=arm64 ;; *) ARCH=amd64 ;; esac
PAYLOAD='{"tool_name":"Bash","tool_input":{"command":"ls"},"hook_event_name":"PreToolUse"}'
INPUT_BYTES=${#PAYLOAD}

# shellcheck source=../lib/portable.sh
source "$HERE/../lib/portable.sh"
sha() { h_sha256 "$1"; }
pin() { printf '%s  %s-%s\n' "$(sha "$BIN")" "$OS" "$ARCH" >"$CORE/bin/harness-check.sha256"; }
sources() {  # what a binary built from the fixture's guard sources prints
  local name
  for name in $SOURCES; do printf '%s  %s\n' "$(sha "$CORE/hooks/$name")" "$name"; done
}
fake() {  # fake <sh body> [sources body]: a stand-in harness-check, pinned
  sources >"$FIXTURE/sources.txt"
  printf '%s\n' '#!/bin/sh' \
    "if [ \"\$1\" = sources ]; then ${2:-cat '$FIXTURE/sources.txt'}; exit; fi" "$1" >"$BIN"
  chmod 755 "$BIN"
  pin
}
run() {  # sets RC OUT ERR MS; the payload is the dispatcher's stdin
  local start end
  rm -f "$LOG"
  start=$(python3 -c 'import time; print(time.monotonic())')
  RC=0
  printf '%s' "${1:-$PAYLOAD}" | env HOME="$FAKE_HOME" "${@:2}" /bin/bash "$CORE/bin/harness-hook" \
    harness-core hooks/bash_command_guard.sh >"$FIXTURE/out" 2>"$FIXTURE/err" || RC=$?
  end=$(python3 -c 'import time; print(time.monotonic())')
  MS=$(python3 -c "print(int(($end - $start) * 1000))")
  OUT=$(cat "$FIXTURE/out"; printf x); OUT=${OUT%x}
  ERR=$(cat "$FIXTURE/err"; printf x); ERR=${ERR%x}
}
log_reasons() { if [[ -f "$LOG" ]]; then sed -n 's/.*\] go_guard fallback //p' "$LOG" | tr '\n' ' '; fi; }

shell_ran() {  # name reason: the shell guard answered on the whole input, one log line
  check "$1: shell answer" "2|shell read $INPUT_BYTES" "$RC|${ERR%$'\n'}"
  check "$1: stdout empty" "" "$OUT"
  check "$1: log" "${2:+$2 }" "$(log_reasons)"
}

# --- off and not eligible -------------------------------------------------
fake 'printf "%s\n" go >&2; exit 2'
rm -f "$SWITCH"
run; shell_ran "switch off" ""
touch "$SWITCH"
run "$PAYLOAD" ANTIGRAVITY_CONVERSATION_ID=c; shell_ran "agy marker" ""
mkdir "$FIXTURE/dir-switch"; rm -f "$SWITCH"; ln -s "$FIXTURE/dir-switch" "$SWITCH"
run; shell_ran "switch is a directory" ""
rm -f "$SWITCH"; touch "$SWITCH"

# --- point 4: every failure falls back to shell -----------------------------
rm -f "$BIN"; run; shell_ran "missing binary" no-binary
fake 'exit 0'; chmod 644 "$BIN"; run; shell_ran "not executable" no-binary
fake 'exit 0'; printf '%s\n' '# changed' >>"$BIN"; run; shell_ran "changed binary" hash
fake 'exit 0'; printf '%s  %s\n' "$(sha "$BIN")" other-os >"$CORE/bin/harness-check.sha256"
run; shell_ran "no pin for this platform" no-pin
fake 'exit 0'; rm -f "$CORE/bin/harness-check.sha256"; run; shell_ran "no pin file" no-pin
fake 'kill -SEGV $$'; run; shell_ran "crash" signal
fake 'kill -KILL $$'; run; shell_ran "killed" signal
fake 'exec /bin/sleep 5'; run
shell_ran "hang: deadline" "timeout"
[[ "$MS" -lt 2500 ]] && check "hang: Go killed at the deadline" ok ok ||
  check "hang: Go killed at the deadline" "<2500 ms" "$MS ms"
for code in 1 3 124 127; do fake "exit $code"; run; shell_ran "exit $code" exit; done
fake 'printf "hello\n"'; run; shell_ran "garbage stdout" output
fake 'printf "note\n" >&2'; run; shell_ran "allow with stderr" output
fake 'printf "x\n"; printf "refused\n" >&2; exit 2'; run; shell_ran "exit 2, stdout and stderr" output
fake 'printf "{\"decision\":\"deny\",\"reason\":\"r\"}\n"; exit 2'; run; shell_ran "exit 2, stdout" output
fake 'exit 2'; run; shell_ran "exit 2, no refusal text" output
fake 'printf "refused" >&2; exit 2'; run; shell_ran "refusal without line end" output
fake 'printf "{\"decision\":\"deny\",\"reason\":\"r\"}\nx\n"'; run; shell_ran "trailing bytes" output
fake 'printf "{\"decision\":\"deny\",\"reason\":\"r\"}\n{\"decision\":\"deny\",\"reason\":\"r\"}\n"'
run; shell_ran "two answers" output
fake 'printf "{\"decision\":\"deny\",\"reason\":\"r\"}"'; run; shell_ran "partial answer" output
fake 'printf "{\"decision\":\"deny\",\"reason\":\"r\0\"}\n"'; run; shell_ran "NUL in answer" output
fake 'printf "{\"decision\":\"allow\",\"reason\":\"r\"}\n"'; run; shell_ran "allow JSON" output
fake 'printf "{\"decision\":\"deny\",\"reason\":\"a\nb\"}\n"'; run; shell_ran "raw line break in reason" output
# The binary must name exactly the live guard sources (else "stale").
fake 'exit 0'; printf '%s\n' '# edited' >>"$CORE/hooks/lib.sh"; run; shell_ran "guard source changed" stale
printf '# %s\n' lib.sh >"$CORE/hooks/lib.sh"
fake 'exit 0' 'exit 3'; run; shell_ran "sources fails" stale
fake 'exit 0' 'printf "x\n"'; run; shell_ran "sources wrong" stale
fake 'exit 0' "cat '$FIXTURE/sources.txt'; printf 'w\n' >&2"; run; shell_ran "sources with stderr" stale
fake 'exit 0' 'exec /bin/sleep 5'; run; shell_ran "sources hangs" "timeout"
fake 'test "$(cat)" = '"'$PAYLOAD'"' || exit 1; exit 0' "cat >/dev/null; cat '$FIXTURE/sources.txt'"
run; check "sources reads no input; Go still gets all of it" "0||" "$RC|$OUT|$ERR"
# Go consumes its own open of the input; the shell guard still reads all of it.
fake 'cat >/dev/null; exit 1'; run; shell_ran "Go read the input first" exit

# --- the known forms pass, shell is not run, nothing is logged --------------
pass() {
  check "$1: rc" "$2" "$RC"; check "$1: stdout" "$3" "$OUT"; check "$1: stderr" "$4" "$ERR"
  check "$1: no log" "" "$(log_reasons)"
}
fake 'test "$(cat)" = '"'$PAYLOAD'"' || exit 1; exit 0'; run; pass "allow (Go got the input)" 0 "" ""
hook=$'{\n  "hookSpecificOutput": {\n    "hookEventName": "PreToolUse",\n    "permissionDecision": "deny",\n    "permissionDecisionReason": "no \\"x\\""\n  }\n}\n'
top=$'{\n  "decision": "deny",\n  "reason": "no"\n}\n'
compact=$'{"decision":"deny","reason":"no"}\n'
for form in hook top compact; do
  printf '%s' "${!form}" >"$FIXTURE/answer.$form"
  fake "cat '$FIXTURE/answer.$form'"; run; pass "deny, $form form" 0 "${!form}" ""
done
fake 'printf "bash command guard x failed; refusing tool execution\n" >&2; exit 2'
run; pass "refusal" 2 "" $'bash command guard x failed; refusing tool execution\n'
[[ "$MS" -lt 900 ]] && check "fast answer is not held by the deadline" ok ok ||
  check "fast answer is not held by the deadline" "<900 ms" "$MS ms"
# Go runs in the guard's working directory with the guard's environment.
fake 'printf "%s|%s|%s" "$PWD" "$CLAUDE_PLUGIN_ROOT" "${MARK:-}" >"$HOME/seen"; exit 0'
(cd "$FIXTURE" && run "$PAYLOAD" MARK=m); check "cwd and environment" "$FIXTURE|$CORE|m" "$(cat "$FAKE_HOME/seen")"

# --- the real binary answers like the real shell guard (optional) -----------
if [[ -n "${HC_REAL_BIN:-}" ]]; then
  REPO="$(cd "$HERE/../../.." && pwd)"
  rm -rf "$FIXTURE/repo/plugins"
  mkdir -p "$FIXTURE/repo/plugins"
  cp -R "$REPO/plugins/harness-core" "$FIXTURE/repo/plugins/harness-core"
  cp "$SOURCE_HOOK" "$CORE/bin/harness-hook"
  cp "$HC_REAL_BIN" "$BIN"; chmod 755 "$BIN"; pin
  deny_cmd="cat ."'env'
  # Shell attempts finish before Go, so log_reasons still belongs to Go.
  capture_shell() {
    rm -f "$SWITCH"
    run "$p" "${envs[@]+"${envs[@]}"}"
    SHELL_RESULT="$RC|$OUT|"
    [[ "$RC" != 2 ]] || SHELL_RESULT="${SHELL_RESULT}${ERR}"
  }
  capture_go() {
    touch "$SWITCH"
    run "$p" "${envs[@]+"${envs[@]}"}"
    GO_RESULT="$RC|$OUT|"
    [[ "$RC" != 2 ]] || GO_RESULT="${GO_RESULT}${ERR}"
  }
  for tool in Bash Monitor; do
    for cmd in 'ls -la' "$deny_cmd" 'pkill -f "open'; do
      for cli in claude codex grok kimi; do
        case $cli in
          claude) p="{\"tool_name\":\"$tool\",\"tool_input\":{\"command\":$(printf '%s' "$cmd" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')},\"hook_event_name\":\"PreToolUse\"}"; envs=() ;;
          codex) p="{\"tool_name\":\"$tool\",\"tool_input\":{\"command\":$(printf '%s' "$cmd" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')},\"turn_id\":\"t\"}"; envs=() ;;
          grok) p="{\"toolName\":\"run_terminal_command\",\"toolInput\":{\"command\":$(printf '%s' "$cmd" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')},\"hookEventName\":\"PreToolUse\"}"; envs=(GROK_SESSION_ID=s HARNESS_CHASSIS=grok) ;;
          kimi) p="{\"tool_name\":\"$tool\",\"tool_input\":{\"command\":$(printf '%s' "$cmd" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))')},\"hook_event_name\":\"PreToolUse\"}"; envs=(HARNESS_CHASSIS=kimi) ;;
        esac
        # Exit status and stdout always; stderr only for a refusal (exit 2). On
        # an allow, shell under GNU grep >= 3.8 may add "stray \ before n"
        # warnings for the P19 pattern (#741); Go prints none, and the
        # dispatcher passes a Go allow only with empty stderr.
        compare_real "real Go = shell: $tool $cli $(printf '%s' "$cmd" | cut -c1-4)"
        check "real Go answered: $tool $cli" "" "$(log_reasons)"
      done
    done
  done
fi

exit "$fail"
