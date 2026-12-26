#!/bin/bash
# `codex-cache-safe update` restores ~/.local/bin/codex when the native updater replaces it (#889).
set -euo pipefail
unset CODEX_HOME CODEX_REAL_BIN CODEX_CACHE_SAFE_CHECK_ONLY ANTIGRAVITY_CONVERSATION_ID CODEX_THREAD_ID
fail() { echo "test_codex_update_keeps_wrapper: assertion failed at line $1" >&2; exit 1; }

HERE="$(cd "$(dirname "$0")" && pwd)"
CORE_ROOT="$(cd "$HERE/.." && pwd)"
. "$CORE_ROOT/lib/portable.sh"
SAFE_REAL="$(h_realpath "$CORE_ROOT/bin/codex-cache-safe")"
FIXTURE="$(mktemp -d)"
trap 'rm -rf "${FIXTURE:?}"' EXIT

setup() {
  local home="$FIXTURE/$1" bin
  bin="$home/.codex/packages/standalone/current/bin"
  mkdir -p "$bin" "$home/.local/bin"
  printf '%s\n' \
    '#!/bin/bash' \
    'if [[ "$*" == "plugin marketplace list --json" ]]; then' \
    '  jq -cn "{marketplaces:[{name:\"claude-harness\"}]}"; exit 0' \
    'fi' \
    'if [[ "$*" == "plugin list --json --marketplace claude-harness" ]]; then' \
    '  jq -cn --arg source "$TEST_CORE_SOURCE" '"'"'{installed:[{pluginId:"harness-core@claude-harness",marketplaceName:"claude-harness",name:"harness-core",version:"1.0.0",installed:true,enabled:true,marketplaceSource:{sourceType:"local"},source:{path:$source}}]}'"'"'; exit 0' \
    'fi' \
    'if [[ "$1" == "update" ]]; then' \
    '  ln -sfn "$HOME/.codex/packages/standalone/current/bin/codex" "$HOME/.local/bin/codex"' \
    '  exit 3' \
    'fi' \
    'exit 0' >"$bin/codex"
  chmod +x "$bin/codex"
  printf '%s\n' "$home"
}
run() {
  local home="$1"; shift
  HOME="$home" PATH="$home/.local/bin:$home/.codex/packages/standalone/current/bin:/usr/bin:/bin" TEST_CORE_SOURCE="$CORE_ROOT" "$@"
}

# Installed wrapper: the update replaces the link, the wrapper puts it back and keeps rc 3.
home="$(setup installed)"
run "$home" "$CORE_ROOT/bin/install-cache-safe-entrypoints" --replace
[[ "$(h_realpath "$home/.local/bin/codex")" == "$SAFE_REAL" ]] || fail $LINENO
rc=0
run "$home" "$home/.local/bin/codex" update 2>"$home/stderr" || rc=$?
[[ "$rc" == 3 ]] || fail $LINENO
[[ "$(h_realpath "$home/.local/bin/codex")" == "$SAFE_REAL" ]] || fail $LINENO
grep -q 'restored .*/.local/bin/codex' "$home/stderr" || fail $LINENO
echo "update restores the wrapper link 1/1, native exit code kept 1/1"

# A link that did not start the wrapper before the update is not taken over.
home="$(setup notinstalled)"
rc=0
run "$home" "$CORE_ROOT/bin/codex-cache-safe" update 2>"$home/stderr" || rc=$?
[[ "$rc" == 3 ]] || fail $LINENO
[[ "$(readlink "$home/.local/bin/codex")" == "$home/.codex/packages/standalone/current/bin/codex" ]] || fail $LINENO
[[ ! -s "$home/stderr" ]] || fail $LINENO
echo "foreign link left alone 1/1"
