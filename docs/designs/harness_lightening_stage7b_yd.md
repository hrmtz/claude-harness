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
- **Paths**: the plan uses fixed absolute paths (`/work`, `/repo`, `/build`,
  `/runner`, `/out`, `/hippo`). They are part of the inputs and bindings
  (cwd, HOME and `/work/wd` appear in payloads). Rewriting them would change
  the frozen plan. On Darwin the root volume is read-only, so the six names
  come from `/etc/synthetic.conf` as symlinks into one directory the runner
  owns (one-time host setup, sudo, see Open decisions). Per run the runner
  checks each link and its target (owner, mode 0700, empty), fills it exactly
  as the container mounts do (copy for read-only parts, empty for `/work`
  and `/out`), and empties it afterwards. One YD run at a time (lock file);
  `--workers` > 1 is refused for YD because the container gives each worker
  its own `/work`.
- **Isolation**: every worker and the 7a script run under `sandbox-exec`
  with an allowlist profile: default deny; allow process fork/exec and reads
  of the system, Homebrew prefix and the six roots; writes only below
  `/work` and `/out` (and their resolved targets); network denied
  (`network*`). The worker's existing `isolation` check gets a Darwin branch
  that proves this from inside: a socket to a loopback port fails with
  EPERM, a write below `/repo` fails, cwd is `/work`.
- **Environment**: the same `BASE` (private empty HOME and TMPDIR per call,
  fresh cwd, `C.UTF-8`) plus one fixed Darwin `PATH`. The shell side runs
  `bash` resolved once on that PATH, as the live hook does
  (`hooks.json`: `exec bash .../bash_command_guard.sh`); the resolved path is
  recorded. Child processes keep `start_new_session` and the 10 s timeout.
- **Static parser**: Codex code-mode parsing is input selection, not guard
  execution. YD keeps the container parser so YL and YD select identical
  prefixes.

## Fail-closed

Unchanged rules apply: any executor error, timeout, missing reply, failed
control, stale build, drifted source or non-empty leftover root is
`Invalid` and exit 2. New ones: lane/platform mismatch, missing or wrong
`synthetic.conf` link, a non-empty root at start, a missing
`sandbox-exec`, a failed in-sandbox proof, a binary hash mismatch. None is
skipped.

## Userland record (`summary.json` → `userland`)

`os` (`sw_vers` product/version/build, `uname -m`), and for `bash`, `jq`,
`python3`, `grep`, `sed`, `perl`, `git`, `go`: resolved path on the fixed
PATH, `realpath`, `--version` first line, sha256. Python: version and the
version of each module the guard imports (`yaml`). Locale (`LANG`,
`LC_ALL`, `locale` output) and the PATH string. Recorded before the replay
and checked unchanged after it.

## Tests (`test_replay.py`)

Lane flag (required, mismatch refused, recorded); env/HOME isolation
(only `BASE` keys reach the guard, HOME empty and private); network deny
(profile denies, in-sandbox proof fails on a permissive profile); fail-closed
(missing link, non-empty root, timeout, bad hash each → `Invalid`); userland
record (keys, hashes, before/after drift refused). Tests use fakes for
`sandbox-exec` where the host must stay quiet.

## Open decisions (lead)

1. Host setup: six `/etc/synthetic.conf` links (sudo, then
   `apfs.util -t` or reboot). Caveat: `realpath` of `/work/...` returns the
   target, unlike the container. Differences from that show as unexplained,
   never pinned silently.
2. The 7a gate's `go test` needs GNU grep (`guard/ere_equiv_test.go:22`).
   It checks Go ERE against GNU grep, a property of the Go engine. Proposal:
   install GNU grep and put it first on PATH for `go test` only; the shell
   guard keeps BSD grep. Without it, 7a cannot pass natively.
3. The fixed Darwin PATH: `/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin`,
   which matches the live hook's resolution on yoichi (Homebrew Bash 5, not
   `/bin/bash` 3.2). Confirm against the live hook environment.
