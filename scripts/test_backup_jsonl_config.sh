#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home" TMPDIR="$TMP"
mkdir -p "$HOME/.local/bin"
unset HARNESS_JSONL_BACKUP_DEST HARNESS_JSONL_BACKUP_RECIPIENT HARNESS_JSONL_BACKUP_LOG
unset HARNESS_JSONL_BACKUP_GLOB HARNESS_JSONL_BACKUP_LEGACY HARNESS_JSONL_BACKUP_STATE HARNESS_JSONL_BACKUP_SRC
backup() { "$BASH" "$ROOT/scripts/backup_jsonl_to_r2.sh" "$@"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

expect_status() {
  local want=$1 rc=0
  shift
  "$@" >"$TMP/out" 2>"$TMP/err" || rc=$?
  [ "$rc" -eq "$want" ] || fail "expected exit $want, got $rc"
}
expect_status 2 backup
grep -q HARNESS_JSONL_BACKUP_DEST "$TMP/err" || fail "missing config diagnostic"

cat >"$HOME/.local/bin/age" <<'SH'
#!/bin/bash
set -eu
[[ $1 == -r && $3 == -o && $5 == "$TMPDIR/"* ]] || exit 1
cp "$5" "$4"
SH
cat >"$HOME/.local/bin/rclone" <<'SH'
#!/bin/bash
set -eu
[[ $1 == copyto && $3 == "$STORE/"* ]] || exit 1
[[ $3 != "${FAIL_COPY:-}" ]] || exit 1
mkdir -p "${3%/*}"
cp "$2" "$3"
if [[ $3 != */_manifest.json ]]; then printf '%s\n' "$3" >>"$HOME/uploads"; fi
SH
chmod +x "$HOME/.local/bin/"{age,rclone}
export STORE="$TMP/store"
export HARNESS_JSONL_BACKUP_DEST="$STORE/direct" HARNESS_JSONL_BACKUP_RECIPIENT=test
export HARNESS_JSONL_BACKUP_SRC="$TMP/source" HARNESS_JSONL_BACKUP_STATE="$TMP/state"
uuid=12345678-1234-4567-89ab-123456789abc
paths=(
  "-home-hrmtz-projects-X/$uuid.jsonl"
  "-Users-hrmtz-projects-X/$uuid.jsonl"
  "2026/12/23/rollout-2026-12-23T01-02-03-$uuid.jsonl"
  "%2FUsers%2Fhrmtz%2Fprojects%2FX/$uuid/chat_history.jsonl"
  "project with spaces/a.jsonl"
  "project with spaces/[ab].jsonl"
)
fixture() {
  mkdir -p "${1%/*}"
  case $1 in
    *.db|*.sqlite) python3 -I -c 'import sqlite3, sys; sqlite3.connect(sys.argv[1]).execute("CREATE TABLE t (n)")' "$1" ;;
    *) printf 'fixture\n' >"$1" ;;
  esac
  touch -t 202601010000 "$1"
}
for rel in "${paths[@]}"; do fixture "$HARNESS_JSONL_BACKUP_SRC/$rel"; done
printf '%s\n' "${paths[@]}" | sort >"$TMP/expected"

check_run() {
  local total=$1 uploaded=$2
  shift 2
  : >"$HOME/uploads"
  "$@" >"$TMP/out" || fail "${2:-direct} backup failed: $(cat "$TMP/out")"
  grep -qF "total=$total uploaded=$uploaded skipped=$((total-uploaded)) failed=0" "$TMP/out" ||
    fail "expected $uploaded uploads out of $total"
  [ "$(wc -l <"$HOME/uploads")" -eq "$uploaded" ] || fail "wrong copy count"
}
check_paths() {
  check_run "${#paths[@]}" "$1" backup
  cut -f1 "$HARNESS_JSONL_BACKUP_STATE/manifest.tsv" | sort >"$TMP/actual"
  cmp -s "$TMP/expected" "$TMP/actual" || fail "missing or duplicate manifest path"
}
check_paths "${#paths[@]}"
check_paths 0
for rel in "${paths[0]}" "${paths[5]}"; do
  touch -t 202601010001 "$HARNESS_JSONL_BACKUP_SRC/$rel"
  check_paths 1
  grep -qxF -- "$HARNESS_JSONL_BACKUP_DEST/$rel.age" "$HOME/uploads" || fail "wrong path uploaded"
  check_paths 0
done
# Only grep status 1 means a missing row.
printf '#!/bin/bash\nexit 2\n' >"$HOME/.local/bin/grep"
chmod +x "$HOME/.local/bin/grep"
expect_status 1 backup
[ ! -s "$HOME/uploads" ] || fail "lookup error triggered an upload"
mv "$HOME/.local/bin/grep" "$TMP/failed-grep"
echo "backup_jsonl config and incremental paths: PASS"

(
  export HARNESS_JSONL_BACKUP_SRC="$TMP/walk" HARNESS_JSONL_BACKUP_STATE="$TMP/walk-state"
  export HARNESS_JSONL_BACKUP_LOG="$TMP/walk.log" HARNESS_JSONL_BACKUP_DEST="$STORE/walk"
  fixture "$TMP/walk/readable.jsonl"
  mkdir "$TMP/walk/locked" "$TMP/walk/gone"
  chmod 000 "$TMP/walk/locked"
  # Remove the second search root while find is visiting the first, without a timing race.
  cat >"$HOME/.local/bin/find" <<'SH'
#!/bin/bash
root=$1
shift
exec /usr/bin/find "$root" "$root/gone" -path "$root" -exec rmdir "$root/gone" \; -o "$@"
SH
  chmod +x "$HOME/.local/bin/find"
  expect_status 1 backup
  mv "$HOME/.local/bin/find" "$TMP/walk-find"
  if [[ ! -r $TMP/walk/locked ]]; then
    grep -qF '/locked' "$TMP/walk.log" || fail "unreadable directory not logged"
  fi
  chmod 700 "$TMP/walk/locked"
  grep -qF '/gone' "$TMP/walk.log" || fail "vanished directory not logged"
  grep -qF 'uploaded=1 skipped=0 failed=1' "$TMP/walk.log" || fail "partial run summary"
  [ -f "$STORE/walk/readable.jsonl.age" ] || fail "readable file lost on find error"
  grep -qF '"failed":1' "$STORE/walk/_manifest.json" || fail "missing partial run counts"
  # The cron template appends both streams to the same log.
  backup >>"$TMP/walk.log" 2>&1
  [ "$(grep -c 'uploaded=0 skipped=1 failed=0' "$TMP/walk.log")" -eq 1 ] || fail "expected one retry summary"
)
echo "backup_jsonl partial directory walk: PASS"

unset HARNESS_JSONL_BACKUP_STATE
expect_status 2 backup
unset HARNESS_JSONL_BACKUP_SRC
wrapper="$HOME/.local/bin/agent-session-backup"
ln -s "$ROOT/scripts/agent-session-backup" "$wrapper"
export HARNESS_JSONL_BACKUP_DEST="$STORE/" HARNESS_JSONL_BACKUP_HOST=host-a
state="$HOME/.local/state/agent-session-backup/host-a"
expect_status 2 "$wrapper" unknown
HARNESS_JSONL_BACKUP_DEST= expect_status 2 "$wrapper" grok
HARNESS_JSONL_BACKUP_RECIPIENT= expect_status 2 "$wrapper" grok
HARNESS_JSONL_BACKUP_HOST=../bad expect_status 2 "$wrapper" grok
HARNESS_JSONL_BACKUP_LEGACY=1 expect_status 2 "$wrapper" grok
grep -qF 'HARNESS_JSONL_BACKUP_HOST=chichibu' "$TMP/err" || fail "missing legacy host hint"

check_source() {
  local name=$1 root=$2 unmatched=$3 excluded=$4 rel
  shift 4
  for rel in "$@"; do
    case "$rel" in
      _history/*) fixture "${root%/*}/${rel#_history/}" ;;
      *) fixture "$root/$rel" ;;
    esac
  done
  check_run "$#" "$#" "$wrapper" "$name"
  grep -qF "unmatched=$unmatched excluded=$excluded" "$TMP/out" || fail "$name exclusion counts"
  for rel in "$@"; do
    [ -f "$STORE/host-a/$name/$rel.age" ] || fail "$name object missing"
  done
  [ "$(wc -l <"$state/$name/manifest.tsv")" -eq "$#" ] || fail "$name manifest"
  [ -s "$HOME/.local/log/agent-session-backup-$name.log" ] || fail "$name log"
  check_run "$#" 0 "$wrapper" "$name"
  touch -t 202601010001 "$root/$1"
  check_run "$#" 1 "$wrapper" "$name"
}
claude="$HOME/.claude/projects"
grok="$HOME/.grok/sessions"
kimi="$HOME/.kimi-code"
agy="$HOME/.gemini/antigravity-cli"
fixture "$claude/other.txt"
ln -s "$claude/other.txt" "$claude/link.jsonl"
check_source claude "$claude" 1 0 "${paths[0]}" "${paths[1]}" _history/history.jsonl
grep -qF 'symlinks=1' "$TMP/out" || fail "uncounted symlink"
grep -qF '"symlinks":1' "$STORE/host-a/claude/_manifest.json" || fail "missing symlink count"
check_source codex "$HOME/.codex/sessions" 0 0 "${paths[2]}" _history/history.jsonl _history/session_index.jsonl
gdir=${paths[3]%/*}
fixture "$grok/$gdir/summary.json.lock"
check_source grok "$grok" 0 1 "${paths[3]}" "$gdir/summary.json" "$gdir/title_refresh_idx" session_search.sqlite
fixture "$kimi/logs/other.log"
check_source kimi "$kimi" 1 0 "sessions/project/$uuid/state.json" \
  "sessions/project/$uuid/wires/0/wire.jsonl" session_index.jsonl
mkdir -p "$agy"
touch "$agy/antigravity-oauth-token-unified" "$agy/antigravity-oauth-token-unified-session"
for rel in builtin/pkg/index.js cache/marketplace.json updater/version; do fixture "$agy/$rel"; done
db="conversations/$uuid.db"
check_source agy "$agy" 3 2 "brain/$uuid/steps.jsonl" settings.json log/agy.log "implicit/$uuid.pb" "$db"
check_run 3 3 "$wrapper" claude --full
HARNESS_JSONL_BACKUP_HOST=host-b check_run 3 3 "$wrapper" claude
[ -f "$STORE/host-b/claude/${paths[0]}.age" ] || fail "second host prefix"
(
  source "$ROOT/plugins/harness-core/lib/portable.sh"
  exec 9>>"$state/claude/backup.lock"
  h_flock -x 9 0
  expect_status 1 "$wrapper" claude
  grep -qF "cannot lock backup state" "$TMP/err" || fail "concurrent writer"
  check_run 3 0 "$wrapper" codex
)
(
  export HARNESS_JSONL_BACKUP_LEGACY=1 HARNESS_JSONL_BACKUP_HOST=chichibu
  # Pre-existing TSV rows from the installed wrapper, independent of the new writer.
  export HOME="$TMP/chichibu" TZ=UTC
  mkdir -p "$HOME/.local"
  ln -s "$TMP/home/.local/bin" "$HOME/.local/bin"
  for name in claude codex; do
    if [[ $name == claude ]]; then root="$HOME/.claude/projects"; rel=${paths[0]}
    else root="$HOME/.codex/sessions"; rel=${paths[2]}; fi
    fixture "$root/$rel"
    old="$HOME/.local/state/agent-session-backup/$name"
    mkdir -p "$old"
    printf '%s\t1767225600\t8\n' "$rel" >"$old/manifest.tsv"
    check_run 1 0 "$wrapper" "$name"
    HARNESS_JSONL_BACKUP_SRC="$root" HARNESS_JSONL_BACKUP_STATE="$old" \
      HARNESS_JSONL_BACKUP_DEST="$STORE/$name" check_run 1 0 backup
    [ -f "$STORE/$name/_manifest.json" ] || fail "legacy prefix"
  done
  export HARNESS_JSONL_BACKUP_STATE="$TMP/old-state"
  check_run 1 1 "$wrapper" claude
  [ -f "$STORE/claude/${paths[0]}.age" ] || fail "legacy prefix"
  [ -f "$TMP/old-state/manifest.tsv" ] || fail "legacy state override"
  check_run 1 0 "$wrapper" claude

  # Old direct cron calls set neither STATE nor LEGACY.
  unset HARNESS_JSONL_BACKUP_STATE HARNESS_JSONL_BACKUP_LEGACY
  old="$HOME/.local/state/hippocampus_backup"
  mkdir -p "$old"
  cp "$HOME/.local/state/agent-session-backup/claude/manifest.tsv" "$old/manifest.tsv"
  ln -s missing "$HOME/.claude/history.jsonl"
  check_run 1 0 backup
  grep -qF 'symlinks=1' "$TMP/out" || fail "uncounted history symlink"
)
touch -t 202601010002 "$claude/${paths[0]}"
FAIL_COPY="$STORE/host-a/claude/${paths[0]}.age" expect_status 1 "$wrapper" claude
check_run 3 1 "$wrapper" claude
FAIL_COPY="$STORE/host-a/claude/_manifest.json" expect_status 1 "$wrapper" claude
echo "backup_jsonl source selection, prefixes and retry: PASS"

# Keep the writer open. A raw copy of the main DB would miss these commits.
python3 -I - "$wrapper" "$agy/$db" "$STORE/host-a/agy/$db.age" <<'PY'
import pathlib, sqlite3, subprocess, sys
from contextlib import closing

wrapper, path, obj = sys.argv[1:]
def check(uploads, rows):
    summary = subprocess.check_output([wrapper, "agy"], text=True)
    assert f"uploaded={uploads} " in summary and "excluded=4" in summary
    uri = pathlib.Path(obj).as_uri() + "?immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert restored.execute("SELECT count(*) FROM t").fetchone() == (rows,)

with closing(sqlite3.connect(path)) as db:
    assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    db.execute("INSERT INTO t VALUES (1)")
    db.commit()
    db.execute("INSERT INTO t VALUES (2)")
    check(1, 1)
    check(0, 1)
    db.commit()
    check(1, 2)
PY
(
  export HARNESS_JSONL_BACKUP_SRC="$TMP/bad-db" HARNESS_JSONL_BACKUP_GLOB='*'
  export HARNESS_JSONL_BACKUP_STATE="$TMP/bad-db-state"
  mkdir "$HARNESS_JSONL_BACKUP_SRC"
  printf 'invalid database fixture\n' >"$HARNESS_JSONL_BACKUP_SRC/broken.db"
  expect_status 1 backup
  grep -qF 'uploaded=0 skipped=0 failed=1' "$TMP/out" || fail "raw DB fallback"
  [ ! -s "$HARNESS_JSONL_BACKUP_STATE/manifest.tsv" ] || fail "bad snapshot marked complete"
)
echo "backup_jsonl live SQLite snapshot: PASS"

if ! command -v age >/dev/null || ! command -v age-keygen >/dev/null; then
  echo "backup_jsonl cross-host recovery: SKIP (requires age and age-keygen)"
  exit 0
fi

# The sender sees only two public recipients. Recovery gets only the second identity.
mv "$HOME/.local/bin/age" "$TMP/fake-age"
recovery="$TMP/recovery"
mkdir "$recovery"
age-keygen -o "$TMP/other-id" 2>/dev/null
age-keygen -o "$recovery/id" 2>/dev/null
recipients="$(age-keygen -y "$TMP/other-id")"$'\n'"$(age-keygen -y "$recovery/id")"
env -i HOME="$HOME" PATH="$PATH" STORE="$STORE" HARNESS_JSONL_BACKUP_HOST=host-a \
  HARNESS_JSONL_BACKUP_DEST="$STORE/cross" HARNESS_JSONL_BACKUP_RECIPIENT="$recipients" \
  "$wrapper" grok --full >"$TMP/out"
obj="$STORE/cross/host-a/grok/${paths[3]}.age"
grep -qF '"recipients":2' "$STORE/cross/host-a/grok/_manifest.json" || fail "multi-line recipients"
env -i HOME="$recovery" PATH="$PATH" age -d -i "$recovery/id" -o "$recovery/restored" "$obj"
cmp -s "$grok/${paths[3]}" "$recovery/restored" || fail "recovery identity round trip"
echo "backup_jsonl cross-host recovery: PASS"
