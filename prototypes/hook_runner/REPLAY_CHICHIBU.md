# Run the offline comparison on chichibu

Use this single procedure for PR and merged kits. The parent runs it locally
on Linux amd64 with Bash, Python 3.10+, Git supporting `--config-env`
and `--path-format`, `nice`, `ionice` and Docker on `/var/run/docker.sock`.
The live checkout supplies a local copy
and the origin URL only. After the copy, deploys can switch branches,
pull or run GC there while the comparison runs.

## Inputs

Export these variables before running the block below.

- `BUILD_DIR` is the absolute path of the unpacked kit. Its verified
  `PR_HEAD` file selects the detached runner commit, including after merge.
- `KIT_SHA256` is the lead's separately supplied SHA-256 of `SHA256SUMS`.
- `DEV_HEAD` is the full, 40-character dev commit supplied for both gates.
  For a merged-head measurement use the same commit as the runner. Supply
  an older dev commit only for an intentional comparison. Both hashes
  are printed before replay.
- `FIXTURE` is the absolute local path of the pinned hippocampus-mcp
  `scripts/test_scrub_fixtures.py`. The runner checks the Git blob and
  SHA-256 before mounting it read-only. Keep it outside the checkout.
- Optional `WORKERS` sets the positive number of parallel replay containers.
  The default is 1. Choose it at run time to leave room for live work.
  Each nonempty contiguous shard gets its own private tmpfs and runs
  all five controls first. Global sequence numbers determine guard order
  and the order of the merged evidence. Replay is all-or-nothing. A failed
  control, worker stall or process error invalidates the run with exit 2.
  A guard verdict of `timeout` counts as an unexplained difference.
- Optional `LOG_ROOT` selects a private local copy with the original
  home-relative paths listed below. Leave it unset for live logs.
  This changes only the log reader. Do not change `HOME`.
  For a static copy, `find "$LOG_ROOT" -type l` must print nothing.
  The block checks this locally without displaying any paths. If it
  fails, check how the copy was made. Do not follow links to other data.

Set `COUNT_ONLY=1` for `--count-only`. It prints the selected count,
found and excluded counts per CLI, and `distinct-input` across requests
after removing tool, session and turn IDs and their derived fields.
Codex block candidates are provisional until replay. The static parser
can use Docker, but this mode needs no fixture and runs neither guard
nor the synthetic gate. It does not sample or collapse inputs.

To interrupt replay, send TERM to the Python replay process. Exit 2 and
`report/coverage.partial.md` marked PARTIAL give counts only. They cannot
pass either gate. After TERM, check for leftover containers with
`docker --host unix:///var/run/docker.sock ps --filter label=stage7.dockerfile --format '{{.ID}}'`.
With no other replay running, the output should be empty. Investigate
any remaining containers before resuming.

Set `RESUME` to the printed absolute checkpoint directory
for `--resume` and rerun the same block with the same kit, frozen commit,
image, binary and unchanged log snapshot. A new report directory is used.
The worker count may change. The runner checks the snapshot and build
binding again, reruns controls and validates each saved result against
its global sequence and rebuilt input before reusing it. Missing results
run normally. An unterminated final journal line is discarded and its
call runs again. Other corruption or a changed snapshot fails closed.
Use a static `LOG_ROOT` if new log entries are likely.

To check a completed snapshot-based run without repeating the guards,
also set `PROOF_REPORT` to the original report directory and
`REPORT_SHA256` to the digest printed by that run. This mode uses the new
kit's reader and checks the recorded log hashes, including exact prefixes
of growing files. New reports record the original byte length to handle
appends to a final row without a newline. Older reports need the original
end to be a line boundary or EOF. The proof leaves reports untouched and, without
`RERUN_IDS`, needs neither Docker nor the fixture. Unset both proof variables for a fresh replay.

To rejudge exactly two unexplained records under a changed comparison (#753),
also set `RERUN_IDS` to their two tool_use_ids, separated by a space. The
proof then builds the image, rebuilds only those two calls from the snapshot
logs and runs each once through the replay worker (old shell and Go), after
the worker's usual controls on the first call the record holds as equal.
Both answers must hash to the record's old and new answers, otherwise it
fails. It prints `2 calls rerun, N from the record` and the new matches; it
is not a full replay and does not rewrite the report.

## Disk and progress

Check free space with `df -h /tmp`. Allow room for one private copy of
the selected logs (about 19 GB on the first chichibu scan), a full Git
object copy, two detached worktrees and the report. The separate 0700
checkpoint directory holds only hashes, global sequence numbers and
enumerated results. It is removed after a completed run. An interruption
before replay begins may leave no checkpoint.
A file changed during copying or a directory lost during discovery
counts under `vanished-before-snapshot`. The snapshot is deleted after
extraction, including on failure. The static parser uses up to 256 cells
and 4 MiB of escaped JSON per container, including its probe, with a
256 MiB Node heap.

Before and after the run, `ls -d /tmp/.stage7-logs-* 2>/dev/null` must
print nothing. SIGKILL or an OOM kill can leave raw copies behind.
Keep paths local. Confirm the owning run has ended and no replay or proof
scan is in progress. Use `stat` and `findmnt` to check the exact directory.
Verify your UID, mode 0700, creation time matching the failed run, no
symlink or mount, and only regular files named by 64 hex digits or
`SHA256SUMS`. If anything is uncertain, leave it alone. Otherwise set
`stale` to that one absolute directory and use
`rm -rI --one-file-system -- "${stale:?}"` without sudo or a glob.
Repeat the empty check.

Build the image while the host is idle. `dockerd` performs the build,
so client-side priority settings have no effect on that step. The
Dockerfile label and image ID are checked before replay. Source fetches
and image preparation can use the network. The measurements run offline.

Within five minutes check for `snapshotting logs`
and disk activity. After `snapshot files`, check for `selected N`,
`controls OK` and `replayed 1 / N`. Overall and per-shard progress includes
checked provisional candidates and resumed results. Updates appear every
500 calls and at completion. If progress stops, check `ps -C python3 -o pid,etime,pcpu,comm`
and `docker stats --no-stream --format '{{.ID}} {{.CPUPerc}} {{.MemUsage}}'`
in a second terminal. The synthetic gate has no per-case output.

## Run in Bash

```bash
(
set -euo pipefail
umask 077
shopt -u nullglob failglob
build=${BUILD_DIR:?}
test "${build:0:1}" = /
(
  cd "$build"
  printf '%s  SHA256SUMS\n' "${KIT_SHA256:?}" | sha256sum -c -
  sha256sum -c SHA256SUMS --quiet
)
head=$(cat "$build/PR_HEAD")
dev=${DEV_HEAD:?supply the frozen dev commit}
logs=${LOG_ROOT:-$HOME}
workers=${WORKERS:-1}
count_only=${COUNT_ONLY:-0}
[[ $head =~ ^[0-9a-f]{40}$ && $dev =~ ^[0-9a-f]{40}$ ]]
[[ $workers =~ ^[1-9][0-9]*$ && $count_only =~ ^[01]$ ]]
resume=()
if test -n "${RESUME:-}"; then
  [[ $RESUME == /* && -d $RESUME && ! -L $RESUME && $count_only == 0 ]]
  resume=(--resume "$RESUME")
fi
if test -n "${LOG_ROOT:-}"; then
  [[ $LOG_ROOT == /* && -d $LOG_ROOT && ! -L $LOG_ROOT ]] || exit 2
  link=$(find "$LOG_ROOT" -type l -print -quit 2>/dev/null) || exit 2
  if test -n "$link"; then
    printf '%s\n' 'LOG_ROOT contains a symlink' >&2
    exit 2
  fi
fi
if ls -d /tmp/.stage7-logs-* 2>/dev/null; then exit 2; fi
unset GIT_DIR GIT_COMMON_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
dispatcher=$(readlink -f "$(command -v harness-hook)")
live=$(git -C "$(dirname "$dispatcher")" rev-parse --show-toplevel)
test "$dispatcher" = "$live/plugins/harness-core/bin/harness-hook"
root=$(mktemp -d /tmp/stage7b-checkout.XXXXXXXX)
private=$root/repo.git
work=$root/runner
cleanup() {
  cd "$HOME"
  python3 -IB -c 'import shutil, sys; shutil.rmtree(sys.argv[1])' "$root"
  if ls -d /tmp/.stage7-logs-* 2>/dev/null; then exit 2; fi
}
trap cleanup EXIT
upstream=$(git -C "$live" remote get-url origin)
git clone --bare --no-hardlinks --dissociate --no-tags "$live" "$private"
test "$(git -C "$private" rev-parse --absolute-git-dir)" = "$private"
test "$(git -C "$private" rev-parse --is-bare-repository)" = true
test ! -e "$private/objects/info/alternates"
for oid in "$head" "$dev"; do
  if ! git -C "$private" cat-file -e "$oid^{commit}" 2>/dev/null; then
    SOURCE_URL=$upstream git -C "$private" --config-env=remote.source.url=SOURCE_URL fetch --no-tags source "$oid"
  fi
  test "$(git -C "$private" rev-parse --verify "$oid^{commit}")" = "$oid"
done
git -C "$private" worktree add --detach "$work" "$head"
cd "$work"
test "$(git rev-parse --path-format=absolute --git-common-dir)" = "$private"
test "$(git rev-parse HEAD)" = "$head"
test "$(git rev-parse --abbrev-ref HEAD)" = HEAD
test "$(readlink -f plugins/harness-core/bin/harness-hook)" != "$dispatcher"
p=prototypes/hook_runner
cmp -s "$build/REPLAY_CHICHIBU.md" "$p/REPLAY_CHICHIBU.md"
if test -n "${PROOF_REPORT:-}"; then
  [[ -z ${RESUME:-} && $count_only == 0 ]]
  rerun=()
  if test -n "${RERUN_IDS:-}"; then
    bash "$p/harness/build_image.sh"
    for id in $RERUN_IDS; do rerun+=(--rerun "$id"); done
    rerun+=(--build "$build")
  fi
  nice -n 19 ionice -c3 python3 -IB -u "$p/harness/prove_candidates.py" \
    "$PROOF_REPORT" --sha256 "${REPORT_SHA256:?}" --log-root "$logs" "${rerun[@]}"
  exit 0
fi
test -z "${REPORT_SHA256:-}"
printf 'Runner %s\nFrozen dev %s\n' "$head" "$dev"
bash "$p/harness/build_image.sh"
if test "$count_only" = 1; then
  nice -n 19 ionice -c3 python3 -IB -u "$p/harness/replay.py" --count-only --log-root "$logs"
  exit 0
fi
fixture=${FIXTURE:?}
test "${fixture:0:1}" = /
test -f "$fixture"
test ! -L "$fixture"
base=$(mktemp -d /tmp/stage7b-report.XXXXXXXX)
out=$base/report
printf 'Private report directory %s\n' "$base"
printf 'Checkpoint directory %s\n' "${RESUME:-$out.scratch}"
rc=0
nice -n 19 ionice -c3 python3 -IB -u "$p/harness/replay.py" \
  --dev "$dev" --build "$build" --fixture "$fixture" --out "$out" --log-root "$logs" \
  --lane CH --workers "$workers" "${resume[@]}" \
  | tee "$base/progress" || rc=$?
test "$rc" -le 1 || exit 2
digest=$(awk '/^verified SHA256SUMS / {n++; digest=$3}
              END {if (n != 1) exit 1; print digest}' "$base/progress")
python3 -IB "$p/harness/verify_outputs.py" "$out" --sha256 "${digest:?}"
cat "$out/coverage.md"
printf 'replay exit %d\n' "$rc"
exit "$rc"
)
```

## Evidence

Only the private clone receives fetches or worktree registrations. The
procedure verifies its exact Git directory, absence of object alternates
and the runner's common Git directory. The replay tool checks the same
private copy before registering the frozen tree. These checks allow
concurrent deploys to move live HEAD, refs and worktrees independently.

The reader walks these paths recursively under the selected log root.

- Claude `.claude/projects/**/*.jsonl`, including subagents
- Codex `.codex/sessions/**/rollout-*.jsonl`
- Kimi `.kimi-code/sessions/**/wire.jsonl` and `.kimi/sessions/**/wire.jsonl`
- Grok `.grok/sessions/**/chat_history.jsonl`
- agy JSONL transcripts under `.gemini/antigravity-cli/{transcripts,conversations,sessions,brain,log}`,
  `.gemini/antigravity/brain` and `.agy/sessions`

The `snapshot files` count appears before parsing. `symlink-skipped`
counts links inside selected trees without following them. In agy brain
logs only, the reader recognizes two disjoint exclusions.

- `cut-edge-row` applies only alongside intact rows. A malformed first
  row must lack an opening `{` or `[` and end in `}`. A malformed last
  row must start with `{` and fail at EOF or inside an unterminated
  string. A valid last row counts even without a newline.
- `all-cut-file` counts a single-row window with either cut shape or
  both ends missing. A trailing newline is optional. A malformed single
  row starting with `[` is always fatal. One starting with `{` must lack
  a closing `}` and fail only at EOF or inside an unterminated string.
  A multi-row window with cuts and no intact row is fatal.

A UTF-8 BOM on the first row rules out a missing start. A second BOM
or junk before the opening delimiter then invalidates the row. An agy
brain file containing only a BOM or a BOM followed by LF is fatal.
Without a BOM, leading junk such as a NUL byte before a corrupt object
can mimic a clipped start. Such exclusions count under `unobserved-candidate`.

Each fragment contributes once to `unobserved-candidate`. Its call
count is unknown. Invalid interior UTF-8, malformed interior rows and
malformed logs outside those brain roots invalidate the run.

Exit 0 requires zero `unrecognized-unmatched` records. Check the Claude
`rejected-tool-name` and `dataflow-only` counts next to that column. Each
class has its own ceiling of `max(10, found // 10000)` distinct IDs.
Exceeding either ceiling fails both full replay and the candidate proof.
The `-records` columns count every named record for those IDs. Full replay
also requires both comparison gates to pass. Exit 1 retains negative results.
Exit 2 invalidates the measurement or indicates an incomplete proof.
Missing historical bytes require a new run to prove that CLI. Investigate
nonzero `unobserved-hook` or `symlink-skipped` counts. ID-less records
with a schema count as `no-id-definition`. Explain every `no-id-other`
by record kind and count before relying on coverage. These counts do
not fail the gate. Check the two commits and per-file hashes and
equality flags in `summary.json` under `corpus.baseline.source_comparison`.

Send only aggregate tables and exit status. Include all CLI rows even
when zero. For `malformed-log`, report only `cli`, `kind` (`brain` or
`plain`), `site` and `position` (`first`, `mid`, `last` or `single`).
For `no-intact-row`, the position identifies the last fragment seen.
For subprocess failures report only `step`, `argv[0]` and
`rc`. Send the digest from progress separately if requested. Keep
transcripts, fixture, report files and progress on this host.
To rebuild the binary locally use Go 1.27.5 and a new
directory with `build=$(mktemp -d /tmp/stage7b-build.XXXXXXXX)/build`
and `nice -n 19 ionice -c3 bash "$p/build.sh" "$build"` from a detached
checkout. Module preparation needs network access.
