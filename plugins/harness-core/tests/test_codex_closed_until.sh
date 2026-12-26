#!/bin/bash
# codex-cache-safe refuses model starts while ~/.formation/codex-closed-until is in the future (#881).
set -euo pipefail
unset CODEX_HOME CODEX_CACHE_SAFE_CHECK_ONLY CODEX_CACHE_SAFE_TIMEOUT_SECONDS CODEX_DEPLOY_LOCK_FD
fail() { echo "test_codex_closed_until: assertion failed at line $1" >&2; exit 1; }

HERE="$(cd "$(dirname "$0")" && pwd)"
WRAPPER="$HERE/../bin/codex-cache-safe"
FIXTURE="$(mktemp -d)"
trap 'rm -rf "${FIXTURE:?}"' EXIT

export HOME="$FIXTURE/home" CODEX_REAL_BIN="$FIXTURE/real-codex" CALLS="$FIXTURE/calls"
mkdir -p "$HOME/.codex/plugins" "$HOME/.formation"
echo '[]' >"$HOME/.codex/plugins/harness-local-inventory.json"
cat >"$CODEX_REAL_BIN" <<'FAKE'
#!/bin/bash
# The cache preflight lists plugins; record every other call.
if [[ "${1:-}" == plugin ]]; then echo '{"marketplaces":[]}'; exit 0; fi
printf '%s\n' "$*" >>"$CALLS"
FAKE
chmod +x "$CODEX_REAL_BIN"
CLOSED="$HOME/.formation/codex-closed-until"

# Prints the exit code; stderr goes to $FIXTURE/err.
start() { : >"$CALLS"; local rc=0; "$WRAPPER" "$@" 2>"$FIXTURE/err" || rc=$?; echo "$rc"; }

# Absent: no effect.
[[ "$(start exec hi)" == 0 ]] || fail $LINENO
[[ "$(cat "$CALLS")" == "exec hi" ]] || fail $LINENO

# Past: no effect.
echo '2000-01-01T00:00:00+09:00' >"$CLOSED"
[[ "$(start exec hi)" == 0 ]] || fail $LINENO
[[ "$(cat "$CALLS")" == "exec hi" ]] || fail $LINENO

# Future: every model start is refused with one line naming the time; the real binary is never called.
until_time='2999-12-27T07:16:00+09:00'
echo "$until_time" >"$CLOSED"
for args in "exec hi" "" "resume --last" "plugin add x@y"; do
  # shellcheck disable=SC2086
  [[ "$(start $args)" == 75 ]] || fail $LINENO
  [[ ! -s "$CALLS" ]] || fail $LINENO
  [[ "$(wc -l <"$FIXTURE/err" | tr -d ' ')" == 1 ]] || fail $LINENO
  grep -Fq "closed until $until_time; use Kimi or Grok instead" "$FIXTURE/err" || fail $LINENO
done
# formation spawn runs this check-only preflight before it starts a Codex worker.
rc=0; CODEX_CACHE_SAFE_CHECK_ONLY=1 "$WRAPPER" 2>"$FIXTURE/err" || rc=$?
[[ "$rc" == 75 ]] || fail $LINENO
grep -Fq "closed until $until_time" "$FIXTURE/err" || fail $LINENO
# A prompt that merely contains --help after -- is still a model start.
[[ "$(start exec -- --help)" == 75 ]] || fail $LINENO

# Future: version, help and login status still work.
for args in "--version" "-V" "--help" "help" "exec --help" "login status"; do
  # shellcheck disable=SC2086
  [[ "$(start $args)" == 0 ]] || fail $LINENO
  [[ "$(cat "$CALLS")" == "$args" ]] || fail $LINENO
done

# Malformed or offset-less: refuse and name the file.
for bad in 'tomorrow' '2999-12-27T07:16:00' ''; do
  printf '%s\n' "$bad" >"$CLOSED"
  [[ "$(start exec hi)" == 70 ]] || fail $LINENO
  [[ ! -s "$CALLS" ]] || fail $LINENO
  grep -Fq "$CLOSED" "$FIXTURE/err" || fail $LINENO
done

echo "test_codex_closed_until: PASS"
