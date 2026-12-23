# Run the offline comparison on chichibu

Use this single procedure for PR and merged kits. The parent runs it locally
on Linux amd64 with Bash, Python 3.10+, Git, `nice`, `ionice` and Docker on
`/var/run/docker.sock`. Never switch the live checkout. The installed
`harness-hook` resolves its scripts there.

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
- Optional `LOG_ROOT` selects a private local copy with the original
  home-relative paths listed below. Leave it unset for live logs.
  This changes only the log reader. Do not change `HOME`.
  For a static copy, `find "$LOG_ROOT" -type l` must print nothing.
  The block checks this locally without displaying any paths. If it
  fails, check how the copy was made. Do not follow links to other data.

To check a completed snapshot-based run without repeating the guards,
also set `PROOF_REPORT` to the original report directory and
`REPORT_SHA256` to the digest printed by that run. This mode uses the new
kit's reader and checks the recorded log hashes, including exact prefixes
of growing files. New reports record the original byte length to handle
appends to a final row without a newline. Older reports need the original
end to be a line boundary or EOF. The proof leaves reports untouched and needs neither
Docker nor the fixture. Unset both proof variables for a fresh replay.

## Disk and progress

Check free space with `df -h /tmp`. Allow room for one private copy of
the selected logs (about 19 GB on the first chichibu scan) plus scratch.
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

Yoichi took about 30 minutes for 8,561 replays plus the gate. Larger
runs can take longer. Within five minutes check for `snapshotting logs`
and disk activity. After `snapshot files`, check for `selected N`,
`controls OK` and `replayed 1 / N`. Further updates appear every 500
calls. If progress stops, check `ps -C python3 -o pid,etime,pcpu,comm`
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
[[ $head =~ ^[0-9a-f]{40}$ && $dev =~ ^[0-9a-f]{40}$ ]]
if test -n "${LOG_ROOT:-}"; then
  [[ $LOG_ROOT == /* && -d $LOG_ROOT && ! -L $LOG_ROOT ]] || exit 2
  link=$(find "$LOG_ROOT" -type l -print -quit 2>/dev/null) || exit 2
  if test -n "$link"; then
    printf '%s\n' 'LOG_ROOT contains a symlink' >&2
    exit 2
  fi
fi
if ls -d /tmp/.stage7-logs-* 2>/dev/null; then exit 2; fi
dispatcher=$(readlink -f "$(command -v harness-hook)")
live=$(git -C "$(dirname "$dispatcher")" rev-parse --show-toplevel)
test "$dispatcher" = "$live/plugins/harness-core/bin/harness-hook"
before=$(git -C "$live" rev-parse HEAD)
for oid in "$head" "$dev"; do
  if ! git -C "$live" cat-file -e "$oid^{commit}" 2>/dev/null; then
    git -C "$live" fetch --no-tags origin "$oid"
  fi
  test "$(git -C "$live" rev-parse --verify "$oid^{commit}")" = "$oid"
done
root=$(mktemp -d /tmp/stage7b-checkout.XXXXXXXX)
work=$root/tree
cleanup() {
  cd "$HOME"
  if test -f "$work/.git"; then git -C "$live" worktree remove "$work"; fi
  rmdir "$root"
  test "$(git -C "$live" rev-parse HEAD)" = "$before"
  if ls -d /tmp/.stage7-logs-* 2>/dev/null; then exit 2; fi
}
trap cleanup EXIT
git -C "$live" worktree add --detach "$work" "$head"
cd "$work"
test "$(git rev-parse HEAD)" = "$head"
test "$(git rev-parse --abbrev-ref HEAD)" = HEAD
test "$(readlink -f plugins/harness-core/bin/harness-hook)" != "$dispatcher"
p=prototypes/hook_runner
cmp -s "$build/REPLAY_CHICHIBU.md" "$p/REPLAY_CHICHIBU.md"
if test -n "${PROOF_REPORT:-}"; then
  nice -n 19 ionice -c3 python3 -IB -u "$p/harness/prove_candidates.py" \
    "$PROOF_REPORT" --sha256 "${REPORT_SHA256:?}" --log-root "$logs"
  exit 0
fi
test -z "${REPORT_SHA256:-}"
fixture=${FIXTURE:?}
test "${fixture:0:1}" = /
test -f "$fixture"
test ! -L "$fixture"
printf 'Runner %s\nFrozen dev %s\n' "$head" "$dev"
bash "$p/harness/build_image.sh"
base=$(mktemp -d /tmp/stage7b-report.XXXXXXXX)
out=$base/report
printf 'Private report directory %s\n' "$base"
rc=0
nice -n 19 ionice -c3 python3 -IB -u "$p/harness/replay.py" \
  --dev "$dev" --build "$build" --fixture "$fixture" --out "$out" --log-root "$logs" \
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

Exit 0 requires zero `unrecognized-unmatched` records. Full replay also
requires both comparison gates to pass. Exit 1 retains negative results.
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
