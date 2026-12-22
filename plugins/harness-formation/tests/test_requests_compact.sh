#!/usr/bin/env bash
# requests-compact (#176): bounded ASK events without losing request state.
export FORMATION_TEST_FIXTURE=1 FORMATION_TEST_OPERATOR=1
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
FIXTURE="$(mktemp -d)"
trap 'rm -rf "$FIXTURE"' EXIT
unset TMUX TMUX_PANE FORMATION_MAILBOX FORMATION_REQUEST_DIR FORMATION_REQUEST_LOG \
  FORMATION_PARENT FORMATION_PARENT_PANE FORMATION_SELF
export FORMATION_HOME="$FIXTURE/home"

# shellcheck source=/dev/null
source "$HERE/../bin/formation"
[[ "$FORMATION_REQUEST_LOG" == "$FIXTURE"/* ]]   # never the live store
CLI="$HERE/../bin/formation"
ARCHIVE="$FORMATION_REQUEST_DIR/archive"

fail() { echo "FAIL: $*" >&2; exit 1; }
new_id() { jq -r .request_id; }
state() { request_snapshot; }
archives() { find "$ARCHIVE" -name 'events_precompact_*.jsonl.gz' 2>/dev/null | wc -l | tr -d ' '; }
rows() { wc -l <"$FORMATION_REQUEST_LOG" | tr -d ' '; }

# A missing store is not created.
"$CLI" requests-compact | grep -Fq 'nothing to do'
[[ ! -e "$FORMATION_REQUEST_LOG" ]] || fail "compaction created a store"

open_id="$(request_create worker-a parent-a 'still open' RUNNING | new_id)"
ack_id="$(request_create worker-a parent-a 'acked' RUNNING | new_id)"
request_transition "$ack_id" ack parent-a 'first ack' >/dev/null
resolve_id="$(request_create worker-b parent-b 'resolved' READY_TO_MERGE | new_id)"
request_transition "$resolve_id" resolve parent-b approved >/dev/null
remote_mid=01890000-0000-7000-8000-000000000001
remote_id="$(request_create worker-r parent-a 'remote' RUNNING "$remote_mid" | new_id)"
request_transition "$remote_id" ack parent-a done >/dev/null

# jq 1.7 -R damages multibyte text in long rows; kept rows must stay byte-exact.
for pad in '' a aa; do
  printf -v long '%*s' 4000 ''
  request_create worker-long parent-a "$pad${long// /確認}" RUNNING >/dev/null
done

# Malformed rows: bad JSON, a schema-less row for an open id, and a torn tail.
# A valid ASK written after the torn tail must stay visible.
printf '%s\n' '{not-json' >>"$FORMATION_REQUEST_LOG"
jq -cn --arg id "$open_id" '{request_id:$id,event:"broken"}' >>"$FORMATION_REQUEST_LOG"
printf '%s' '{"request_id":"req-torn","event":"ask","sta' >>"$FORMATION_REQUEST_LOG"
after_torn_id="$(request_create worker-a parent-a 'after torn tail' RUNNING | new_id)"
request_current_one "$after_torn_id" | jq -e '.closed == false' >/dev/null ||
  fail "a torn row hid the next ASK"
printf '%s' '{"torn' >>"$FORMATION_REQUEST_LOG"
torn_ack_id="$(request_create worker-a parent-a 'ack after torn tail' RUNNING | new_id)"
printf '%s' '{"torn' >>"$FORMATION_REQUEST_LOG"
request_transition "$torn_ack_id" ack parent-a ok >/dev/null
request_current_one "$torn_ack_id" | jq -e '.closed == true' >/dev/null ||
  fail "a torn row hid the next ACK"

# The torn tail may end in NUL (blocks not written before a power loss), and
# requests.sh must work when sourced alone.
printf '{"cut":\000' >>"$FORMATION_REQUEST_LOG"
nul_id="$(bash -c 'source "$1"; request_create worker-a parent-a "after NUL tail" RUNNING' \
  _ "$HERE/../lib/requests.sh" | new_id)"
request_current_one "$nul_id" | jq -e '.closed == false' >/dev/null ||
  fail "a torn row ending in NUL hid the next ASK"
printf '{"cut":\000\000' >>"$FORMATION_REQUEST_LOG"
request_transition "$nul_id" ack parent-a ok >/dev/null
request_current_one "$nul_id" | jq -e '.closed == true' >/dev/null ||
  fail "a torn row ending in NUL hid the next ACK"

before="$(state)"
cp "$FORMATION_REQUEST_LOG" "$FIXTURE/original"

# Usage errors and dry runs change nothing.
for args in --help --apply '--dry-run extra'; do
  rc=0
  # shellcheck disable=SC2086
  "$CLI" requests-compact $args >/dev/null 2>&1 || rc=$?
  [[ "$rc" == 2 ]] || fail "requests-compact $args returned $rc"
done
"$CLI" requests-compact --dry-run | grep -Fq 'dry run: '
cmp "$FORMATION_REQUEST_LOG" "$FIXTURE/original"
[[ ! -e "$ARCHIVE" ]] || fail "dry run wrote an archive"

chmod 640 "$FORMATION_REQUEST_LOG"
"$CLI" requests-compact | grep -Fq -- '-> 10 (latest event per request)'
[[ "$(state)" == "$before" ]] || fail "compaction changed request state"
[[ "$(rows)" == 10 && "$(archives)" == 1 ]]
[[ "$(python3 -c 'import os,sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777))' \
  "$FORMATION_REQUEST_LOG")" == 0o640 ]] || fail "log mode changed"
gzip -dc "$ARCHIVE"/events_precompact_*.gz | cmp - "$FIXTURE/original"
python3 -I -c 'import sys
old, new = (open(p, "rb").read().split(b"\n") for p in sys.argv[1:])
assert set(new) <= set(old)' "$FIXTURE/original" "$FORMATION_REQUEST_LOG" ||
  fail "a kept row was rewritten"

# A compact log is left alone, without another archive.
"$CLI" requests-compact | grep -Fq 'already compact'
[[ "$(archives)" == 1 ]]

# Fresh processes: exact parent only, then ACK and resolve stay idempotent.
as() { local self="$1"; shift; FORMATION_SELF="$self" "$CLI" "$@"; }
rc=0
as intruder ack "$open_id" stolen >/dev/null 2>&1 || rc=$?
[[ "$rc" == 5 ]] || fail "non-parent ACK after compaction returned $rc"
request_current_one "$open_id" | jq -e '.closed == false' >/dev/null
rc=0
as intruder ack "$ack_id" stolen >/dev/null 2>&1 || rc=$?
[[ "$rc" == 5 ]] || fail "non-parent repeated ACK after compaction returned $rc"
request_transition "$ack_id" ack parent-a again | jq -e \
  '._transitioned == false and .summary == "first ack"' >/dev/null
request_transition "$resolve_id" resolve parent-b again | jq -e \
  '._transitioned == false and .state == "READY_TO_MERGE"' >/dev/null
request_create worker-r parent-a 'remote' RUNNING "$remote_mid" | jq -e --arg id "$remote_id" \
  '.request_id == $id and .created == false' >/dev/null || fail "remote retry made a new ASK"
request_create worker-a parent-a 'still open' RUNNING | jq -e --arg id "$open_id" \
  '.request_id == $id and .created == false' >/dev/null
[[ "$(rows)" == 10 ]] || fail "an idempotent retry appended a row"
as parent-a ack "$open_id" accepted >/dev/null 2>&1 || true   # no pane route here
request_current_one "$open_id" | jq -e '.closed == true and .actor == "parent-a"' >/dev/null ||
  fail "the exact parent could not ACK after compaction"

# Compaction waits for a writer and for a reader, and replaces nothing meanwhile.
for mode in -x -s; do
  # Each round needs a superseded row.
  id="$(request_create worker-lock parent-a "lock $mode" RUNNING | new_id)"
  request_transition "$id" ack parent-a ok >/dev/null
  cp "$FORMATION_REQUEST_LOG" "$FIXTURE/held"
  exec 9<"$FORMATION_REQUEST_LOCK"
  h_flock "$mode" 9
  "$CLI" requests-compact >"$FIXTURE/wait.out" 9<&- &
  pid=$!
  sleep 0.6
  kill -0 "$pid" || fail "compaction ignored a held $mode lock"
  cmp "$FORMATION_REQUEST_LOG" "$FIXTURE/held"
  h_flock -u 9
  exec 9<&-
  wait "$pid"
  grep -Fq 'archive: ' "$FIXTURE/wait.out"
done

# Crash recovery: SIGKILL at each rename. Before the final rename the live log is
# the old generation; the next run completes from it.
REAL_PYTHON="$(command -v python3)"
mkdir "$FIXTURE/bin"
cat >"$FIXTURE/bin/python3" <<'SHIM'
#!/usr/bin/env bash
if [[ "${1:-} ${2:-}" == "-I -c" && "$3" == *_precompact_* ]]; then
  code="import os, signal
def die(*_): os.kill(os.getpid(), signal.SIGKILL)
os.$KILL_AT = die
$3"
  shift 3
  exec "$REAL_PYTHON" -I -c "$code" "$@"
fi
exec "$REAL_PYTHON" "$@"
SHIM
chmod +x "$FIXTURE/bin/python3"
export REAL_PYTHON
id="$(request_create worker-crash parent-a crash RUNNING | new_id)"
request_transition "$id" ack parent-a ok >/dev/null
cp "$FORMATION_REQUEST_LOG" "$FIXTURE/precrash"
before="$(state)"
for step in fsync rename replace; do
  rc=0
  KILL_AT="$step" PATH="$FIXTURE/bin:$PATH" "$CLI" requests-compact >/dev/null 2>&1 || rc=$?
  [[ "$rc" == 137 ]] || fail "crash at $step returned $rc"
  cmp "$FORMATION_REQUEST_LOG" "$FIXTURE/precrash" || fail "crash at $step changed the live log"
  [[ "$(state)" == "$before" ]]
done
[[ -e "$FORMATION_REQUEST_LOG.compact.tmp" ]] || fail "the replace crash left no temp (control)"
"$CLI" requests-compact | grep -Fq 'archive: '
[[ "$(state)" == "$before" && ! -e "$FORMATION_REQUEST_LOG.compact.tmp" ]]

# Another log in the same directory has its own lock but shares the archive. Run
# its compaction just before the first one renames its archive.
second="$FORMATION_REQUEST_DIR/second.jsonl"
for log in "$FORMATION_REQUEST_LOG" "$second"; do
  FORMATION_REQUEST_LOG="$log" bash -c 'source "$1"
    id="$(request_create worker-two parent-a "$2" RUNNING | jq -r .request_id)"
    request_transition "$id" ack parent-a ok >/dev/null' _ "$HERE/../lib/requests.sh" "$log"
  cp "$log" "$FIXTURE/$(basename "$log").two"
done
sed 's/^os[.].KILL_AT = die$/real = os.rename\
def nested(*args):\
    import subprocess\
    env = dict(os.environ, PATH=os.environ[\\"CLEAN_PATH\\"], FORMATION_REQUEST_LOG=os.environ[\\"SECOND\\"])\
    subprocess.run([os.environ[\\"CLI\\"], \\"requests-compact\\"], env=env, check=True)\
    real(*args)\
os.rename = nested/' "$FIXTURE/bin/python3" >"$FIXTURE/nested"
grep -Fq 'os.rename = nested' "$FIXTURE/nested"
mkdir "$FIXTURE/bin2"
install -m 755 "$FIXTURE/nested" "$FIXTURE/bin2/python3"
CLEAN_PATH="$PATH" SECOND="$second" CLI="$CLI" PATH="$FIXTURE/bin2:$PATH" \
  "$CLI" requests-compact >"$FIXTURE/nested.out" || fail "overlapping compaction of two logs failed"
for log in "$FORMATION_REQUEST_LOG" "$second"; do
  found=0
  for file in "$ARCHIVE"/*.gz; do
    if gzip -dc "$file" | cmp -s - "$FIXTURE/$(basename "$log").two"; then found=1; fi
  done
  [[ "$found" == 1 ]] || fail "the original of $(basename "$log") was not archived"
done

# A failed reduction must not replace the log.
id="$(request_create worker-jq parent-a jq RUNNING | new_id)"
request_transition "$id" ack parent-a ok >/dev/null
cp "$FORMATION_REQUEST_LOG" "$FIXTURE/prejq"
rc=0
(_request_latest_lines_unlocked() { echo 0; return 5; }
 request_compact) >/dev/null 2>&1 || rc=$?
[[ "$rc" == 2 ]] || fail "failed reduction returned $rc"
cmp "$FORMATION_REQUEST_LOG" "$FIXTURE/prejq"

# A corrupt byte in the row that jq would keep: refuse, so the sound ASK before it
# stays in the live log. The same rows without that byte compact normally.
utf="$FIXTURE/utf8"
mkdir -p "$utf/requests"
row() {
  printf '{"request_id":"%s","event":"ask","state":"%s","closed":%s,"worker_id":"w","parent_id":"p","question":"q","next_state":"RUNNING","summary":"%b"}\n' "$@"
}
for byte in '\0377' ok; do
  { row req-a WAITING_PARENT false ''; row req-a RUNNING true "$byte"
    row req-b WAITING_PARENT false ''; } >"$utf/requests/events.jsonl"
  cp "$utf/requests/events.jsonl" "$FIXTURE/utf8.before"
  rc=0
  FORMATION_HOME="$utf" bash -c 'unset FORMATION_REQUEST_DIR FORMATION_REQUEST_LOG; exec "$1" requests-compact' \
    _ "$CLI" >"$FIXTURE/utf8.out" 2>&1 || rc=$?
  if [[ "$byte" == ok ]]; then
    [[ "$rc" == 0 && "$(wc -l <"$utf/requests/events.jsonl")" -eq 2 ]] || fail "valid UTF-8 was refused"
  else
    [[ "$rc" == 1 ]] || fail "a corrupt row was compacted"
    grep -Fq 'line 2 is not valid UTF-8' "$FIXTURE/utf8.out"
    cmp "$utf/requests/events.jsonl" "$FIXTURE/utf8.before"
  fi
done

# Concurrent create + ACK, locked and lock-free readers, and compaction.
stop="$FIXTURE/stop"
request_create worker-sentinel parent-a sentinel RUNNING >/dev/null
writer() {
  local n id
  for n in $(seq 1 12); do
    id="$(request_create "race-$1" parent-a "question $n" RUNNING | new_id)"
    if (( n % 2 )); then request_transition "$id" ack parent-a ok >/dev/null; fi
    printf '%s %s\n' "$id" "$((n % 2))"
  done >"$FIXTURE/writer.$1"
}
reader() {
  while [[ ! -e "$stop" ]]; do
    request_unresolved worker-sentinel parent-a | grep -q sentinel || { echo locked; return 1; }
    # formation-stall-watch reads without the lock: one open file must always be
    # one whole generation.
    "$REAL_PYTHON" -c 'import json, sys
rows = [json.loads(l) for l in open(sys.argv[1], "rb").read().split(b"\n")[:-1]]
assert any(r["worker_id"] == "worker-sentinel" for r in rows)' "$FORMATION_REQUEST_LOG" ||
      { echo lock-free; return 1; }
  done
}
compactions_before="$(archives)"
reader & reader_pid=$!
(while [[ ! -e "$stop" ]]; do "$CLI" requests-compact >/dev/null || exit 1; done) & compact_pid=$!
writers=()
for w in 1 2 3; do writer "$w" & writers+=("$!"); done
for pid in "${writers[@]}"; do wait "$pid" || fail "a writer failed during compaction"; done
touch "$stop"
wait "$reader_pid" || fail "a reader saw a partial generation"
wait "$compact_pid" || fail "a concurrent compaction failed"
(( $(archives) > compactions_before )) || fail "no compaction overlapped the writers"
"$CLI" requests-compact >/dev/null
[[ "$(cat "$FIXTURE"/writer.* | wc -l | tr -d ' ')" == 36 ]]
final="$(state)"
while read -r id closed; do
  jq -e --arg id "$id" --argjson closed "$closed" \
    'any(.[]; .request_id == $id and .closed == ($closed == 1))' <<<"$final" >/dev/null ||
    fail "concurrent compaction lost $id (closed=$closed)"
done < <(cat "$FIXTURE"/writer.*)

# A log without one valid event, or behind a symlink, is refused untouched.
other="$FIXTURE/other"
mkdir -p "$other/requests"
printf '%s\n' '{garbage' >"$other/requests/events.jsonl"
rc=0
FORMATION_HOME="$other" bash -c 'unset FORMATION_REQUEST_DIR FORMATION_REQUEST_LOG; exec "$1" requests-compact' \
  _ "$CLI" >/dev/null 2>&1 || rc=$?
[[ "$rc" == 1 && "$(cat "$other/requests/events.jsonl")" == '{garbage' ]]
mv "$other/requests/events.jsonl" "$other/real"
cp "$FIXTURE/original" "$other/real"
ln -s "$other/real" "$other/requests/events.jsonl"
rc=0
FORMATION_HOME="$other" bash -c 'unset FORMATION_REQUEST_DIR FORMATION_REQUEST_LOG; exec "$1" requests-compact' \
  _ "$CLI" >/dev/null 2>&1 || rc=$?
[[ "$rc" == 2 && -L "$other/requests/events.jsonl" ]]
cmp "$other/real" "$FIXTURE/original"

echo "test_requests_compact: PASS"
