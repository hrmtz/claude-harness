#!/usr/bin/env bash
# review_close rewrites the current snapshot. A long multibyte subject must
# survive that rewrite byte-for-byte (#873). jq -R damages a code point that
# straddles its read buffer; the three pads shift a 3-byte run across it.
export FORMATION_TEST_FIXTURE=1 FORMATION_TEST_OPERATOR=1
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
FIXTURE="$(mktemp -d)"
trap 'rm -rf "${FIXTURE:?}"' EXIT
unset TMUX TMUX_PANE FORMATION_MAILBOX FORMATION_REVIEW_DIR FORMATION_REVIEW_LOG \
  FORMATION_PARENT FORMATION_PARENT_PANE FORMATION_SELF
export FORMATION_HOME="$FIXTURE/home"

# shellcheck source=/dev/null
source "$HERE/../lib/reviews.sh"
[[ "$FORMATION_REVIEW_LOG" == "$FIXTURE"/* ]]

fail() { echo "FAIL: $*" >&2; exit 1; }

for pad in '' a aa; do
  review_init
  : >"$FORMATION_REVIEW_LOG"
  printf -v long '%*s' 4000 ''
  subject="${pad}${long// /確認}🎌"
  id="$(review_create reviewer-a requester-a manager-a '' '' "$subject" | jq -r .request_id)"
  [[ "$id" == review-* ]] || fail "create did not return a review id"
  cp "$FORMATION_REVIEW_LOG" "$FIXTURE/before"
  review_close "$id" reviewer-a PASS ok >/dev/null
  python3 -I - "$FORMATION_REVIEW_LOG" "$FIXTURE/before" "$subject" "$pad" <<'PY' || fail "pad ${pad:-empty} lost subject bytes"
import json, sys
log, before, subject, pad = sys.argv[1:]
raw = open(log, "rb").read()
old = open(before, "rb").read()
if not raw.startswith(old):
    sys.exit("close rewrote the original row")
lines = [line for line in raw.split(b"\n") if line]
if len(lines) != 2:
    sys.exit(f"expected 2 rows, got {len(lines)}")
opened = json.loads(lines[0])
closed = json.loads(lines[1])
want = subject.encode()
if opened["subject"].encode() != want or closed["subject"].encode() != want:
    sys.exit("subject bytes changed")
if b"\xef\xbf\xbd" in raw or want not in lines[0] or want not in lines[1]:
    sys.exit("subject was escaped or replaced")
if closed["event"] != "verdict" or closed["closed"] is not True:
    sys.exit("close did not write a verdict snapshot")
for key in ("request_id", "reviewer_id", "requester_id", "manager_id", "created_at"):
    if opened[key] != closed[key]:
        sys.exit(f"{key} changed")
PY
  cp "$FORMATION_REVIEW_LOG" "$FIXTURE/closed"
  review_close "$id" reviewer-a BLOCK later >/dev/null
  cmp -s "$FORMATION_REVIEW_LOG" "$FIXTURE/closed" || fail "pad ${pad:-empty} retry rewrote the log"
done

echo "PASS: long multibyte review subject survives close"
