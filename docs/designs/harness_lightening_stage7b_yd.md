# Stage 7b lane YD: native Darwin executor (gh #728)

Lane YD in `harness_lightening_stage7b_cutover.md` compares shell@G and Go@G
natively on yoichi (Darwin arm64, host Bash, BSD userland). Today
`prototypes/hook_runner/harness/replay.py` runs both gates (7a corpus, 7b
replay) only through `sandbox.Sandbox`, a Linux container. This adds a second
executor. Runner, frozen tree, plan, inputs, bindings, gates, output files and
`verify_outputs.py` stay as they are.

## Mode selection

`replay.py --lane {YL,YD,CH}` is required for a replay (not for
`--count-only`). Each lane fixes its executor and the platform it accepts:
YL = container on Darwin arm64, CH = container on Linux amd64, YD = native on
Darwin arm64. A mismatch exits 2. Nothing is inferred. `summary.json` gains
`lane` and, for YD, `userland` (below). `coverage.md` names the lane.

## Executor

`sandbox.NativeSandbox` has the same interface as `Sandbox` (`baseline`,
`check_build`, `worker()`, `corpus()`, `static_commands`). Only these change:

- **Kit binary**: `build.sh` also builds `harness-check-darwin-arm64`
  (`GOOS=darwin`). The runbook verifies it against the kit's `SHA256SUMS`;
  `baseline.binary_sha256` binds it like the Linux binary.
- **Paths** (lead decision, option B): no change to the macOS root. YD
  compares shell and Go on the same host with the same paths, so it does not
  need the container paths. `--native-root DIR` (YD only, required) names
  one new directory under HOME, outside the checkout and the CLI log
  directories, matching `[A-Za-z0-9/._-]+`. The runner creates it 0700 and
  passes it as `STAGE7_ROOT`. Every fixed path in the plan (`/work`,
  `/repo`, `/build`, `/runner`, `/out`, `/hippo`) becomes `STAGE7_ROOT` +
  that path. Unset (container lanes) the prefix is empty and the plan is
  byte-identical to today. The root and the sha256 of the generated 7a
  plan (`cases.jsonl`) are recorded. The runner fills the six directories
  as the container mounts do (copies for the read-only parts, empty
  `work`/`out`) and removes the root afterwards; a leftover root is
  `Invalid`. `--workers` > 1 is refused for YD (one shared `work`).
- **Path-dependent differences** count like any other difference. No new
  exclusion class. Consequence: `allowed_differences.json` pins exact
  stderr hashes, and some pinned texts contain the plan paths (e.g.
  `cd-error-text`) or Linux Bash wording. Under YD those pins can miss and
  the 7a totals gate (3,705 / 3,370 / 335) can fail by construction. See
  decision 4 for the Darwin pin list.
- **Isolation**: every worker and the 7a script run under `sandbox-exec`
  with an allowlist profile: default deny; allow process fork/exec and reads
  of the system, the hook PATH directories and the root; writes only below
  `<root>/work` and `<root>/out`; network denied
  (`network*`). The worker's existing `isolation` check gets a Darwin branch
  that proves this from inside: a socket to a loopback port fails with
  EPERM, a write below `<root>/repo` fails, cwd is `<root>/work`.
- **Environment**: the same `BASE` keys (private empty HOME and TMPDIR per
  call, fresh cwd, `C.UTF-8`). `PATH` is the PATH the live hooks on the host
  actually receive, passed explicitly as `--hook-path` (YD only, required)
  and recorded; it is not picked for the test. The shell side runs `bash`
  resolved on that PATH, as the live hook does (`hooks.json`:
  `exec bash .../bash_command_guard.sh`). No tool is added: the 7a `go test`
  needs GNU grep (`guard/ere_equiv_test.go:22`); if it fails with the real
  userland, that is a YD finding.
- **Static parser**: Codex code-mode parsing is input selection, not guard
  execution. YD keeps the container parser so YL and YD select identical
  prefixes.

## Fail-closed

Unchanged rules apply: any executor error, timeout, missing reply, failed
control, stale build, drifted source or non-empty leftover root is
`Invalid` and exit 2. New ones: lane/platform mismatch, missing or wrong
or invalid `--native-root`/`--hook-path`, an existing root at start, a missing
`sandbox-exec`, a failed in-sandbox proof, a binary hash mismatch. None is
skipped.

## Userland record (`summary.json` → `userland`)

`os` (`sw_vers` product/version/build, `uname -m`), and for `bash`, `jq`,
`python3`, `grep`, `sed`, `perl`, `git`, `go`: resolved path on the hook
PATH, `realpath`, `--version` first line, sha256. Python: version and the
version of each module the guard imports (`yaml`). Locale (`LANG`,
`LC_ALL`, `locale` output) and the PATH string. Recorded before the replay
and checked unchanged after it.

## Tests (`test_replay.py`)

Lane flag (required, mismatch refused, recorded); env/HOME isolation
(only `BASE` keys reach the guard, HOME empty and private); network deny
(profile denies, in-sandbox proof fails on a permissive profile); fail-closed
(bad root, existing root, bad PATH, timeout, bad hash each → `Invalid`); userland
record (keys, hashes, before/after drift refused). Tests use fakes for
`sandbox-exec` where the host must stay quiet.

## Decisions (lead) and open items

1. Root: option B above. `/etc/synthetic.conf` (root-level links, sudo) was
   rejected: it is a host root change.
2. No GNU grep or other tool added for YD.
3. Hook PATH (probe done): a throwaway Claude Code session with one
   SessionStart hook recorded only `PATH`, once started the Formation way
   (tmux pane, `$SHELL -lic`) and once from a plain login shell. They
   differ (Formation: Homebrew Bash 5 and Python first; login: `/bin/bash`
   3.2 and `/usr/bin/python3`). YD therefore runs twice, once per PATH, each
   with its own report; values stay in local notes, not in the repo.
   `--hook-path` is validated syntactically (absolute, no empty, `.` or `..`
   entries); each entry's existence is recorded, not required, because
   Claude Code adds a per-session directory.
4. Darwin pins: a separate Darwin allowed-differences list, same class
   (stderr wording) and new pins. An entry is allowed only when both
   decisions, exit codes and stdout are equal, and carries its reason; a
   verdict difference always fails. The candidate list is generated only
   from a real YD run, then reviewed (Grok, then the lead). Until then YD
   uses no Darwin pins and such differences stay unexplained.

## Cutover memo

The same PR amends the YD paragraph of
`harness_lightening_stage7b_cutover.md`: "identical bindings" becomes the
same binding scheme with the YD root and plan hash recorded; YD bindings
and input hashes are not comparable row by row with YL.
