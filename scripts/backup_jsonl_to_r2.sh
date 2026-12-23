#!/bin/bash
# Encrypted backup of agent session files. See agent-session-backup for source presets.
# Local stays PLAINTEXT (easy owner read); the R2 copy is age-encrypted (no plaintext
# secret in cloud). Incremental via a local mtime manifest — no remote ListObjects (the
# Object-RW R2 token can't list at account level). Restore: see docs (age -d the .age).
#
#   bash scripts/backup_jsonl_to_r2.sh           # incremental sync
#   bash scripts/backup_jsonl_to_r2.sh --full    # ignore manifest, re-encrypt+upload all
set -euo pipefail
umask 077
shopt -s extglob
export PATH="$HOME/.local/bin:$PATH:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
source "$(dirname "${BASH_SOURCE[0]}")/../plugins/harness-core/lib/portable.sh"

SRC="${HARNESS_JSONL_BACKUP_SRC:-$HOME/.claude/projects}"
SRC=${SRC%/}
GLOB="${HARNESS_JSONL_BACKUP_GLOB:-*.jsonl}"
DEST="${HARNESS_JSONL_BACKUP_DEST:-}"
REC="${HARNESS_JSONL_BACKUP_RECIPIENT:-}"      # one or more age recipients, space-separated (encrypt to all)
STATE="${HARNESS_JSONL_BACKUP_STATE:-}"
LOG="${HARNESS_JSONL_BACKUP_LOG:-$HOME/.local/log/hippocampus_backup.log}"

if [[ -z $DEST || $REC != *[![:space:]]* ]]; then
  echo "error: set HARNESS_JSONL_BACKUP_DEST (rclone dest) and HARNESS_JSONL_BACKUP_RECIPIENT (age recipient)" >&2
  exit 2
fi
if [[ -z $STATE ]]; then
  if [[ $SRC != "$HOME/.claude/projects" ]]; then
    echo "error: set a separate HARNESS_JSONL_BACKUP_STATE for each custom source" >&2
    exit 2
  fi
  STATE="$HOME/.local/state/hippocampus_backup"
fi
MANIFEST="$STATE/manifest.tsv"            # relpath \t mtime \t bytes [\t Stage 1 Mac digest]
read -r -a recipients <<<"${REC//$'\n'/ }"
RARGS=(); for r in "${recipients[@]}"; do RARGS+=(-r "$r"); done
mkdir -p "$STATE" "$(dirname "$LOG")"
exec 9>>"$STATE/backup.lock"
h_flock -x 9 0 || { echo "error: cannot lock backup state" >&2; exit 1; }
[ -f "$MANIFEST" ] || : > "$MANIFEST"

FULL=0; [ "${1:-}" = "--full" ] && FULL=1
TMP=$(mktemp -d "${TMPDIR:-/tmp}/agent-session-backup.XXXXXXXXXX")
trap 'rm -rf "$TMP"' EXIT
stage1_mac=0
prior=$MANIFEST
if [[ ${HARNESS_JSONL_BACKUP_MTIME_NS:-} == 1 && -n ${HARNESS_JSONL_BACKUP_HOST:-} ]]; then
  stage1_mac=1
  prior="$TMP/prior"
  cut -f1-3 "$MANIFEST" >"$prior"
fi

# Hash the very stream age receives. A second read can see a later append.
mac_stream() {
  python3 -I -c '
import hashlib, os, sys
path, host, source, rel, proof = sys.argv[1:]
digest = hashlib.sha256(f"{host}\0{source}\0{rel}\0".encode())
binding = digest.hexdigest()
with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        sys.stdout.buffer.write(block)
        digest.update(block)
sys.stdout.buffer.flush()
with open(proof, "w") as out:
    print(binding, digest.hexdigest(), file=out)
' "$input" "$HARNESS_JSONL_BACKUP_HOST" "${DEST##*/}" "$rel" "$TMP/digest"
}

total=0; uploaded=0; skipped=0; failed=0; bytes=0
jsonl=0; unmatched=0; excluded=0; symlinks=0
# Keep the readable part of an incomplete walk and report failure after the uploads.
find "$SRC" \( -type f -o -type l \) -print0 >"$TMP/files" 2>>"$LOG" || failed=1
# Include only known siblings. Walking entire CLI homes would collect unrelated files.
add_history() {
  if [[ -L $1 ]]; then
    symlinks=$((symlinks+1))
  elif [[ -f $1 ]]; then
    if [[ -e $SRC/_history/${1##*/} ]]; then
      echo "error: session path conflicts with reserved _history path" >&2
      exit 1
    fi
    printf '%s\0' "$1" >>"$TMP/files"
  fi
}
case "$SRC" in
  "$HOME/.claude/projects") add_history "$HOME/.claude/history.jsonl" ;;
  "$HOME/.codex/sessions")
    add_history "$HOME/.codex/history.jsonl"
    add_history "$HOME/.codex/session_index.jsonl" ;;
esac
while IFS= read -r -d '' f <&3; do
  if [[ -L $f ]]; then symlinks=$((symlinks+1)); continue; fi
  rel=${f#"$SRC"/}
  if [[ $rel == "$f" ]]; then rel="_history/${f##*/}"; fi
  if [[ $rel != $GLOB ]]; then unmatched=$((unmatched+1)); continue; fi
  # Exclude credentials by name, transient locks and SQLite sidecars.
  case ${f##*/} in
    antigravity-oauth-token-*|auth.json|oauth_creds.json|credentials|credentials.*|.credentials.*|\
    .env|.env.*|.netrc|rclone.conf|*.key|*.pem|*.p12|*.sops.*|*.lock|\
    *.db-wal|*.db-shm|*.db-journal|*.sqlite-wal|*.sqlite-shm|*.sqlite-journal|\
    *.sqlite3-wal|*.sqlite3-shm|*.sqlite3-journal)
      excluded=$((excluded+1)); continue ;;
  esac
  total=$((total+1))
  [[ $rel != *.jsonl ]] || jsonl=$((jsonl+1))
  if [[ $rel == *$'\t'* || $rel == *$'\n'* ]]; then
    echo "error: path cannot be represented in manifest.tsv" >&2
    failed=$((failed+1)); continue
  fi
  if ! meta=$(python3 -I -c '
import os, stat, sys
path = sys.argv[1]
st = os.lstat(path)
if not stat.S_ISREG(st.st_mode):
    sys.exit(1)
mtime, size = st.st_mtime_ns, st.st_size
if path.endswith((".db", ".sqlite", ".sqlite3")):
    try:
        wal = os.lstat(path + "-wal")
    except FileNotFoundError:
        pass
    else:
        mtime = max(mtime, wal.st_mtime_ns)
        size += wal.st_size
# An in-place scrub can preserve length within one second. Keep legacy TSVs compatible.
print(mtime if os.environ.get("HARNESS_JSONL_BACKUP_MTIME_NS") == "1" else mtime // 10**9, size)
' "$f"); then
    failed=$((failed+1)); continue
  fi
  read -r mt sz <<<"$meta"
  printf -v row '%s\t%s\t%s' "$rel" "$mt" "$sz"
  if [ "$FULL" -eq 0 ]; then
    if grep -qxF -- "$row" "$prior"; then
      skipped=$((skipped+1)); continue
    elif [ "$?" -ne 1 ]; then
      exit 1
    fi
  fi
  input=$f
  case $rel in
    *.db|*.sqlite|*.sqlite3)
      # SQLite online backup includes committed WAL pages even with an active writer.
      input="$TMP/snapshot-$total.db"
      if ! h_timeout 120 python3 -I -c '
import pathlib, sqlite3, sys
uri = pathlib.Path(sys.argv[1]).absolute().as_uri() + "?mode=ro"
with sqlite3.connect(uri, uri=True) as src, sqlite3.connect(sys.argv[2]) as dst:
    src.backup(dst)
' "$f" "$input" 2>>"$LOG"; then
        failed=$((failed+1)); continue
      fi ;;
  esac
  enc="$TMP/enc.age"
  if ((stage1_mac)); then
    if ! mac_stream 2>/dev/null | age "${RARGS[@]}" -o "$enc" 2>/dev/null; then
      failed=$((failed+1)); continue
    fi
    read -r binding digest <"$TMP/digest"
    row+=$'\t'"$digest"
  elif ! age "${RARGS[@]}" -o "$enc" "$input" 2>/dev/null; then
    failed=$((failed+1)); continue
  fi
  if [[ $input != "$f" ]]; then rm -f "$input"; fi
  if h_timeout 120 rclone copyto "$enc" "$DEST/$rel.age" 2>>"$LOG"; then
    if [[ $stage1_mac == 1 && -n ${HARNESS_JSONL_BACKUP_INITIAL:-} ]]; then
      printf '%s\t%s\n' "$binding" "$digest" >>"$HARNESS_JSONL_BACKUP_INITIAL"
    fi
    # Match the first field literally, including brackets and backslashes.
    REL="$rel" awk 'index($0, ENVIRON["REL"] "\t") != 1' "$MANIFEST" > "$MANIFEST.new"
    printf '%s\n' "$row" >> "$MANIFEST.new"
    mv "$MANIFEST.new" "$MANIFEST"
    uploaded=$((uploaded+1)); bytes=$((bytes+sz))
  else
    failed=$((failed+1))
  fi
done 3< "$TMP/files"

# manifest.json artifact (canonical_artifact_preservation): counts only, no secrets
NOW=$(date +%s)
printf '{"updated_epoch":%s,"total_jsonl":%s,"total_files":%s,"uploaded_this_run":%s,"skipped":%s,"failed":%s,"unmatched":%s,"excluded":%s,"symlinks":%s,"recipients":%s}\n' \
  "$NOW" "$jsonl" "$total" "$uploaded" "$skipped" "$failed" "$unmatched" "$excluded" "$symlinks" "${#recipients[@]}" > "$TMP/_manifest.json"
summary="$(date -u +%Y-%m-%dT%H:%M:%SZ) backup: total=$total uploaded=$uploaded skipped=$skipped failed=$failed bytes=$bytes unmatched=$unmatched excluded=$excluded symlinks=$symlinks"
echo "$summary" >>"$LOG"
# Cron may already append stdout to this log. Bash -ef disagrees on macOS /dev/fd.
if ! python3 -I -c 'import os, sys; sys.exit(not os.path.samefile(1, sys.argv[1]))' "$LOG"; then
  echo "$summary"
fi
h_timeout 30 rclone copyto "$TMP/_manifest.json" "$DEST/_manifest.json" 2>>"$LOG" || {
  echo "error: failed to upload backup counts" >&2
  exit 1
}
[ "$failed" -eq 0 ]
