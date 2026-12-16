#!/bin/bash
set -euo pipefail
unset CODEX_HOME CODEX_CACHE_SAFE_CHECK_ONLY CODEX_CACHE_SAFE_TIMEOUT_SECONDS
# bash 3.2 (macOS /bin/bash) does not exit under `set -e` when a `[[ ]]` or
# `(( ))` test fails, so every assertion names its failure explicitly.
fail() { echo "test_codex_cache_safe: assertion failed at line $1" >&2; exit 1; }

HERE="$(cd "$(dirname "$0")" && pwd)"
WRAPPER="$HERE/../bin/codex-cache-safe"
FIXTURE="$(mktemp -d)"
trap 'rm -rf "$FIXTURE"' EXIT

TEST_HOME="$FIXTURE/home"
SOURCE="$FIXTURE/source"
FAKE_CODEX="$FIXTURE/real-codex"
EXEC_LOG="$FIXTURE/exec.log"
mkdir -p "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.0.0"
mkdir -p "$SOURCE/.codex-plugin"
printf '%s\n' '{"name":"safety-hooks","version":"1.1.0"}' > "$SOURCE/.codex-plugin/plugin.json"
mkdir -p "$TEST_HOME/.codex/plugins"
jq -cn --arg source "$SOURCE" \
  '[{plugin_id:"safety-hooks@test-market",marketplace:"test-market",plugin_name:"safety-hooks",source_path:$source}]' \
  >"$TEST_HOME/.codex/plugins/harness-local-inventory.json"

cat > "$FAKE_CODEX" <<'FAKE'
#!/bin/bash
set -euo pipefail
[[ -z "${TEST_QUERY_LOG:-}" ]] || printf '%s\n' "$*" >>"$TEST_QUERY_LOG"
if [[ "$*" == "plugin marketplace list --json" ]]; then
  case "${TEST_MARKETS:-}" in
    malformed) echo '{"marketplaces":[{"name":null}]}' ;;
    wrong-source) echo '{"marketplaces":[{"name":"test-market","marketplaceSource":{"sourceType":"local"}}]}' ;;
    empty) echo '{"marketplaces":[]}' ;;
    multiple|broken) echo '{"marketplaces":[{"name":"test-market"},{"name":"other"},{"name":"openai-curated"},{"name":"openai-curated-remote"}]}' ;;
    *) echo '{"marketplaces":[{"name":"test-market"}]}' ;;
  esac
  exit 0
fi
if [[ "${1:-}" == "plugin" && "${2:-}" == "list" && "${3:-}" == "--json" ]]; then
  if [[ "$#" == 3 && "${TEST_MARKETS:-}" == multiple ]]; then
    sleep 2  # A slow global catalog would outlast the fixture watchdog.
  fi
  if [[ "${4:-} ${5:-}" == "--marketplace other" ]]; then
    [[ "$TEST_MARKETS" != broken ]] || exit 7
    jq -cn --arg source "$TEST_PLUGIN_SOURCE" \
      '{installed:[{pluginId:"safety-hooks@other",marketplaceName:"other",name:"safety-hooks",version:"1.2.0",installed:true,enabled:true,marketplaceSource:{sourceType:"local"},source:{path:$source}}]}'
    exit 0
  fi
  [[ "$#" == 3 || "${4:-} ${5:-}" == "--marketplace test-market" ]] || exit 8
  case "${TEST_MARKETS:-}" in
    wrong-name) echo '{"installed":[{"marketplaceName":"other","installed":true,"enabled":true}]}' ; exit 0 ;;
    wrong-source) echo '{"installed":[{"marketplaceName":"test-market","installed":true,"enabled":true,"marketplaceSource":{"sourceType":"remote"},"pluginId":"safety-hooks@test-market","version":"1.0.0","name":"safety-hooks","source":{"path":"other"}}]}' ; exit 0 ;;
  esac
  [[ -z "${TEST_DELAY:-}" ]] || sleep "$TEST_DELAY"
  count=0
  [[ -f "${TEST_LIST_COUNT_FILE:-}" ]] && count="$(<"$TEST_LIST_COUNT_FILE")"
  count=$((count + 1))
  [[ -z "${TEST_LIST_COUNT_FILE:-}" ]] || printf '%s\n' "$count" >"$TEST_LIST_COUNT_FILE"
  if [[ "${TEST_HANG_AT:-0}" == "$count" ]]; then
    printf '%s\n' '{"installed":[]}'
    if [[ "$count" == 2 ]]; then trap '' TERM; fi
    exec sleep 20
  fi
  expected="$(jq -r '.version' "$TEST_PLUGIN_SOURCE/.codex-plugin/plugin.json")"
  state_home="${CODEX_HOME:-$HOME/.codex}"
  if [[ -n "${TEST_DELETE_PATH:-}" && "$count" -eq 1 &&
        ! -d "$state_home/plugins/cache/test-market/safety-hooks/$expected" ]]; then
    mv "$TEST_DELETE_PATH" "$TEST_DELETE_DEST"
  fi
  if [[ "${TEST_MALFORMED_VERIFY:-0}" == "1" && "$count" -eq 2 ]]; then
    jq -cn --arg source "$TEST_PLUGIN_SOURCE" \
      '{installed:[{pluginId:"safety-hooks@test-market",marketplaceName:"test-market",name:"safety-hooks",version:"1.0.0",installed:"yes",enabled:true,marketplaceSource:{sourceType:"local"},source:{path:$source}}]}'
    exit 0
  fi
  if [[ "${TEST_MALFORMED_NESTED:-0}" == "1" ]]; then
    jq -cn \
      '{installed:[{pluginId:"safety-hooks@test-market",marketplaceName:"test-market",name:"safety-hooks",version:"1.0.0",installed:true,enabled:true,marketplaceSource:{sourceType:"local"},source:{path:{bad:true}}}]}'
    exit 0
  fi
  if [[ "${TEST_MALFORMED_FLAGS:-0}" == "1" ]]; then
    jq -cn --arg source "$TEST_PLUGIN_SOURCE" \
      '{installed:[{pluginId:"safety-hooks@test-market",marketplaceName:"test-market",name:"safety-hooks",version:"1.0.0",installed:"yes",enabled:true,marketplaceSource:{sourceType:"local"},source:{path:$source}}]}'
    exit 0
  fi
  # Reproduce Codex choosing the newer cached generation even after a rewind.
  active=1.0.0
  for generation in "$state_home/plugins/cache/test-market/safety-hooks/"*; do
    [[ -d "$generation" && ! -L "$generation" ]] && active="${generation##*/}"
  done
  jq -cn --arg active "$active" --arg source "$TEST_PLUGIN_SOURCE" \
    '{installed:[{pluginId:"safety-hooks@test-market",marketplaceName:"test-market",name:"safety-hooks",version:$active,installed:true,enabled:true,marketplaceSource:{sourceType:"local"},source:{path:$source}}]}'
  exit 0
fi
if [[ "${1:-} ${2:-}" == "plugin add" && -n "${TEST_LOCK_PATH:-}" ]]; then
  held=0
  if [[ -d /proc/$$/fd ]]; then
    for fd in /proc/$$/fd/*; do
      [[ "$(readlink "$fd" 2>/dev/null || true)" == "$TEST_LOCK_PATH" ]] && held=1
    done
  else
    # macOS has no /proc; lsof reports the resolved (/private/...) path.
    want="$(cd "$(dirname "$TEST_LOCK_PATH")" && pwd -P)/${TEST_LOCK_PATH##*/}"
    lsof -a -p $$ -Fn 2>/dev/null | grep -Fxq "n$want" && held=1
  fi
  [[ "$held" == "1" ]] || exit 8
  printf '%s\n' "mutation lock held" >>"$TEST_EXEC_LOG"
fi
printf '%s\n' "$*" >> "$TEST_EXEC_LOG"
FAKE
chmod +x "$FAKE_CODEX"

HOME="$TEST_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  TEST_DELETE_PATH="$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.0.0" \
  TEST_DELETE_DEST="$FIXTURE/deleted-during-first-list" \
  CODEX_REAL_BIN="$FAKE_CODEX" "$WRAPPER" exec "safe fixture"

[[ -d "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.0.0" ]] || fail $LINENO
[[ -d "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.1.0" ]] || fail $LINENO
[[ ! -e "$FIXTURE/deleted-during-first-list" ]] || fail $LINENO
grep -Fxq 'exec safe fixture' "$EXEC_LOG"

mv "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.1.0" \
  "$FIXTURE/missing-active-generation"
HOME="$TEST_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  CODEX_REAL_BIN="$FAKE_CODEX" "$WRAPPER" exec "restore fixture"
[[ -d "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.1.0" ]] || fail $LINENO
grep -Fxq 'exec restore fixture' "$EXEC_LOG"

if HOME="$TEST_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  TEST_MALFORMED_NESTED=1 CODEX_REAL_BIN="$FAKE_CODEX" \
  CODEX_CACHE_SAFE_CHECK_ONLY=1 "$WRAPPER" 2>/dev/null; then
  echo "nested malformed inventory unexpectedly passed" >&2
  exit 1
fi

if HOME="$TEST_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  TEST_MALFORMED_FLAGS=1 CODEX_REAL_BIN="$FAKE_CODEX" \
  CODEX_CACHE_SAFE_CHECK_ONLY=1 "$WRAPPER" 2>/dev/null; then
  echo "malformed inventory state flags unexpectedly passed" >&2
  exit 1
fi

VERIFY_HOME="$FIXTURE/verify-home"
VERIFY_COUNT="$FIXTURE/verify-count"
mkdir -p "$VERIFY_HOME/.codex/plugins/cache/test-market/safety-hooks/1.0.0"
mkdir -p "$VERIFY_HOME/.codex/plugins"
cp "$TEST_HOME/.codex/plugins/harness-local-inventory.json" \
  "$VERIFY_HOME/.codex/plugins/harness-local-inventory.json"
if HOME="$VERIFY_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  TEST_LIST_COUNT_FILE="$VERIFY_COUNT" TEST_MALFORMED_VERIFY=1 \
  CODEX_REAL_BIN="$FAKE_CODEX" CODEX_CACHE_SAFE_CHECK_ONLY=1 \
  "$WRAPPER" 2>/dev/null; then
  echo "malformed verification inventory unexpectedly passed" >&2
  exit 1
fi

SNAPSHOT_HOME="$FIXTURE/snapshot-home"
mkdir -p "$SNAPSHOT_HOME/.codex/plugins"
jq -cn --arg source "$SOURCE" \
  '[{plugin_id:"safety-hooks@bad",marketplace:"bad market",plugin_name:"safety-hooks",source_path:$source}]' \
  >"$SNAPSHOT_HOME/.codex/plugins/harness-local-inventory.json"
if HOME="$SNAPSHOT_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  CODEX_REAL_BIN="$FAKE_CODEX" "$WRAPPER" exec "bad snapshot" 2>/dev/null; then
  echo "invalid inventory snapshot segment unexpectedly passed" >&2
  exit 1
fi

STALE_HOME="$FIXTURE/stale-home"
mkdir -p "$STALE_HOME/.codex/plugins"
jq -cn \
  '[{plugin_id:"removed@test-market",marketplace:"test-market",plugin_name:"removed",source_path:"/path/that/no/longer/exists"}]' \
  >"$STALE_HOME/.codex/plugins/harness-local-inventory.json"
HOME="$STALE_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  CODEX_REAL_BIN="$FAKE_CODEX" CODEX_CACHE_SAFE_CHECK_ONLY=1 "$WRAPPER"
jq -e --arg source "$SOURCE" \
  '. == [{plugin_id:"safety-hooks@test-market",marketplace:"test-market",plugin_name:"safety-hooks",source_path:$source}]' \
  "$STALE_HOME/.codex/plugins/harness-local-inventory.json" >/dev/null

printf '%s\n' '{"name":"safety-hooks","version":"1.2.0"}' > "$SOURCE/.codex-plugin/plugin.json"
HOME="$TEST_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  CODEX_REAL_BIN="$FAKE_CODEX" "$WRAPPER" exec "next generation fixture"
[[ -d "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.2.0" ]] || fail $LINENO
[[ -d "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.0.0" ]] || fail $LINENO

HOME="$TEST_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  TEST_LOCK_PATH="$TEST_HOME/.codex/plugins/cache/.harness-generation.lock" \
  CODEX_REAL_BIN="$FAKE_CODEX" "$WRAPPER" plugin add fixture
grep -Fxq 'mutation lock held' "$EXEC_LOG"
grep -Fxq 'plugin add fixture' "$EXEC_LOG"

# #326: a discarded checkout left a generation newer than the registered source.
REWIND="$FIXTURE/rewind"
CACHE="$REWIND/plugins/cache/test-market/safety-hooks"
REWIND_SOURCE="$FIXTURE/rewind-source"
ORPHAN=0.3.1+codex.20260913073531
PRIOR=0.3.1+codex.20260911014837
mkdir -p "$CACHE/$ORPHAN" "$REWIND_SOURCE/.codex-plugin"
printf 'pinned\n' >"$CACHE/$ORPHAN/hook"
jq --arg path "$REWIND_SOURCE" '.[0].source_path = $path' \
  "$TEST_HOME/.codex/plugins/harness-local-inventory.json" >"$REWIND/plugins/harness-local-inventory.json"
printf '{"name":"safety-hooks","version":"%s"}\n' "$PRIOR" >"$REWIND_SOURCE/.codex-plugin/plugin.json"
check_rewind() {
  HOME="$TEST_HOME" CODEX_HOME="$REWIND" CODEX_REAL_BIN="$FAKE_CODEX" \
    TEST_PLUGIN_SOURCE="$REWIND_SOURCE" TEST_EXEC_LOG="$FIXTURE/rewind-launch" \
    CODEX_CACHE_SAFE_CHECK_ONLY=1 "$WRAPPER"
}
rc=0
check_rewind 2>"$FIXTURE/mismatch" || rc=$?
[[ "$rc" == 70 && -d "$CACHE/$PRIOR" && ! -e "$FIXTURE/rewind-launch" ]] || fail $LINENO
grep -Fq "source=$PRIOR active=$ORPHAN" "$FIXTURE/mismatch"
grep -Fq 'docs/codex_plugins.md#recover-a-stale-generation' "$FIXTURE/mismatch"

# Use the actual replacement generation shipped with this tree.
jq '.name = "safety-hooks"' "$HERE/../../harness-magi-codex/.codex-plugin/plugin.json" \
  >"$REWIND_SOURCE/.codex-plugin/plugin.json"
check_rewind
GENERATION="$(jq -r .version "$REWIND_SOURCE/.codex-plugin/plugin.json")"
[[ -d "$CACHE/$GENERATION" && -d "$CACHE/$PRIOR" && ! -e "$FIXTURE/rewind-launch" ]] || fail $LINENO
cmp "$REWIND_SOURCE/.codex-plugin/plugin.json" "$CACHE/$GENERATION/.codex-plugin/plugin.json"
grep -Fxq pinned "$CACHE/$ORPHAN/hook"

# Shorten the real timeout only in this fixture. Cover both the initial read
# and a verification that prints valid JSON and ignores TERM before hanging.
REAL_TIMEOUT="$(command -v timeout || command -v gtimeout)"
mkdir "$FIXTURE/bin"
cat >"$FIXTURE/bin/timeout" <<'SH'
#!/bin/bash
case "$1 $2 $3" in
  "-k 2s 30s") budget=1s ;;
  "-k 2s 120s") budget=4s ;;
  *) exit 90 ;;
esac
shift 3
exec "$REAL_TIMEOUT" -k 0.5s "$budget" "$@"
SH
chmod +x "$FIXTURE/bin/timeout"
cp "$TEST_HOME/.codex/plugins/harness-local-inventory.json" "$FIXTURE/before"
for stage in 1 2; do
  rc=0
  HOME="$TEST_HOME" PATH="$FIXTURE/bin:$PATH" REAL_TIMEOUT="$REAL_TIMEOUT" \
    TEST_HANG_AT="$stage" TEST_LIST_COUNT_FILE="$FIXTURE/count-$stage" \
    TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$FIXTURE/launch-$stage" \
    CODEX_REAL_BIN="$FAKE_CODEX" "$REAL_TIMEOUT" -k 1s 6s "$WRAPPER" exec blocked \
    2>"$FIXTURE/error-$stage" || rc=$?
  [[ "$rc" == 70 ]] || { echo "stage $stage did not fail closed in time (rc=$rc)" >&2; exit 1; }
  grep -Fq 'timed out' "$FIXTURE/error-$stage"
  (( $(wc -l < "$FIXTURE/error-$stage") == 1 )) || fail $LINENO
  [[ "$(<"$FIXTURE/count-$stage")" == "$stage" && ! -e "$FIXTURE/launch-$stage" ]] || fail $LINENO
  ! compgen -G "$TEST_HOME/.codex/plugins/.inventory-probe.*" >/dev/null || exit 1
  cmp "$FIXTURE/before" "$TEST_HOME/.codex/plugins/harness-local-inventory.json"
  flock -n "$TEST_HOME/.codex/plugins/cache/.harness-generation.lock" true
done

probe_local() {
  HOME="$TEST_HOME" PATH="$FIXTURE/bin:$PATH" REAL_TIMEOUT="$REAL_TIMEOUT" \
    TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$FIXTURE/unsafe-launch" \
    CODEX_REAL_BIN="$FAKE_CODEX" CODEX_CACHE_SAFE_CHECK_ONLY=1 \
    "$REAL_TIMEOUT" -k 1s 10s "$WRAPPER"
}
TEST_QUERY_LOG="$FIXTURE/queries" TEST_MARKETS=multiple probe_local
for query in 'plugin marketplace list --json' 'plugin list --json --marketplace test-market' \
             'plugin list --json --marketplace other'; do
  [[ "$(grep -Fxc "$query" "$FIXTURE/queries")" == 2 ]] || fail $LINENO
done
(( $(wc -l <"$FIXTURE/queries") == 6 )) || fail $LINENO
[[ -d "$TEST_HOME/.codex/plugins/cache/other/safety-hooks/1.2.0" ]] || fail $LINENO
inventory="$TEST_HOME/.codex/plugins/harness-local-inventory.json"
jq -e 'map(.marketplace) | sort == ["other","test-market"]' "$inventory" >/dev/null
cp "$inventory" "$FIXTURE/both"
for failure in malformed broken wrong-name wrong-source; do
  rc=0
  TEST_MARKETS="$failure" probe_local 2>/dev/null || rc=$?
  [[ "$rc" == 70 ]] || fail $LINENO
  cmp "$FIXTURE/both" "$inventory"
done
for bad in 0 -1 1m 1.5 ""; do
  rc=0
  CODEX_CACHE_SAFE_TIMEOUT_SECONDS="$bad" probe_local 2>/dev/null || rc=$?
  [[ "$rc" == 70 ]] || fail $LINENO
  cmp "$FIXTURE/both" "$inventory"
done
# The same finite local probe exceeds the default budget but finishes with an override.
rc=0
TEST_DELAY=1.5 probe_local 2>"$FIXTURE/slow" || rc=$?
[[ "$rc" == 70 ]] || fail $LINENO
grep -Fq 'timed out' "$FIXTURE/slow"
cmp "$FIXTURE/both" "$inventory"
CODEX_CACHE_SAFE_TIMEOUT_SECONDS=120 TEST_DELAY=1.5 probe_local
TEST_MARKETS=empty probe_local
jq -e '. == []' "$inventory" >/dev/null
[[ ! -e "$FIXTURE/unsafe-launch" ]] || fail $LINENO

printf 'test_codex_cache_safe: PASS\n'
