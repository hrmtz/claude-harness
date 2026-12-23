#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"
mkdir -p "$HOME/.local/bin"
unset HARNESS_JSONL_BACKUP_DEST HARNESS_JSONL_BACKUP_RECIPIENT HARNESS_JSONL_BACKUP_LOG
backup() { "$BASH" "$ROOT/scripts/backup_jsonl_to_r2.sh" "$@"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

rc=0
backup >"$TMP/out" 2>"$TMP/err" || rc=$?
[ "$rc" -eq 2 ] || fail "missing config returned $rc"
grep -q HARNESS_JSONL_BACKUP_DEST "$TMP/err" || fail "missing config diagnostic"

cat >"$HOME/.local/bin/age" <<'SH'
#!/bin/bash
set -eu
[ "$1" = -r ] && [ "$3" = -o ] && [ -f "$5" ] || exit 1
printf 'fake ciphertext\n' >"$4"
SH
cat >"$HOME/.local/bin/rclone" <<'SH'
#!/bin/bash
set -eu
[[ $1 == copyto && $3 == "$STORE/"* ]] || exit 1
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
for rel in "${paths[@]}"; do
  file="$HARNESS_JSONL_BACKUP_SRC/$rel"
  mkdir -p "${file%/*}"
  printf 'fixture\n' >"$file"
  touch -t 202601010000 "$file"
done
printf '%s\n' "${paths[@]}" | sort >"$TMP/expected"

check_run() {
  local total=$1 uploaded=$2
  shift 2
  : >"$HOME/uploads"
  "$@" >"$TMP/out" || fail "backup failed"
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
echo "backup_jsonl config and incremental paths: PASS"
