# Stage 7b offline Bash replay

This prototype carries the Go decision engine and comparison corpus from
[#493](https://github.com/hrmtz/claude-harness/pull/493) at `639f8ac`.
It implements the [offline design](https://github.com/hrmtz/claude-harness/pull/502).
Since [#788](https://github.com/hrmtz/claude-harness/pull/788), the
dispatcher `plugins/harness-core/bin/harness-hook` runs the pinned
`harness-check bash-guard` first for the Bash guard when the opt-in switch
`~/.config/harness/enable/go_guard` exists, and falls back to the shell
guard on any doubt. `plugins/harness-core/bin/install-harness-check`
installs the binary; hook registrations are unchanged.

## Run on yoichi

Start in a clean PR checkout with both commits available locally. Copy its
objects into a new 0700 directory visible to Colima. The Colima image tag
and label use the SHA-256 of `harness/Dockerfile`.
Use a new output directory outside the checkout. The synthetic fixture has
Git blob ID `739a2881b03a06d96c5602d04ade5ecf9111962c` in hippocampus-mcp
at `d145635`. The generator checks both the blob and SHA-256 before AST
parsing. Never put the fixture in the checkout.

```bash
set -eu
umask 077
p=prototypes/hook_runner
dev=${DEV_HEAD:?supply the frozen dev commit}
head=$(git rev-parse HEAD)
root=$(mktemp -d "$HOME/.stage7-run.XXXXXXXX")
git clone --bare --no-hardlinks --dissociate --no-tags "$PWD" "$root/repo.git"
test ! -e "$root/repo.git/objects/info/alternates"
git -C "$root/repo.git" worktree add --detach "$root/runner" "$head"
cd "$root/runner"
test "$(git rev-parse --path-format=absolute --git-common-dir)" = "$root/repo.git"
build=$root/build
out=$(mktemp -d)/report
python3 -IB "$p/harness/test_replay.py"
bash "$p/harness/test_replay_failure.sh"
bash "$p/harness/build_image.sh"
bash "$p/build.sh" "$build"
python3 -IB "$p/harness/test_static_batches.py" "$build"
python3 -IB -u "$p/harness/replay.py" --dev "$dev" --build "$build" \
  --fixture "${FIXTURE:?set FIXTURE to the pinned synthetic file}" --out "$out" --workers "${WORKERS:-1}" \
  --lane YL
```

Lane YD runs the same command natively with `--lane YD` and three more
inputs, and with `--workers 1` and no `--resume`
([design](../../docs/designs/harness_lightening_stage7b_yd.md)).
`--native-root` names a new directory below a private (0700) directory
under HOME; the runner creates, fills and removes it. `--hook-path-file`
is the 0600 file a throwaway Claude Code SessionStart hook wrote with the
PATH live hooks receive. Run YD once per captured PATH (Formation-started
and login shell). `--pyyaml-wheel` is the 0600 PyYAML wheel pinned in
`sandbox.PYYAML_WHEELS` for that PATH's python3; the runner builds a venv
with it below the root and puts it first on the lane PATH. The kit needs
`harness-check-darwin-arm64` from `build.sh`.
Start YD's `replay.py` without `nice`: the runner starts each replay worker
under `nice -n 19` itself and runs 7a at normal priority, and a niced parent
would pass its niceness on to 7a.

The [chichibu procedure](REPLAY_CHICHIBU.md) lists all input paths.
Ship that file verbatim as the kit's only runbook. The kit's checksummed
`PR_HEAD` selects the runner. Supply the full `DEV_HEAD` explicitly for
both comparison gates, using the same commit for a merged-head run.
`build.sh` uses a private Go cache and vendors the existing YAML module in the
build directory. Only build preparation needs network access. Both Linux
architectures and Darwin arm64 use `CGO_ENABLED=0 GOTOOLCHAIN=local GOFLAGS=-mod=vendor` and
`go build -trimpath -buildvcs=false -ldflags='-s -w'`.

## Reconstruction and limits

- Claude uses assistant Bash blocks including sidechains and repeated copies.
  A `call-started` row named `Bash` can supply an in-flight call when its
  parsed input contains a nonempty string command. Keep the reconstructable
  assistant form when a start or api-request-blob repeats its tool ID. Count
  copies differing only by a directory change separately.
- Codex uses completed `CommandExecution` items and native shell tool calls.
  Shell argv supplies the argument to `-c` or `-lc`. Local file URIs are
  percent-decoded. Relative overrides resolve
  against the session cwd and never change it for later calls. The reader
  never evaluates source. Ephemeral or otherwise unlogged calls are outside
  the denominator.
- A live block can precede CommandExecution. Count each code-mode wrapper
  in `opaque_exec`, and each explicit hook block notice in a separate output
  chunk as one additional attempted call. Link the output by rollout and
  call ID. Search hits in quoted text and source dumps contribute only to
  the separate marker counts. The counts overlap. Wrappers can contain
  multiple operations, so the observed attempts give a lower bound.
- For linked denials, an isolated Acorn parser accepts a single literal
  exec_command call or a straight-line call through a statically stored
  helper. It accepts literal templates and string concatenation with known
  substitutions, and checks option spreads. The parser never evaluates the
  JavaScript in a log. A candidate counts as recovered only if the old
  guard denies or refuses it. When a notice carries a reason, its SHA-256
  must also match the old JSON reason or exit-2 stderr without its final LF.
  Other attempts count as `blocked-unresolved`. The new verdict never
  influences eligibility. Excluding a candidate whose results differ
  invalidates the run. Matching reasons cannot establish the runtime
  state of previous cells. Unresolved calls prevent a Codex deny-side
  equivalence claim. Use 7a for deny coverage.
- Each static parser invocation receives at most 256 cells and 4 MiB of
  encoded JSON including its probe and saved bindings. Node keeps its
  256 MiB heap limit. Replies must cover each rollout and call ID exactly
  once, including context cells. The parser carries up to 512 KiB of
  serializable literal bindings across splits within a rollout. Missing
  bindings remain unknown. A cell too large for a fresh batch clears prior
  bindings. Its targeted call counts as `parser-item-too-large`. Oversized
  context cells are counted separately. The container test exercises
  more than 120 MiB of synthetic strings across both limits.
- Kimi uses wire tool events and message copies. Grok uses assistant tool
  calls and its percent-encoded workspace directory. Only Grok also
  accepts `call-` followed by a lowercase hexadecimal UUID, a hyphen
  and a one- or two-digit index. agy uses JSONL planner
  calls. Binary conversation stores and CLI diagnostic messages cannot
  reconstruct a hook. A named shell call without a supported record
  shape counts as `unknown-record-shape` once per ID unless another
  copy supplies a recognized call. A row without an ID cannot be paired.
  Across all CLIs, `unrecognized-candidate` counts rows with a shell
  tool name or a command field at any depth that yielded no call. This
  warning is outside the call denominator. Check nonzero counts for
  unsupported formats, schemas and echoes before relying on coverage.
  A zero-file CLI has no measured coverage.
- Check each shell-named record with a call ID, including siblings of a
  recognized call, against all IDs yielded by that CLI's extractor.
  Excluded calls still have yielded IDs. For IDs with no yielded copy, use
  the two Claude-only classes below. Every remaining missed record counts
  under `unrecognized-unmatched` and fails the gate.
  - `rejected-tool-name` requires a Claude user message with a `tool_result`
    for the same ID and boolean `is_error` set to true. After trimming
    surrounding whitespace, the entire string or single text part must match
    `<tool_use_error>(?:Error: )?No such tool available: [^<\n]{1,64}</tool_use_error>`.
    A command that prints the phrase within other output stays unmatched.
  - `dataflow-only` requires a shell entry in `data-flow-records.records[]`
    whose ID matches `TOOL_ID`. Other ID formats stay unmatched. The ID
    must not occur as an exact string value outside those rows in any Claude
    file. A `tool_use`, `call-started` or `tool_result` for the ID disqualifies
    it, even if that copy yielded no call.

  Each class counts distinct IDs separately from their named records. The
  maximum per class is `max(10, found // 10000)` IDs, using the CLI's found
  call count. Either excess fails the gate. These records add no replayed
  calls or exclusions. Check the counts, ceilings and record totals in
  `coverage.md` and `summary.json`.
- For tool hooks, match `toolUseID` to a yielded
  call or an explicit non-shell `tool_use`. Count remaining hook rows
  under `unobserved-hook`. Split shell-named records lacking an ID into
  `no-id-definition` (has `input_schema`, `parameters` or `schema`) and
  `no-id-other`. Explain every record in the latter group.
  Session hooks such as Stop do not reference a tool. A Codex
  snapshot with no shell-named IDs makes the ID proof vacuous. Code-mode
  `exec` is measured separately. These checks retain only aggregate counts.
- The host copies selected logs once into a private 0700 directory under
  `/tmp` before parsing any of them. It checks identity, link count, size
  and nanosecond change and modification times across the copy. A vanished
  directory, a missing file or a file that changes during copying counts
  once under `vanished-before-snapshot`. Count links inside log trees
  under `symlink-skipped` without following them. Such entries have an
  unknown number of calls and are outside the call denominator.
- In agy brain windows with intact rows, `cut-edge-row` counts a malformed
  first line lacking an opening `{` or `[` and ending with `}`, or a
  malformed last line starting with `{` where the decoder encounters
  an unterminated string or reaches EOF. Keep complete JSON even without
  a trailing LF. A single-row window cut at its start, end or both
  counts once as `all-cut-file`. A malformed single row starting with
  `[` is fatal. One starting with `{` must be a truncated prefix with
  no closing `}`. A UTF-8 BOM rules out a clipped start. Without a BOM,
  leading junk can look like a cut and is counted as unobserved. Only partial
  UTF-8 characters at the clipped ends are allowed. The sum of both
  counts is `unobserved-candidate`. Each excluded fragment could have
  lost a tool name. All other malformed rows, duplicate keys, permission
  failures and snapshot hash mismatches invalidate the scan.
  A recognizable call with malformed arguments or unusable ID is counted as
  `unparseable`. A missing command or working directory has its own count.
  Only a session's last known cwd can fill in a missing cwd.
- Both guards get the same UTF-8 JSON on stdin. The 7a envelope supplies
  event and tool names, a default Claude permission mode and description,
  a synthetic Claude transcript path and the Codex model placeholder and
  null transcript path. Session and tool IDs come from the log. Codex turn
  IDs are included when available. Grok uses camelCase and agy uses
  `toolCall.args.CommandLine` and `Cwd`. Exact hook serialization, omitted
  options, session settings and any rewriting between log and hook are
  unknown. `hook_pairs` counts replayed tool IDs with a directly recorded
  PreToolUse command. `hook_command_equal` counts IDs where all such command
  strings match the replayed command byte for byte. This rate measures only
  command reconstruction. It excludes cwd, permission mode and other payload
  fields. Zero pairs means no estimate.
- The environment contains a fixed PATH and C.UTF-8 locale plus private
  HOME and TMPDIR. Claude gets CLAUDE_PLUGIN_ROOT, native Codex gets PLUGIN_ROOT,
  Kimi and Grok get HARNESS_CHASSIS, Grok also gets its session, event and
  workspace variables, and agy gets PLUGIN_ROOT and ANTIGRAVITY_CONVERSATION_ID.
  No user environment is restored. Logged paths are recreated under an
  empty private cwd. Home-relative lookups see the replay HOME. The command
  bytes themselves are unchanged.
- No user files, symlinks, repositories, body files or agy working trees
  are restored. `fs-dependent` is a conservative count of calls reaching a
  file probe. The breakdown reports body-file candidates, SOPS target
  probes, agy cwd checks and symlink probes. The last includes metadata
  lookups even on plain command names. These overlap and do not imply an
  original file existed or that a decision changed. File-present branches
  rely on the 7a synthetic tests.

## Evidence

The host opens only local transcripts in the roots above. The temporary
snapshot uses hashed relative paths as file IDs, with a SHA-256 and byte count for each
file. Only the snapshot is parsed. Its contents are verified during the
scan and removed on success or failure. The file IDs and hashes remain
in `summary.json`. Reconstructed inputs flow over stdin to a local,
network-disabled, read-only container.
Only the static parser is mounted while reading code-mode calls. Only the
frozen hook sources, runner and binary are mounted for replay.
Neither a transcript directory nor the host home is mounted. Both guards
run on fresh 0700 tmpfs paths in alternating order. The same binary's
`explain` mode supplies rule IDs and file probes. Its result must reproduce
the observed exit, stdout and stderr. The worker checks cleanup after
each invocation. The host checks container exit and removal of the
temporary detached worktree and fixture volume. Both procedures register
the runner and frozen worktrees in a private bare clone with independent
objects. Live HEAD, refs and worktrees can move after the copy, including
during a pull or GC. Linux keeps scratch outside the detached runner.
Colima needs a scratch path visible to the VM.

`--workers P` defaults to 1. Each nonempty contiguous shard uses a separate
container and tmpfs. The global sequence determines guard order, binding
hashes and the final merge. Every shard must pass its controls and complete
cleanly. A worker timeout or process error invalidates the run. A guard
verdict of `timeout` is retained as an unexplained difference. The optional
`--count-only` scan reports per-CLI counts and the number of distinct inputs
without tool, session or turn IDs. It never reduces replay coverage.

Checked results are saved in a private `<out>.scratch` directory until
completion. TERM writes `coverage.partial.md` in the report directory and
exits 2. Use `--resume <out>.scratch` with a new output directory and the
same snapshot, commits, binary and image. The runner repeats the controls
and validates each restored result against the reconstructed request.

Before counting results, the first actual call in each shard must match. Changing one
stdout byte, one stderr byte or the exit code independently must produce
exactly its identity each time. Dropping and
duplicating the record must each invalidate the denominator. Each returned
record is verified against a separate plan and a SHA-256 binding of its
sequence, identity, exact input, environment, cwd, fault state and outputs.
Only hashes, protocol decisions, rule IDs and class leave the worker.
A timeout or a killed process never counts as a block. Only agy and Grok
accept the top-level deny shape. agy lets an exit-2 hook error through.
The two permitted replay classes require matching exit and stdout and
an exact 7a diagnostic hash.

The synthetic gate runs in a separate offline container on the same dev
worktree and binary. Its raw artifacts, including synthetic fault fixtures,
stay in private tmpfs. It checks 2,451 generated cases (including the 84 Codex
shell launch controls from #541) and 951 captured calls (including the two
code mode controls from #542) plus 303 fault twins.
The gate requires 3,370 byte matches and 335 exact pins across all 3,705
comparisons. A signal observed by the kill test is recorded
explicitly. The known empty-input tests require a present, bound zero-byte
file. A missing file, unmatched call, bad fault, stale pin, missing generator
or skipped Go test fails the gate. The audit test's existing Grep failures
are compared with the unmodified baseline. Grep file enumeration including
#499 never enters the Bash decision.

Every malformed fixture goes to both guards. The separate ERE test needs
a command line, so it excludes payloads without one. `corpus.ere_by_reason`
in `summary.json` records counts and case IDs, including jq 1.7 parse
errors with exit 5. The shell and ERE extractor use the same installed jq.
The Go parser has no jq dependency. The fault cases deliberately replace
tools on PATH and run a matching injected failure in the Go binary.

`records.jsonl` contains one record per replay. `summary.json` adds counts,
controls, both sides' classifications, hashes, rule hits and the frozen
baseline. `corpus.baseline.source_comparison` records each frozen guard
and library file's SHA-256, the committed runner blob's SHA-256 and a
byte-equality flag. This also identifies older dev comparisons.
`coverage.md` compares harness-check decisions and rule hits for
the two populations. The `raw` corpus row includes cases without a known
CLI. Exit 0 requires zero unexplained differences, zero unmatched shell
records and a passing corpus. Exit 1 retains evidence of a failed check.
Exit 2 invalidates the measurement.
Host subprocess failures identify the step, executable and return code on
stderr. Arguments, captured output and transcript text stay private.

The runner verifies its own files and prints the SHA-256 of `SHA256SUMS`.
Keep that digest separately. Verify a received report without access to logs
with `python3 -IB "$p/harness/verify_outputs.py" "$out" --sha256 "$digest"`.
The verifier checks the file set, hashes, unique IDs, record schemas,
match classes, both decision tables, recovered Codex counts, rule hits,
denominator equations and regenerated coverage. The independent digest
also binds facts absent from per-call records, including discovery and
file-probe counts and the 7a baseline. Omitting it checks internal
consistency only. A fully replaced report needs that external digest to
detect the replacement.

To prove candidate IDs for an earlier snapshot-based report on the
original host, use `python3 -IB "$p/harness/prove_candidates.py" "$out" --sha256 "$digest"`.
It verifies the original report, copies one selected file at a time
privately and accepts only bytes matching the recorded SHA-256. An
unchanged prefix is sufficient after an append. A missing or changed
prefix makes that CLI incomplete and the command exits 2. It never writes
to the supplied report, and without `--rerun` it never runs a guard.

`--rerun ID --rerun ID --build "$build"` (runbook: `RERUN_IDS`) rejudges
exactly two records the report holds once each as unexplained, under the
current comparison (#753). Any other count or id is refused before a guard
runs. It needs Docker and the image, rebuilds only those two calls from the
snapshot logs (identity checked against the record's input hash) and runs
each once through the replay worker, old shell and Go, after the worker's
controls on the first call the record holds as equal. Both answers and the
rule ids must equal the record, else it fails with `rerun-drift`. It prints
`2 calls rerun, N from the record`, the new matches and the unexplained
count left; it is not a full replay.
