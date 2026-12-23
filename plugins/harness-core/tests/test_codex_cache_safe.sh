#!/bin/bash
set -euo pipefail
unset CODEX_HOME CODEX_CACHE_SAFE_CHECK_ONLY CODEX_CACHE_SAFE_TIMEOUT_SECONDS CODEX_DEPLOY_LOCK_FD
unset TMUX TMUX_PANE FORMATION_SELF FORMATION_PARENT FORMATION_PARENT_PANE FORMATION_MAILBOX
# bash 3.2 (macOS /bin/bash) does not exit under `set -e` when a `[[ ]]` or
# `(( ))` test fails, so every assertion names its failure explicitly.
fail() { echo "test_codex_cache_safe: assertion failed at line $1" >&2; exit 1; }

HERE="$(cd "$(dirname "$0")" && pwd)"
WRAPPER="$HERE/../bin/codex-cache-safe"
FIXTURE="$(mktemp -d)"
trap 'rm -rf "$FIXTURE"' EXIT

TEST_HOME="$FIXTURE/home"
export FORMATION_HOME="$FIXTURE/formation" FORMATION_TEST_FIXTURE=1
REPO="$FIXTURE/source repo"
SOURCE="$REPO/plugins/harness-core"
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
  # A real CLI may create per-invocation files even for a list.
  touch "$CODEX_HOME/cli-probe"
  if [[ -n "${TEST_GIT_MANIFEST:-}" ]]; then
    # Codex resolves every registered Git marketplace before listing any of them.
    file=".tmp/marketplaces/extra/$TEST_GIT_MANIFEST"
    [[ -f "$CODEX_HOME/$file" && ! "$CODEX_HOME/$file" -ef "$HOME/.codex/$file" ]] || exit 7
    [[ ! -e "$CODEX_HOME/.tmp/marketplaces/extra/plugins" ]] || exit 7
    cmp "$HOME/.codex/$file" "$CODEX_HOME/$file"
    echo '{"marketplaces":[{"name":"test-market"},{"name":"extra","marketplaceSource":{"sourceType":"git"}}]}'
    exit 0
  fi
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
  if [[ "${4:-} ${5:-}" == "--marketplace extra" ]]; then
    echo '{"installed":[]}'
    exit 0
  fi
  if [[ -d "${TEST_REMOVED:-}" ]]; then
    echo '{"installed":[]}'
    exit 0
  fi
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
  if [[ "${TEST_MALFORMED_AT:-0}" == "$count" ]]; then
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
if [[ "$*" == "plugin remove safety-hooks@test-market" || "$*" == "plugin marketplace remove test-market" ]]; then
  [[ -n "${TEST_REMOVED:-}" ]] || exit 13
  mv "$CODEX_HOME/plugins/cache/test-market/safety-hooks" "$TEST_REMOVED"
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

export HOME="$TEST_HOME" CODEX_REAL_BIN="$FAKE_CODEX" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG"
CACHE="$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks"
STATE="$TEST_HOME/.local/state/harness"
RECORD="$STATE/codex-generations/test-market/safety-hooks/1.1.0.sha256"
ID=safety-hooks@test-market

tree_hash() {
  python3 -IB - "$1" <<'PY'
import hashlib, os, sys
from pathlib import Path
root = Path(sys.argv[1])
digest = hashlib.sha256()
for path in [root, *sorted(root.rglob("*"))]:
    st = path.lstat()
    digest.update(f"{path.relative_to(root)}\0{st.st_mode}:{st.st_ino}:{st.st_mtime_ns}\0".encode())
    if path.is_symlink():
        digest.update(os.fsencode(os.readlink(path)))
    elif path.is_file():
        digest.update(hashlib.sha256(path.read_bytes()).digest())
print(digest.hexdigest())
PY
}

# Compare all of HOME, including lock files, the snapshot and any stray directories.
readonly_check() {
  local label="$1" expected="$2" message="$3" before rc=0
  shift 3
  before="$(tree_hash "$TEST_HOME")"
  "$@" >"$FIXTURE/out" 2>"$FIXTURE/err" || rc=$?
  [[ "$rc" == "$expected" && "$(tree_hash "$TEST_HOME")" == "$before" ]] || fail $LINENO
  if [[ "$rc" != 0 ]]; then
    grep -Fq "codex-cache-safe:" "$FIXTURE/err" || fail $LINENO
    grep -Fq "$message" "$FIXTURE/err" || fail $LINENO
  fi
  echo "$label rc=$rc 1/1, HOME unchanged 1/1"
}

refused() {
  local label="$1" message="$2" before rc=0
  shift 2
  before="$(tree_hash "$CACHE")"
  "$@" >"$FIXTURE/out" 2>"$FIXTURE/err" || rc=$?
  [[ "$rc" == 70 && "$(tree_hash "$CACHE")" == "$before" ]] || fail $LINENO
  grep -Fq "$message" "$FIXTURE/err" || fail $LINENO
  ! compgen -G "$HOME/.codex/plugins/.codex-stage-*" >/dev/null || fail $LINENO
  echo "$label refused 1/1, cache unchanged 1/1"
}

commit_source() {
  git -C "$REPO" add -f plugins
  git -C "$REPO" -c user.name=Fixture -c user.email=fixture@example.invalid \
    -c core.hooksPath=/dev/null commit -qm fixture
  git -C "$REPO" rev-parse HEAD
}
publish() { "$WRAPPER" --with-deploy-lock "$WRAPPER" --publish "$ID" "$1"; }
check() { CODEX_CACHE_SAFE_CHECK_ONLY=1 "$WRAPPER"; }

FORMATION="$HERE/../../harness-formation/bin/formation"
mkdir "$FIXTURE/stubs"
printf '%s\n' '#!/bin/bash' 'touch "$HOME/unexpected-tmux"' 'exit 93' >"$FIXTURE/stubs/tmux"
chmod +x "$FIXTURE/stubs/tmux"
printf '# fixture\n' >"$FIXTURE/brief.md"
formation_check() {
  PATH="$FIXTURE/stubs:$PATH" FORMATION_TEST_OPERATOR=1 CODEX_CACHE_SAFE_BIN="$WRAPPER" \
    /bin/bash -c 'source "$1"; codex_cache_preflight; test "$CODEX_LAUNCH_BIN" = "$CODEX_CACHE_SAFE_BIN"' _ "$FORMATION"
}
blocked_spawn() {
  PATH="$FIXTURE/stubs:$PATH" FORMATION_TEST_OPERATOR=1 CODEX_CACHE_SAFE_BIN="$WRAPPER" \
    /bin/bash "$FORMATION" spawn --cli codex "$FIXTURE/brief.md" blocked
}

git -C "$REPO" init -q -b fixture
printf '__pycache__/\n.DS_Store\n' >"$REPO/.gitignore"
git -C "$REPO" add .gitignore
mkdir "$SOURCE/bin" "$SOURCE/hooks"
cp "$HERE/../bin/harness-hook" "$SOURCE/bin/"
cp "$HERE/../hooks/fabricated_user_turn_guard.py" "$HERE/../hooks/hook_compat.py" "$SOURCE/hooks/"
printf '#!/bin/bash\n' >"$SOURCE/run"
chmod +x "$SOURCE/run"
COMMIT="$(commit_source)"

# A gate must refuse before opening the message channel, even if the fd is absent.
thread=11111111-1111-4111-8111-111111111111
handoff=(--formation-queue "$thread" 9)
readonly_check "gate missing generation" 70 "missing generation" "$WRAPPER" "${handoff[@]}"
TEST_QUERY_LOG="$FIXTURE/early-query" TEST_DELETE_PATH="$CACHE/1.0.0" \
  TEST_DELETE_DEST="$FIXTURE/deleted-during-first-list" \
  readonly_check "missing at launch" 70 "missing generation" "$WRAPPER" exec blocked
readonly_check "missing at preflight" 70 "missing generation" check
readonly_check "Formation missing" 70 "missing generation" blocked_spawn
grep -Fq 'Codex cache preflight failed (exit 70). No worker started.' "$FIXTURE/err"
grep -Fq 'Stop. Report this block to your own parent. Deploy owner: fm-orch on yoichi.' "$FIXTURE/err"
echo "cross-fleet stop and escalation 1/1"
[[ ! -e "$FIXTURE/early-query" && ! -e "$EXEC_LOG" ]] || fail $LINENO

readonly_check "missing HOME" 70 "HOME is required" env -u HOME "$WRAPPER"
readonly_check "no deploy lock" 70 "requires the host deploy lock" "$WRAPPER" --publish "$ID" "$COMMIT"
CODEX_CACHE_SAFE_CHECK_ONLY=1 readonly_check "check-only cannot publish" 70 "check-only" publish "$COMMIT"
refused "working tree path" "full commit ID" publish "$SOURCE"
refused "unknown commit" "named Git commit" publish 0000000000000000000000000000000000000000
refused "unlocked owner record" "requires the host deploy lock" \
  env CODEX_DEPLOY_LOCK_FD=8 "$WRAPPER" --publish "$ID" "$COMMIT" 8<"$STATE/codex-deploy.lock"
refused "different descriptor under a held lock" "requires the host deploy lock" \
  "$WRAPPER" --with-deploy-lock env CODEX_DEPLOY_LOCK_FD=8 "$WRAPPER" --publish "$ID" "$COMMIT" \
  8<"$STATE/codex-deploy.lock"
refused "two deploys" "already held" "$WRAPPER" --with-deploy-lock "$WRAPPER" --with-deploy-lock true
refused "launch during deploy" "host deploy lock held" "$WRAPPER" --with-deploy-lock "$WRAPPER" exec blocked
refused "gate during deploy" "host deploy lock held" "$WRAPPER" --with-deploy-lock "$WRAPPER" "${handoff[@]}"

for residue in .pytest_cache __pycache__ leftover.pyc stray.txt; do
  case "$residue" in
    .pytest_cache|__pycache__) mkdir "$SOURCE/$residue" ;;
    *) touch "$SOURCE/$residue" ;;
  esac
  message="test residue"
  [[ "$residue" != stray.txt ]] || message="untracked files"
  refused "$residue" "$message" publish "$COMMIT"
  mv "$SOURCE/$residue" "$FIXTURE/$residue"
done
printf 'dirty\n' >>"$SOURCE/run"
refused "tracked edit" "differs from the Git archive" publish "$COMMIT"
git -C "$SOURCE" restore -- run
mkdir "$SOURCE/.pytest_cache"
touch "$SOURCE/.pytest_cache/committed"
DIRTY_COMMIT="$(commit_source)"
refused "residue inside commit" "test residue" publish "$DIRTY_COMMIT"
mv "$SOURCE/.pytest_cache" "$FIXTURE/committed-residue"
ln -s run "$SOURCE/link"
LINK_COMMIT="$(commit_source)"
refused "link inside commit" "unsupported Git archive entry" publish "$LINK_COMMIT"
mv "$SOURCE/link" "$FIXTURE/committed-link"
[[ ! -e "$RECORD" && ! -e "$CACHE/1.1.0" ]] || fail $LINENO
COMMIT="$(commit_source)"
python3 -IB - "$HERE/../lib/codex_cache_safe.py" "$SOURCE" "$COMMIT" "$FIXTURE" <<'PY'
from contextlib import redirect_stderr
from pathlib import Path
import io, runpy, sys

code = runpy.run_path(sys.argv[1])
stage = Path(sys.argv[4]) / "stage"
stage.mkdir()
(stage / "extra").touch()
err = io.StringIO()
try:
    with redirect_stderr(err):
        code["stage_archive"](Path(sys.argv[2]), sys.argv[3], stage)
except SystemExit as exc:
    assert exc.code == 70 and "archive manifest" in err.getvalue()
else:
    raise AssertionError("extra file in staging accepted")

# Simulate a destination appearing after the existence check.
target = stage.parent / "appeared"
target.mkdir()
inode = target.stat().st_ino
try:
    code["rename_exclusive"](stage, target)
except FileExistsError:
    assert target.stat().st_ino == inode and not list(target.iterdir()) and stage.is_dir()
else:
    raise AssertionError("empty generation replaced")
print("extra staged file refused 1/1, atomic no-replace 1/1")
PY
publish "$COMMIT" >"$FIXTURE/release"
diff -qr "$SOURCE" "$CACHE/1.1.0"
[[ -d "$CACHE/1.0.0" && -x "$CACHE/1.1.0/run" ]] || fail $LINENO
jq -e --argjson uid "$(id -u)" '.uid == $uid and .pid > 0 and .acquired_at > 0' "$STATE/codex-deploy.lock" >/dev/null
grep -Eq '^[a-f0-9]{64}$' "$RECORD"
grep -Fq "commit=$COMMIT sha256=$(cat "$RECORD")" "$FIXTURE/release"
echo "clean archive published 1/1, digest recorded 1/1, older generation retained 1/1"

refused "repeat publication" "generation already exists" publish "$COMMIT"
mv "$CACHE/1.1.0" "$FIXTURE/real-generation"
ln -s "$FIXTURE/real-generation" "$CACHE/1.1.0"
refused "publish via symlink" "symlink refused" publish "$COMMIT"
readonly_check "cached symlink" 70 "symlink refused" check
mv "$CACHE/1.1.0" "$FIXTURE/generation-link"
mv "$FIXTURE/real-generation" "$CACHE/1.1.0"
readonly_check "matching preflight" 0 "" check
extra="$TEST_HOME/.codex/.tmp/marketplaces/extra"
mkdir -p "$extra/plugins"
for manifest in .agents/plugins/marketplace.json .claude-plugin/marketplace.json; do
  TEST_GIT_MANIFEST="$manifest" readonly_check "missing Git manifest" 70 "could not read" check
  mkdir -p "$(dirname "$extra/$manifest")"
  printf '%s\n' '{"name":"extra","plugins":[]}' >"$extra/$manifest"
  TEST_GIT_MANIFEST="$manifest" readonly_check "unrelated Git marketplace $manifest" 0 "" check
  mv "$extra/$manifest" "$extra/$manifest.saved"
  ln -s "$extra/$manifest.saved" "$extra/$manifest"
  TEST_GIT_MANIFEST="$manifest" readonly_check "linked Git manifest" 70 "could not read" check
done
readonly_check "Formation match" 0 "" formation_check
CODEX_CACHE_SAFE_CHECK_ONLY=1 readonly_check "gate check only" 0 "" "$WRAPPER" "${handoff[@]}"
[[ ! -e "$EXEC_LOG" ]] || fail $LINENO
gate_handoff() {
  python3 -IB - "$HERE/../../harness-formation/lib" "$WRAPPER" "$thread" <<'PY'
import os, sys
sys.path.insert(0, sys.argv[1])
import codex_gate
job = dict(launcher=sys.argv[2], home=os.path.join(os.environ["HOME"], ".codex"))
with codex_gate.ready_queue(job, sys.argv[3]) as ready:
    codex_gate.enqueue(ready, "probe 528")
PY
}
TEST_EXEC_LOG="$FIXTURE/handoff" readonly_check "gate matching generation" 0 "" gate_handoff
[[ "$(<"$FIXTURE/handoff")" == "queue --thread $thread --message probe 528" ]] || fail $LINENO
TEST_EXEC_LOG="$FIXTURE/queue" readonly_check "ordinary queue" 0 "" "$WRAPPER" queue --thread "$thread" --message "probe 528"
cmp "$FIXTURE/handoff" "$FIXTURE/queue"
readonly_check "matching launch" 0 "" "$WRAPPER" exec "safe fixture"
grep -Fxq 'exec safe fixture' "$EXEC_LOG"

# The live dispatcher imports a sibling module in the registered checkout.
(
  unset PYTHONDONTWRITEBYTECODE PYTHONPATH
  # Apple's system Python otherwise redirects bytecode to ~/Library/Caches.
  export PYTHONPYCACHEPREFIX="$SOURCE/hooks/__pycache__"
  echo '{"hook_event_name":"Stop"}' | "$SOURCE/bin/harness-hook" harness-core hooks/fabricated_user_turn_guard.py
)
[[ -n "$(find "$SOURCE/hooks/__pycache__" -name 'hook_compat.*.pyc' -print)" ]] || fail $LINENO
touch "$SOURCE/.DS_Store"
checkout_before="$(tree_hash "$REPO")"
TEST_EXEC_LOG="$FIXTURE/relaunch" readonly_check "launch after real hook" 0 "" "$WRAPPER" exec again
grep -Fxq 'exec again' "$FIXTURE/relaunch"
readonly_check "Formation after real hook" 0 "" formation_check
mv "$RECORD" "$FIXTURE/record"
readonly_check "legacy generation after real hook" 0 "" check
mv "$FIXTURE/record" "$RECORD"
[[ "$(tree_hash "$REPO")" == "$checkout_before" ]] || fail $LINENO
echo "checkout unchanged across three post-hook launches 1/1"
mv "$SOURCE/hooks/hook_compat.py" "$FIXTURE/tracked"
readonly_check "missing tracked source" 70 "missing files" check
mv "$FIXTURE/tracked" "$SOURCE/hooks/hook_compat.py"
printf '# changed\n' >>"$SOURCE/hooks/hook_compat.py"
readonly_check "tracked drift alongside bytecode" 70 "different bytes" check
git -C "$SOURCE" restore -- hooks/hook_compat.py
touch "$SOURCE/extra.py"
readonly_check "untracked source file" 70 "different bytes" check
mv "$SOURCE/extra.py" "$FIXTURE/extra.py"
refused "publish with dispatcher bytecode" "test residue" publish "$COMMIT"
mv "$SOURCE/hooks/__pycache__" "$CACHE/1.1.0/hooks/"
readonly_check "cached hook bytecode" 70 "test residue" check
mv "$CACHE/1.1.0/hooks/__pycache__" "$FIXTURE/cached-bytecode"
refused "publish with ignored metadata" "untracked files" publish "$COMMIT"
mv "$SOURCE/.DS_Store" "$FIXTURE/.DS_Store"

printf 'cache drift\n' >>"$CACHE/1.1.0/run"
readonly_check "same version at launch" 70 "different bytes" "$WRAPPER" exec blocked
readonly_check "same version at preflight" 70 "different bytes" check
readonly_check "gate generation drift" 70 "different bytes" "$WRAPPER" "${handoff[@]}"
readonly_check "Formation drift" 70 "different bytes" blocked_spawn
grep -Fq 'Codex cache preflight failed (exit 70). No worker started.' "$FIXTURE/err"
refused "replace drifted target" "different bytes" publish "$COMMIT"
cp "$CACHE/1.1.0/run" "$SOURCE/run"
readonly_check "source and cache drift together" 70 "different bytes" check
CHANGED="$(commit_source)"
refused "reuse version with changed commit" "recorded version has different bytes" publish "$CHANGED"
mv "$CACHE/1.1.0" "$FIXTURE/missing-active-generation"
refused "reuse version after deletion" "recorded version has different bytes" publish "$CHANGED"
readonly_check "removed generation" 70 "missing generation" check
git -C "$SOURCE" restore --source="$COMMIT" -- run
mv "$FIXTURE/missing-active-generation" "$CACHE/1.1.0"
cp "$SOURCE/run" "$CACHE/1.1.0/run"
mkdir "$CACHE/1.1.0/empty"
readonly_check "extra empty directory" 70 "different bytes" check
rmdir "$CACHE/1.1.0/empty"
[[ "$(wc -l <"$EXEC_LOG")" -eq 1 ]] || fail $LINENO
readonly_check "restored match" 0 "" check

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
cp -R "$CACHE/1.1.0" "$VERIFY_HOME/.codex/plugins/cache/test-market/safety-hooks/"
cp "$TEST_HOME/.codex/plugins/harness-local-inventory.json" \
  "$VERIFY_HOME/.codex/plugins/harness-local-inventory.json"
if HOME="$VERIFY_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  TEST_LIST_COUNT_FILE="$VERIFY_COUNT" TEST_MALFORMED_AT=2 \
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
mkdir -p "$STALE_HOME/.codex/plugins/cache/test-market/safety-hooks"
cp -R "$CACHE/1.1.0" "$STALE_HOME/.codex/plugins/cache/test-market/safety-hooks/"
jq -cn \
  '[{plugin_id:"removed@test-market",marketplace:"test-market",plugin_name:"removed",source_path:"/path/that/no/longer/exists"}]' \
  >"$STALE_HOME/.codex/plugins/harness-local-inventory.json"
HOME="$STALE_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  CODEX_REAL_BIN="$FAKE_CODEX" CODEX_CACHE_SAFE_CHECK_ONLY=1 "$WRAPPER"
jq -e '.[0].plugin_id == "removed@test-market"' "$STALE_HOME/.codex/plugins/harness-local-inventory.json" >/dev/null
echo "stale uninstalled plugin tolerated without rewriting snapshot 1/1"

printf '%s\n' '{"name":"safety-hooks","version":"1.2.0"}' > "$SOURCE/.codex-plugin/plugin.json"
readonly_check "new source version" 70 "missing generation" check
publish "$(commit_source)" >/dev/null
"$WRAPPER" exec "next generation fixture"
[[ -d "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.2.0" ]] || fail $LINENO
[[ -d "$TEST_HOME/.codex/plugins/cache/test-market/safety-hooks/1.0.0" ]] || fail $LINENO

HOME="$TEST_HOME" TEST_PLUGIN_SOURCE="$SOURCE" TEST_EXEC_LOG="$EXEC_LOG" \
  TEST_LOCK_PATH="$TEST_HOME/.codex/plugins/cache/.harness-generation.lock" \
  CODEX_REAL_BIN="$FAKE_CODEX" "$WRAPPER" plugin add fixture
grep -Fxq 'mutation lock held' "$EXEC_LOG"
grep -Fxq 'plugin add fixture' "$EXEC_LOG"

# Explicit administration owns snapshot updates, including the last uninstall.
admin="$TEST_HOME/admin"
mkdir -p "$admin/plugins/cache/test-market"
cp -R "$CACHE" "$admin/plugins/cache/test-market/safety-hooks"
saved="$admin/plugins/harness-local-inventory.json"
printf '[]\n' >"$saved"
CODEX_HOME="$admin" "$WRAPPER" plugin add fixture
jq -e --arg id "$ID" 'map(.plugin_id) == [$id]' "$saved" >/dev/null
cp "$saved" "$FIXTURE/admin-before"
rc=0
CODEX_HOME="$admin" "$WRAPPER" plugin remove "$ID" || rc=$?
[[ "$rc" == 13 ]] || fail $LINENO
cmp "$saved" "$FIXTURE/admin-before"
rc=0
TEST_LIST_COUNT_FILE="$FIXTURE/admin-count" TEST_MALFORMED_AT=3 CODEX_HOME="$admin" \
  "$WRAPPER" plugin add fixture 2>"$FIXTURE/admin-err" || rc=$?
[[ "$rc" == 70 ]] || fail $LINENO
grep -Fq "could not read Codex plugin inventory" "$FIXTURE/admin-err"
cmp "$saved" "$FIXTURE/admin-before"
CODEX_HOME="$admin" TEST_REMOVED="$FIXTURE/removed" "$WRAPPER" plugin remove "$ID"
jq -e '. == []' "$saved" >/dev/null
[[ ! -e "$admin/plugins/cache/test-market/safety-hooks" ]] || fail $LINENO
CODEX_HOME="$admin" TEST_REMOVED="$FIXTURE/removed" readonly_check "post-removal preflight" 0 "" check
mv "$FIXTURE/removed" "$admin/plugins/cache/test-market/safety-hooks"
CODEX_HOME="$admin" "$WRAPPER" plugin add fixture
cmp "$saved" "$FIXTURE/admin-before"
CODEX_HOME="$admin" TEST_REMOVED="$FIXTURE/removed" "$WRAPPER" plugin marketplace remove test-market
jq -e '. == []' "$saved" >/dev/null
echo "explicit add/remove/marketplace remove refresh 3/3, failed mutation or probe preserves snapshot 2/2"

# #326: a discarded checkout left a generation newer than the registered source.
REWIND="$FIXTURE/rewind"
CACHE="$REWIND/plugins/cache/test-market/safety-hooks"
REWIND_SOURCE="$REPO/plugins/rewind-source"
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
cp -R "$REWIND_SOURCE" "$CACHE/$PRIOR"
rc=0
check_rewind 2>"$FIXTURE/mismatch" || rc=$?
[[ "$rc" == 70 && -d "$CACHE/$PRIOR" && ! -e "$FIXTURE/rewind-launch" ]] || fail $LINENO
grep -Fq "source=$PRIOR active=$ORPHAN" "$FIXTURE/mismatch"
grep -Fq 'docs/codex_plugins.md#recover-a-stale-generation' "$FIXTURE/mismatch"

# Use the actual replacement generation shipped with this tree.
jq '.name = "safety-hooks"' "$HERE/../../harness-magi-codex/.codex-plugin/plugin.json" \
  >"$REWIND_SOURCE/.codex-plugin/plugin.json"
CODEX_HOME="$REWIND" publish "$(commit_source)" >/dev/null
check_rewind
echo "rewind refused 1/1, superseding generation accepted 1/1"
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
TEST_MARKETS=multiple readonly_check "missing fresh inventory generation" 70 "missing generation" probe_local
mkdir -p "$TEST_HOME/.codex/plugins/cache/other/safety-hooks"
cp -R "$SOURCE" "$TEST_HOME/.codex/plugins/cache/other/safety-hooks/1.2.0"
TEST_QUERY_LOG="$FIXTURE/queries" TEST_MARKETS=multiple probe_local
for query in 'plugin marketplace list --json' 'plugin list --json --marketplace test-market' \
             'plugin list --json --marketplace other'; do
  [[ "$(grep -Fxc "$query" "$FIXTURE/queries")" == 2 ]] || fail $LINENO
done
(( $(wc -l <"$FIXTURE/queries") == 6 )) || fail $LINENO
[[ -d "$TEST_HOME/.codex/plugins/cache/other/safety-hooks/1.2.0" ]] || fail $LINENO
inventory="$TEST_HOME/.codex/plugins/harness-local-inventory.json"
jq -e 'map(.marketplace) == ["test-market"]' "$inventory" >/dev/null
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
cmp "$FIXTURE/both" "$inventory"
[[ ! -e "$FIXTURE/unsafe-launch" ]] || fail $LINENO

echo "timeouts 2/2, scoped queries 6/6, malformed markets 4/4, invalid budgets 5/5, override 1/1"
printf 'test_codex_cache_safe: PASS\n'
