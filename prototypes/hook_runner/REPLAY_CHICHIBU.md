# Run the offline comparison on chichibu

The parent runs this locally on Linux amd64 with Bash, Python 3.10+, Git,
`nice`, `ionice` and Docker on `/var/run/docker.sock`. **Never switch the live
checkout.** The installed `harness-hook` resolves its scripts there. Use the
PR head and kit checksum supplied by the lead. Keep transcripts, the pinned
synthetic fixture and all per-call evidence on this host.

## Prepare a detached PR worktree

Set `PR_HEAD` to the supplied full commit, `BUILD_DIR` to the absolute kit
path, `KIT_SHA256` to the supplied hash of its `SHA256SUMS`, and `FIXTURE` to
the absolute local path of hippocampus-mcp `d145635`'s
`scripts/test_scrub_fixtures.py`. Use a fresh path for each run.

```bash
set -euo pipefail
umask 077
dispatcher=$(readlink -f "$(command -v harness-hook)")
live=$(git -C "$(dirname "$dispatcher")" rev-parse --show-toplevel)
test "$dispatcher" = "$live/plugins/harness-core/bin/harness-hook"
before=$(git -C "$live" rev-parse HEAD)
work=$HOME/stage7b-replay-snapshot
test ! -e "$work"
git -C "$live" fetch --no-tags origin refs/heads/lighten/stage7b-replay-snapshot
test "$(git -C "$live" rev-parse FETCH_HEAD)" = "${PR_HEAD:?}"
git -C "$live" worktree add --detach "$work" "$PR_HEAD"
cd "$work"
test "$(pwd -P)" != "$live"
test "$(readlink -f plugins/harness-core/bin/harness-hook)" != "$dispatcher"
test "$(git rev-parse HEAD)" = "$PR_HEAD"
test "$(git -C "$live" rev-parse HEAD)" = "$before"
p=prototypes/hook_runner
build=${BUILD_DIR:?}
fixture=${FIXTURE:?}
(cd "$build" && printf '%s  SHA256SUMS\n' "${KIT_SHA256:?}" | sha256sum -c - && sha256sum -c SHA256SUMS --quiet)
```

Build the image while the host is idle. `dockerd` performs the build, so
`nice` and `ionice` on the Docker client do not lower the build's priority.

```bash
bash "$p/harness/build_image.sh"
```

The image has a Dockerfile SHA-256 tag and label. The runner checks that
label and pins the image ID. To rebuild the supplied binary, use Go 1.27.5
and a new directory with `build=$(mktemp -d /tmp/stage7b-build.XXXXXXXX)/build`
and `nice -n 19 ionice -c3 bash "$p/build.sh" "$build"`. The image and module
preparation need network access. All measurements run offline.

## Run and check progress

Check free space with `df -h /tmp`. Allow room for one private copy of
the selected logs (about 19 GB on the first chichibu scan) plus scratch.
The runner copies each file once before parsing. Files changed during
copying and directories lost during discovery count under
`vanished-before-snapshot`. The snapshot is deleted after extraction,
including on failure. The static parser uses up to 256 cells and 4 MiB
of JSON per container, including its probe, with the 256 MiB Node heap.

Before and after replay, `ls -d /tmp/.stage7-logs-* 2>/dev/null` must
print nothing. SIGKILL or an OOM kill can leave about 19 GB of raw copies.
Keep any paths local. For a leftover, first confirm the owning run has
ended and no other replay is in progress. Check the exact directory with
`stat` and `findmnt`. Verify your UID, mode 0700, creation time matching
the failed run, no symlink or mount, and only regular files named by
64 hex digits or `SHA256SUMS`. If ownership or provenance is uncertain,
leave it alone. Otherwise set `stale` to that single absolute directory
and use `rm -rI --one-file-system -- "${stale:?}"` without sudo or a glob.
Repeat the empty check. Never send file contents or paths back.

Yoichi took about 24 minutes for 7,750 replays plus the gate. More calls
can take longer. Within five minutes check for `snapshotting logs` and
disk activity. After `snapshot files`, check for `selected N`,
`controls OK` and a `replayed 1 / N` line. Further updates appear every
500 calls. If no progress appears, check CPU and elapsed time in a second
terminal with `ps -C python3 -o pid,etime,pcpu,comm` and check
`docker stats --no-stream --format '{{.ID}} {{.CPUPerc}} {{.MemUsage}}'`.
The synthetic gate runs after replay and has no per-case output.

```bash
dev=430490c684b0d1439bc980602bdaa0623f1b9433
printf '%s  %s\n' aa91df9b334af6b37d5562c457d9e845ca807406f4f3d1fda0bd972f47bce516 \
  "$build/harness-check-amd64" | sha256sum -c -
base=$(mktemp -d /tmp/stage7b-report.XXXXXXXX)
out=$base/report
if ls -d /tmp/.stage7-logs-* 2>/dev/null; then exit 2; fi
rc=0
nice -n 19 ionice -c3 python3 -IB -u "$p/harness/replay.py" \
  --dev "$dev" --build "$build" --fixture "$fixture" --out "$out" \
  | tee "$base/progress" || rc=$?
if ls -d /tmp/.stage7-logs-* 2>/dev/null; then exit 2; fi
test "$rc" -le 1
digest=$(awk '/^verified SHA256SUMS / {n++; digest=$3}
              END {if (n != 1) exit 1; print digest}' "$base/progress")
python3 -IB "$p/harness/verify_outputs.py" "$out" --sha256 "${digest:?}"
test "$(git -C "$live" rev-parse HEAD)" = "$before"
printf 'replay exit %d\n' "$rc"
cat "$out/coverage.md"
```

The reader walks these paths recursively under the local home.

- Claude `.claude/projects/**/*.jsonl`, including subagents
- Codex `.codex/sessions/**/rollout-*.jsonl`
- Kimi `.kimi-code/sessions/**/wire.jsonl` and `.kimi/sessions/**/wire.jsonl`
- Grok `.grok/sessions/**/chat_history.jsonl`
- agy JSONL transcripts under `.gemini/antigravity-cli/{transcripts,conversations,sessions,brain,log}`,
  `.gemini/antigravity/brain` and `.agy/sessions`

Exit 0 means both gates passed. Exit 1 retains unexplained differences.
Exit 2 invalidates the run. For a failed subprocess, return only the
`step`, `argv[0]` and `rc` diagnostic from stderr. Use the digest printed by the replay itself
in `progress`. Keep it separate from the report files. Return only the
aggregate tables in `coverage.md` and the exit status. Include
`unrecognized-candidate` even for CLIs with zero calls. Investigate
nonzero values locally before relying on that CLI's coverage. If the lead needs
the digest, send it separately in the parent's Formation report.
Keep `records.jsonl` (one hash-only
record per replay), `summary.json` (counts, controls, IDs and hashes),
`SHA256SUMS` and the progress log local. Linux scratch and the frozen
worktree use a private 0700 directory under `/tmp`, removed on exit.
After verification, remove only the detached PR worktree with
`cd "$HOME" && git -C "$live" worktree remove "$work"`.
