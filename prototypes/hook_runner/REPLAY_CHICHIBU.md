# Run the offline comparison on chichibu

The parent runs this locally on Linux amd64. Keep all logs, individual records
and the fixture on their own host. Use the PR checkout, the pinned synthetic
`scripts/test_scrub_fixtures.py` from hippocampus-mcp `d145635`, Python 3.10+
and a local Docker daemon on `/var/run/docker.sock`. The image must be available
locally before replay. Prepare it once if absent.

```bash
p=prototypes/hook_runner
docker image inspect hook-runner-7a >/dev/null 2>&1 ||
  docker build -t hook-runner-7a "$p/harness"
```

Use the supplied build directory containing `harness-check-amd64` and
`src/` with its vendored Go module. Verify the supplied binary before use.
To rebuild locally with Go 1.27.5, choose a new directory and run
`nice -n 19 ionice -c3 bash "$p/build.sh" "$build"`. Preparation needs
module access. The guards and the corpus run without a network.

```bash
set -eu
umask 077
p=prototypes/hook_runner
dev=537b0f375443b0a1fae85191dfd12b2d47ce0acc
build=${BUILD_DIR:?set BUILD_DIR to the supplied or rebuilt directory}
fixture=${FIXTURE:?set FIXTURE to the pinned synthetic file on this host}
printf '%s  %s\n' aa91df9b334af6b37d5562c457d9e845ca807406f4f3d1fda0bd972f47bce516 \
  "$build/harness-check-amd64" | sha256sum -c -
out=$(mktemp -d)/report
nice -n 19 ionice -c3 python3 -IB -u "$p/harness/replay.py" \
  --dev "$dev" --build "$build" --fixture "$fixture" --out "$out"
cat "$out/coverage.md"
```

The reader walks these paths recursively under the local home.

- Claude `.claude/projects/**/*.jsonl`, including subagents
- Codex `.codex/sessions/**/rollout-*.jsonl`
- Kimi `.kimi-code/sessions/**/wire.jsonl` and `.kimi/sessions/**/wire.jsonl`
- Grok `.grok/sessions/**/chat_history.jsonl`
- agy JSONL transcripts under `.gemini/antigravity-cli/{transcripts,conversations,sessions,brain,log}`,
  `.gemini/antigravity/brain` and `.agy/sessions`

Exit 0 means both gates passed. Exit 1 retains unexplained comparisons.
Exit 2 invalidates the run. Return only the aggregate tables in
`coverage.md` and the exit status. Keep `records.jsonl` (one hash-only
record per replay) and `summary.json` (denominators, class counts, controls,
hashes and coverage) local. Do not forward IDs, command bodies or diagnostics.
