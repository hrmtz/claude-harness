#!/bin/bash
set -euo pipefail
unset CODEX_HOME CODEX_CACHE_SAFE_TIMEOUT_SECONDS ANTIGRAVITY_CONVERSATION_ID

HERE="$(cd "$(dirname "$0")" && pwd)"
CORE_ROOT="$(cd "$HERE/.." && pwd)"
INSTALLER="$CORE_ROOT/bin/install-cache-safe-entrypoints"
FIXTURE="$(mktemp -d)"
trap 'rm -rf "$FIXTURE"' EXIT

TEST_HOME="$FIXTURE/home"
FAKE_BIN="$TEST_HOME/.codex/packages/standalone/current/bin"
mkdir -p "$TEST_HOME" "$FAKE_BIN"

printf '%s\n' \
  '#!/bin/bash' \
  'if [[ "$*" == "plugin marketplace list --json" ]]; then' \
  '  touch "${CODEX_HOME:-$HOME/.codex}/probe" || exit 1' \
  '  jq -cn "{marketplaces:[{name:\"claude-harness\"}]}"' \
  '  exit 0' \
  'fi' \
  'if [[ "$*" == "plugin list --json --marketplace claude-harness" ]]; then' \
  '  jq -cn --arg source "$TEST_CORE_SOURCE" '"'"'{installed:[{pluginId:"harness-core@claude-harness",marketplaceName:"claude-harness",name:"harness-core",version:"1.0.0",installed:true,enabled:true,marketplaceSource:{sourceType:"local"},source:{path:$source}}]}'"'"'' \
  '  exit 0' \
  'fi' \
  'exit 0' >"$FAKE_BIN/codex"
chmod +x "$FAKE_BIN/codex"

HOME="$TEST_HOME" PATH="$FAKE_BIN:/usr/bin:/bin" \
  TEST_CORE_SOURCE="$CORE_ROOT" CODEX_THREAD_ID=test \
  "$INSTALLER"

actual_hook="$(readlink -f "$TEST_HOME/.local/bin/harness-hook")"
actual_safe="$(readlink -f "$TEST_HOME/.local/bin/codex-cache-safe")"
actual_codex="$(readlink -f "$TEST_HOME/.local/bin/codex")"
actual_real="$(readlink -f "$TEST_HOME/.local/libexec/claude-harness-codex-real")"
[[ "$actual_hook" == "$(readlink -f "$CORE_ROOT/bin/harness-hook")" ]]
[[ "$actual_safe" == "$(readlink -f "$CORE_ROOT/bin/codex-cache-safe")" ]]
[[ "$actual_codex" == "$(readlink -f "$CORE_ROOT/bin/codex-cache-safe")" ]]
[[ "$actual_real" == "$(readlink -f "$FAKE_BIN/codex")" ]]
[[ "$(readlink "$TEST_HOME/.local/libexec/claude-harness-codex-real")" == "$FAKE_BIN/codex" ]]
jq -e --arg source "$CORE_ROOT" \
  '. == [{plugin_id:"harness-core@claude-harness",marketplace:"claude-harness",plugin_name:"harness-core",source_path:$source}]' \
  "$TEST_HOME/.codex/plugins/harness-local-inventory.json" >/dev/null
"$TEST_HOME/.local/bin/harness-hook" --identity |
  grep -Fxq 'claude-harness/harness-hook/v1'

snapshot="$TEST_HOME/.codex/plugins/harness-local-inventory.json"
ln "$snapshot" "$FIXTURE/original"
HOME="$TEST_HOME" PATH="$TEST_HOME/.local/bin:/usr/bin:/bin" \
  TEST_CORE_SOURCE="$CORE_ROOT" CODEX_THREAD_ID=test "$INSTALLER"
test "$snapshot" -ef "$FIXTURE/original"
test ! -e "$TEST_HOME/.codex/probe"
test ! -e "$TEST_HOME/.codex/plugins/cache"
echo "SessionStart preserves snapshot 1/1, isolated probe 1/1, no cache created 1/1"

REGULAR_HOME="$FIXTURE/regular-home"
mkdir -p "$REGULAR_HOME/.local/bin"
cp "$FAKE_BIN/codex" "$REGULAR_HOME/.local/bin/codex"
HOME="$REGULAR_HOME" PATH="$REGULAR_HOME/.local/bin:/usr/bin:/bin" \
  TEST_CORE_SOURCE="$CORE_ROOT" "$INSTALLER" --replace
[[ -x "$REGULAR_HOME/.local/libexec/claude-harness-codex-real" ]]
[[ ! -L "$REGULAR_HOME/.local/libexec/claude-harness-codex-real" ]]
[[ "$(readlink -f "$REGULAR_HOME/.local/bin/codex")" == \
   "$(readlink -f "$CORE_ROOT/bin/codex-cache-safe")" ]]
HOME="$REGULAR_HOME" TEST_CORE_SOURCE="$CORE_ROOT" \
  "$REGULAR_HOME/.local/libexec/claude-harness-codex-real" plugin list --json --marketplace claude-harness \
  | jq -e '.installed | length == 1' >/dev/null

CUSTOM_HOME="$FIXTURE/custom-home"
CUSTOM_STATE="$FIXTURE/custom-state"
mkdir -p "$CUSTOM_HOME"
HOME="$CUSTOM_HOME" CODEX_HOME="$CUSTOM_STATE" \
  PATH="$FAKE_BIN:/usr/bin:/bin" TEST_CORE_SOURCE="$CORE_ROOT" \
  CODEX_THREAD_ID=test "$INSTALLER"
[[ -f "$CUSTOM_STATE/plugins/harness-local-inventory.json" ]]
[[ ! -e "$CUSTOM_HOME/.codex/plugins/harness-local-inventory.json" ]]

# A plain codex link reset by an upstream update is repaired at SessionStart (#749).
safe_real="$(readlink -f "$CORE_ROOT/bin/codex-cache-safe")"
link_home() {
  local home="$FIXTURE/link-$1"
  mkdir -p "$home/.local/bin" "$home/.codex/packages/standalone/current/bin"
  cp "$FAKE_BIN/codex" "$home/.codex/packages/standalone/current/bin/codex"
  printf '%s\n' "$home"
}
run_start() {
  HOME="$1" PATH="$1/.local/bin:$1/.codex/packages/standalone/current/bin:/usr/bin:/bin" \
    TEST_CORE_SOURCE="$CORE_ROOT" CODEX_THREAD_ID=test "$INSTALLER" 2>"$1/stderr"
}

home="$(link_home standalone)"
ln -s "$home/.codex/packages/standalone/current/bin/codex" "$home/.local/bin/codex"
run_start "$home"
[[ "$(readlink -f "$home/.local/bin/codex")" == "$safe_real" ]]
backup=("$home"/sanada_backup_persistent/codex_link_*)
[[ ${#backup[@]} == 1 && -L "${backup[0]}/codex.previous" ]]
[[ "$(cat "${backup[0]}/codex.previous.target")" == \
   "$home/.codex/packages/standalone/current/bin/codex" ]]
grep -q 'repaired' "$home/stderr"
run_start "$home"
[[ ! -s "$home/stderr" ]]
echo "standalone link repaired 1/1 with backup 1/1"

# Without a writable backup the link stays and SessionStart still exits 0.
home="$(link_home nobackupdir)"
ln -s "$home/.codex/packages/standalone/current/bin/codex" "$home/.local/bin/codex"
printf 'not a directory\n' >"$home/sanada_backup_persistent"
run_start "$home"
[[ "$(readlink "$home/.local/bin/codex")" == "$home/.codex/packages/standalone/current/bin/codex" ]]
[[ -f "$home/sanada_backup_persistent" ]]
grep -q 'could not back up' "$home/stderr"

home="$(link_home readonly)"
ln -s "$home/.codex/packages/standalone/current/bin/codex" "$home/.local/bin/codex"
mkdir -p "$home/sanada_backup_persistent"
chmod 555 "$home/sanada_backup_persistent"
if [[ -w "$home/sanada_backup_persistent" ]]; then
  echo "read-only backup parent skipped (running as root)"
else
  run_start "$home"
  [[ "$(readlink "$home/.local/bin/codex")" == "$home/.codex/packages/standalone/current/bin/codex" ]]
  [[ -z "$(ls -A "$home/sanada_backup_persistent")" ]]
  grep -q 'could not back up' "$home/stderr"
fi
chmod 755 "$home/sanada_backup_persistent"
echo "unwritable backup left the link 2/2, exit 0"

home="$(link_home control)"
ln -s "$CORE_ROOT/bin/codex-cache-safe" "$home/.local/bin/codex"
mkdir -p "$home/.local/libexec"
ln -s "$home/.codex/packages/standalone/current/bin/codex" \
  "$home/.local/libexec/claude-harness-codex-real"
run_start "$home"
[[ "$(readlink "$home/.local/bin/codex")" == "$CORE_ROOT/bin/codex-cache-safe" ]]
[[ ! -s "$home/stderr" && ! -e "$home/sanada_backup_persistent" ]]

home="$(link_home regular)"
cp "$FAKE_BIN/codex" "$home/.local/bin/codex"
run_start "$home"
[[ ! -L "$home/.local/bin/codex" ]] && cmp -s "$FAKE_BIN/codex" "$home/.local/bin/codex"
grep -Fq "left as is (run: bash $(readlink -f "$INSTALLER") --replace)" "$home/stderr"

home="$(link_home dangling)"
ln -s "$home/missing/codex" "$home/.local/bin/codex"
run_start "$home"
[[ "$(readlink "$home/.local/bin/codex")" == "$home/missing/codex" ]]
grep -q 'left as is' "$home/stderr"

home="$(link_home other)"
cp "$FAKE_BIN/codex" "$home/my-codex"
ln -s "$home/my-codex" "$home/.local/bin/codex"
run_start "$home"
[[ "$(readlink "$home/.local/bin/codex")" == "$home/my-codex" ]]
grep -q 'left as is' "$home/stderr"
[[ ! -e "$home/sanada_backup_persistent" ]]
echo "control kept 1/1, user binary, dangling and other links reported 3/3"

printf 'test_cache_safe_entrypoints: PASS\n'
