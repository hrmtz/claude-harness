#!/bin/bash
# Encrypted backup of agent session jsonl (default ~/.claude/projects; HARNESS_JSONL_BACKUP_SRC=~/.codex/sessions
# for Codex) to rclone.
# Local stays PLAINTEXT (easy owner read); the R2 copy is age-encrypted (no plaintext
# secret in cloud). Incremental via a local mtime manifest — no remote ListObjects (the
# Object-RW R2 token can't list at account level). Restore: see docs (age -d the .age).
#
#   bash scripts/backup_jsonl_to_r2.sh           # incremental sync
#   bash scripts/backup_jsonl_to_r2.sh --full    # ignore manifest, re-encrypt+upload all
set -euo pipefail
umask 077
export PATH="$HOME/.local/bin:$PATH:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
source "$(dirname "${BASH_SOURCE[0]}")/../plugins/harness-core/lib/portable.sh"

SRC="${HARNESS_JSONL_BACKUP_SRC:-$HOME/.claude/projects}"
SRC=${SRC%/}
DEST="${HARNESS_JSONL_BACKUP_DEST:-}"
REC="${HARNESS_JSONL_BACKUP_RECIPIENT:-}"      # one or more age recipients, space-separated (encrypt to all)
STATE="${HARNESS_JSONL_BACKUP_STATE:-$HOME/.local/state/hippocampus_backup}"
MANIFEST="$STATE/manifest.tsv"            # relpath \t mtime \t bytes
LOG="${HARNESS_JSONL_BACKUP_LOG:-$HOME/.local/log/hippocampus_backup.log}"

if [ -z "$DEST" ] || [ -z "$REC" ]; then
  echo "error: set HARNESS_JSONL_BACKUP_DEST (rclone dest) and HARNESS_JSONL_BACKUP_RECIPIENT (age recipient)" >&2
  exit 2
fi
RARGS=(); for r in $REC; do RARGS+=(-r "$r"); done
mkdir -p "$STATE" "$(dirname "$LOG")"
[ -f "$MANIFEST" ] || : > "$MANIFEST"

FULL=0; [ "${1:-}" = "--full" ] && FULL=1
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

find "$SRC" -type f -name '*.jsonl' -print0 >"$TMP/files"
total=0; uploaded=0; skipped=0; failed=0; bytes=0
while IFS= read -r -d '' f; do
  total=$((total+1))
  rel=${f#"$SRC"/}
  if [[ $rel == *$'\t'* || $rel == *$'\n'* ]]; then
    echo "error: path cannot be represented in manifest.tsv" >&2
    failed=$((failed+1)); continue
  fi
  if ! meta=$(python3 -I -c '
import os, sys
st = os.stat(sys.argv[1])
print(st.st_mtime_ns // 10**9, st.st_size)
' "$f"); then
    failed=$((failed+1)); continue
  fi
  read -r mt sz <<<"$meta"
  printf -v row '%s\t%s\t%s' "$rel" "$mt" "$sz"
  if [ "$FULL" -eq 0 ]; then
    if grep -qxF -- "$row" "$MANIFEST"; then
      skipped=$((skipped+1)); continue
    elif [ "$?" -ne 1 ]; then
      exit 1
    fi
  fi
  enc="$TMP/enc.age"
  if ! age "${RARGS[@]}" -o "$enc" "$f" 2>/dev/null; then failed=$((failed+1)); continue; fi
  if h_timeout 120 rclone copyto "$enc" "$DEST/$rel.age" 2>>"$LOG"; then
    # Match the first field literally, including brackets and backslashes.
    REL="$rel" awk 'index($0, ENVIRON["REL"] "\t") != 1' "$MANIFEST" > "$MANIFEST.new"
    printf '%s\n' "$row" >> "$MANIFEST.new"
    mv "$MANIFEST.new" "$MANIFEST"
    uploaded=$((uploaded+1)); bytes=$((bytes+sz))
  else
    failed=$((failed+1))
  fi
done < "$TMP/files"

# manifest.json artifact (canonical_artifact_preservation): counts only, no secrets
NOW=$(date +%s)
printf '{"updated_epoch":%s,"total_jsonl":%s,"uploaded_this_run":%s,"skipped":%s,"failed":%s,"recipients":%s}\n' \
  "$NOW" "$total" "$uploaded" "$skipped" "$failed" "$(( ${#RARGS[@]} / 2 ))" > "$TMP/_manifest.json"
h_timeout 30 rclone copyto "$TMP/_manifest.json" "$DEST/_manifest.json" 2>>"$LOG" || true

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) backup: total=$total uploaded=$uploaded skipped=$skipped failed=$failed bytes=$bytes" | tee -a "$LOG"
[ "$failed" -eq 0 ]
