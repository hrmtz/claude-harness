#!/usr/bin/env bash
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
GUARD="$ROOT/plugins/harness-core/bin/harness-cross-cli"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
STATE="$TMP/state"
LOG="$TMP/tmux.log"
printf '%%7\t@3\tcodex-parent\tcodex-parent\t1\n' > "$STATE"

cat > "$TMP/bin/tmux" <<'SH'
#!/usr/bin/env bash
set -u
state="$TEST_TMUX_STATE"
log="$TEST_TMUX_LOG"
IFS=$'\t' read -r pane window name title panes < "$state"
case "$1" in
  display-message)
    format="${!#}"
    case "$format" in
      '#{pane_id}') printf '%s\n' "$pane" ;;
      '#{window_id}') printf '%s\n' "$window" ;;
      '#{window_name}') printf '%s\n' "$name" ;;
      '#{pane_title}') printf '%s\n' "$title" ;;
      '#{window_panes}') printf '%s\n' "$panes" ;;
      *) exit 1 ;;
    esac
    ;;
  rename-window|select-pane)
    if [ "$1" = rename-window ]; then
      name="$4"
    else
      title="$5"
    fi
    # A concurrent display-message must see a complete row, even during TERM.
    printf '%s\t%s\t%s\t%s\t%s\n' "$pane" "$window" "$name" "$title" "$panes" > "$state.$$" || exit 1
    mv "$state.$$" "$state" || exit 1
    printf '%s\n' "$*" >> "$log"
    ;;
esac
SH
chmod +x "$TMP/bin/tmux"

cat > "$TMP/bin/child" <<'SH'
#!/usr/bin/env bash
set -u
case "${1:-}" in
  rename)
    tmux rename-window -t %7 kimi-stolen
    exit "${2:-0}"
    ;;
  env)
    [ "${HARNESS_TMUX_SELF_NAME_DISABLE:-}" = 1 ] &&
      [ -z "${TMUX+x}${TMUX_PANE+x}" ]
    ;;
  isolated)
    [ -z "${TMUX+x}${TMUX_PANE+x}" ] && [ -d "${TMUX_TMPDIR:-}" ] &&
      [ "$TMUX_TMPDIR" != "$TEST_PARENT_DIR" ] || exit 1
    python3 -c 'import os, stat; assert stat.S_IMODE(os.stat(os.environ["TMUX_TMPDIR"]).st_mode) == 0o700' || exit 1
    printf '%s\n' "$TMUX_TMPDIR"
    exit "${2:-0}"
    ;;
  self-name)
    [ "$TMUX" = fake ] && [ "$TMUX_TMPDIR" = "$TEST_PARENT_DIR" ] || exit 1
    [ -z "${HARNESS_TMUX_SELF_NAME_DISABLE:-}" ]
    [ -z "${HIPPOCAMPUS_TMUX_NAME_DISABLE:-}" ]
    [ -z "${KIMI_TMUX_NAME_DISABLE:-}" ]
    [ -z "${CODEX_TMUX_NAME_DISABLE:-}" ]
    [ -z "${CLAUDE_TMUX_NAME_DISABLE:-}" ]
    [ -z "${GROK_TMUX_NAME_DISABLE:-}" ]
    [ "${TMUX_PANE:-}" = "%7" ]
    ;;
  stdin)
    IFS= read -r value
    [ "$value" = "prompt-through-guard" ]
    ;;
  external-rename)
    printf '%%7\t@3\tuser-renamed\tuser-title\t1\n' > "$TEST_TMUX_STATE"
    ;;
  external-title)
    printf '%%7\t@3\tcodex-parent\tspinner-progress\t1\n' > "$TEST_TMUX_STATE"
    ;;
  signal)
    trap 'exit 143' TERM
    tmux rename-window -t %7 kimi-stolen || exit 1
    : > "$2" || exit 1
    while :; do sleep 1; done
    ;;
esac
SH
chmod +x "$TMP/bin/child"

run_guard() {
  PATH="$TMP/bin:$PATH" TEST_TMUX_STATE="$STATE" TEST_TMUX_LOG="$LOG" \
    TMUX="fake" TMUX_PANE="%7" TMUX_TMPDIR="$TMP" TEST_PARENT_DIR="$TMP" "$GUARD" "$@"
}

pass=0 fail=0
ok() { echo "ok - $1"; pass=$((pass + 1)); }
bad() { echo "not ok - $1"; fail=$((fail + 1)); }

: > "$LOG"
run_guard -- child rename 0 >/dev/null 2>&1
if grep -Fq 'rename-window -t @3 codex-parent' "$LOG"; then
  ok "restores drift after exit 0 using the snapshot window id"
else
  bad "did not restore exit-0 drift"
fi

: > "$LOG"
set +e
run_guard -- child rename 23 >/dev/null 2>&1
rc=$?
set -e
if [ "$rc" -eq 23 ] && grep -Fq 'rename-window -t @3 codex-parent' "$LOG"; then
  ok "preserves nonzero status while restoring drift"
else
  bad "nonzero child status or restoration was lost (rc=$rc)"
fi

printf '%%7\t@3\tcodex-parent\tcodex-parent\t1\n' > "$STATE"
: > "$LOG"
# #636: wait for the child to finish the rename and install its TERM trap.
PATH="$TMP/bin:$PATH" TEST_TMUX_STATE="$STATE" TEST_TMUX_LOG="$LOG" \
  TMUX="fake" TMUX_PANE="%7" "$GUARD" -- child signal "$TMP/term-ready" >/dev/null 2>&1 &
guard_pid=$!
for _ in {1..100}; do
  [ -e "$TMP/term-ready" ] && break
  kill -0 "$guard_pid" 2>/dev/null || break
  sleep 0.05
done
if [ ! -e "$TMP/term-ready" ]; then
  kill -TERM "$guard_pid" 2>/dev/null || true
  wait "$guard_pid" || true
  bad "child did not signal TERM readiness"
  exit 1
fi
kill -TERM "$guard_pid"
rc=0
wait "$guard_pid" || rc=$?
if [ "$rc" -eq 143 ] && grep -Fq 'rename-window -t @3 codex-parent' "$LOG"; then
  ok "restores drift on TERM and returns signal status"
else
  bad "TERM cleanup or status propagation failed (rc=$rc)"
fi

set +e
PATH="$TMP/bin:$PATH" TEST_TMUX_STATE="$STATE" TEST_TMUX_LOG="$LOG" \
  TMUX="fake" TMUX_PANE="%7" GUARD="$GUARD" python3 - <<'PY'
import os, select, signal, subprocess

# #367: the tmux preflight can outlast a fixed delay. An echo proves that
# cat is running with default signal handling. Keep stdin open until it exits.
with subprocess.Popen([os.environ["GUARD"], "--", "cat"],
                      stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
    try:
        p.stdin.write(b".")
        p.stdin.flush()
        if not select.select([p.stdout], [], [], 5)[0] or p.stdout.read(1) != b".":
            raise SystemExit("child did not signal readiness")
        p.send_signal(signal.SIGINT)
        rc = p.wait(timeout=2)
        if rc != 130:
            raise SystemExit(f"expected SIGINT status 130, got {rc}")
        if not select.select([p.stdout], [], [], 2)[0] or p.stdout.read(1) != b"":
            raise SystemExit("child still holds stdout after guard exit")
    finally:
        if p.poll() is None:
            p.kill()
PY
rc=$?
set -e
if [ "$rc" -eq 0 ]; then
  ok "forwards SIGINT to a child with default signal handling"
else
  bad "SIGINT forwarding or child exit failed"
fi

if run_guard --isolate-tmux -- child env >/dev/null 2>&1; then
  ok "passes the shared kill switch and removes tmux identity from headless child"
else
  bad "headless child environment was not isolated"
fi

if first="$(run_guard --isolate-tmux -- child isolated)" &&
   second="$(run_guard --isolate-tmux --allow-self-name -- child isolated)" &&
   [ -n "$first" ] && [ -n "$second" ] && [ "$first" != "$second" ] &&
   [ ! -e "$first" ] && [ ! -e "$second" ]; then
  ok "each isolated reviewer has its own private, temporary socket directory"
else
  bad "reviewer socket directories were inherited, shared or leaked"
fi

for parent in stale ""; do
  rc=0
  dir="$(PATH="$TMP/bin:$PATH" TMUX="$parent" TMUX_PANE="" TMUX_TMPDIR="$TMP" \
     TEST_PARENT_DIR="$TMP" "$GUARD" --isolate-tmux -- child isolated 23)" || rc=$?
  if [ "$rc" -eq 23 ] && [ -n "$dir" ] && [ ! -e "$dir" ]; then
    ok "isolates and cleans up on nonzero exit with TMUX='$parent'"
  else
    bad "missing or stale parent broke isolation or child status"
  fi
done

mkdir "$TMP/broken"
printf '#!/bin/sh\nexit 1\n' > "$TMP/broken/mktemp"
chmod +x "$TMP/broken/mktemp"
rc=0
PATH="$TMP/broken:$PATH" run_guard --isolate-tmux -- touch "$TMP/started" || rc=$?
if [ "$rc" -eq 70 ] && [ ! -e "$TMP/started" ]; then
  ok "failed directory creation refuses launch"
else
  bad "reviewer could run without its private socket directory"
fi

if PATH="$TMP/bin:$PATH" TEST_TMUX_STATE="$STATE" TEST_TMUX_LOG="$LOG" \
   TMUX="stale" TMUX_PANE="" "$GUARD" --isolate-tmux -- child env >/dev/null 2>&1; then
  ok "isolated launch ignores incomplete inherited tmux context"
else
  bad "stale tmux context blocked an isolated headless child"
fi

if HARNESS_TMUX_SELF_NAME_DISABLE=1 HIPPOCAMPUS_TMUX_NAME_DISABLE=1 \
   KIMI_TMUX_NAME_DISABLE=1 CODEX_TMUX_NAME_DISABLE=1 \
   CLAUDE_TMUX_NAME_DISABLE=1 GROK_TMUX_NAME_DISABLE=1 \
   run_guard --allow-self-name -- child self-name >/dev/null 2>&1; then
  ok "Formation mode preserves the worker's own identity hooks"
else
  bad "Formation mode disabled the worker's identity hooks"
fi

if printf 'prompt-through-guard\n' | run_guard -- child stdin >/dev/null 2>&1; then
  ok "preserves caller stdin for supervised children"
else
  bad "supervised child stdin was disconnected"
fi

printf '%%7\t@3\tcodex|parent\tcodex|parent\t1\n' > "$STATE"
: > "$LOG"
if run_guard --expected-window 'codex|parent' -- child rename 0 >/dev/null 2>&1 \
   && grep -Fq 'rename-window -t @3 codex|parent' "$LOG"; then
  ok "handles delimiter characters in tmux identity fields"
else
  bad "tmux identity parsing corrupted a delimiter character"
fi

printf '%%7\t@3\tcodex-parent\tcodex-parent\t1\n' > "$STATE"
: > "$LOG"
if run_guard --isolate-tmux -- child external-rename >/dev/null 2>&1 \
   && grep -Fq 'user-renamed' "$STATE" \
   && ! grep -Fq 'rename-window -t @3 codex-parent' "$LOG"; then
  ok "isolated launch preserves unrelated concurrent window renames"
else
  bad "isolated launch reverted an unrelated window rename"
fi

printf '%%7\t@3\tcodex-parent\tcodex-parent\t1\n' > "$STATE"
: > "$LOG"
isolated_title_stderr="$TMP/isolated-title.stderr"
if run_guard --isolate-tmux -- child external-title \
      >/dev/null 2>"$isolated_title_stderr" \
   && grep -Fq 'spinner-progress' "$STATE" \
   && ! grep -Fq 'postflight_external_drift' "$isolated_title_stderr" \
   && ! grep -Fq 'select-pane' "$LOG"; then
  ok "isolated launch ignores transient pane-title drift"
else
  bad "isolated launch treated transient pane-title drift as identity drift"
fi

printf '%%7\t@3\tshared-parent\tshared-title\t2\n' > "$STATE"
: > "$LOG"
if run_guard -- child rename 0 >/dev/null 2>&1 \
   && grep -Fq 'kimi-stolen' "$STATE" \
   && ! grep -Fq 'rename-window -t @3 shared-parent' "$LOG"; then
  ok "shared-window launch preserves sibling window renames"
else
  bad "shared-window launch reverted a sibling window rename"
fi

printf '%%7\t@3\twrong-name\twrong-title\t1\n' > "$STATE"
: > "$LOG"
if run_guard --expected-window codex-parent --isolate-tmux -- child env >/dev/null 2>&1 \
   && grep -Fq 'rename-window -t @3 codex-parent' "$LOG"; then
  ok "repairs pre-existing drift before launch"
else
  bad "preflight drift was not repaired"
fi

printf '%%7\t@3\twrong-name\twrong-title\t2\n' > "$STATE"
: > "$LOG"
set +e
run_guard --expected-window codex-parent -- child env >/dev/null 2>&1
rc=$?
set -e
if [ "$rc" -eq 70 ] && [ ! -s "$LOG" ]; then
  ok "fails closed instead of renaming a shared window"
else
  bad "shared-window mismatch was not fail-closed"
fi

# The stub resolves every target to %7.
rc=0
run_guard --target-pane %8 -- touch "$TMP/wrong-pane-started" 2>"$TMP/mismatch" || rc=$?
if [ "$rc" -eq 70 ] && [ ! -e "$TMP/wrong-pane-started" ] &&
   grep -Fq 'target resolved to a different pane' "$TMP/mismatch"; then
  ok "refuses a different pane before launching the child"
else
  bad "mismatched target pane was not refused (rc=$rc)"
fi

unset TMUX TMUX_PANE
if PATH="$TMP/bin:$PATH" "$GUARD" -- child env >/dev/null 2>&1; then
  ok "tmux-external launch is a no-op wrapper"
else
  bad "tmux-external launch failed"
fi

printf 'RESULT: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
