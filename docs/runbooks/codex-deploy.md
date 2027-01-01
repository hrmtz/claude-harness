# First Codex hook deployment on a shared host (#528)

**fm-orch on yoichi coordinates deployment.** Get the lead's approval
for the exact release and host. Restart the Codex workers under their
own parents. Claude workers stay up. An exception needs an explicit
thread ID and proof in that same thread.

Use an operator shell outside Codex. Keep ordinary work and admission
closed across **all** fleets from the pause through the final decision.
Only Codex probes, gated replacements and Claude control sessions may
start during recovery.
If a parent is itself a Codex worker, arrange a surviving parent and verify
the new routes before inventory. The deployer never types into panes,
reaps children or approves hooks. Each parent owns those decisions.
Budget downtime for handoffs, checkout, publication, manual trust review,
restarts and any recovery. See the [cache measurements](../designs/CODEX_HOOK_TRUST_528.md).

**Freeze pulls on live checkouts.** Never put #601 (`d313cb8`) live by
itself. The checkout move activates its launch checks immediately.
Every new Codex start can be refused until
publication. Include #604 and this deployer in the same reviewed target.
Before the **first remote deployment** require a reviewed, merged fix for
[#611](https://github.com/hrmtz/claude-harness/issues/611) in the release on
both ends. Local `formation gate` alone cannot protect `spawn --host`.
Keep remote starts disabled until the remote briefing hold and same-thread
recovery have passed on a private fixture. An open issue, a draft or a
sender-only change does not satisfy this condition.

On any launcher exit 70, **stop, report the block to your own parent and name
fm-orch on yoichi as the deploy owner**. Include the host, pane and generation ID.
The parent coordinates with fm-orch. Never bypass the launcher, run a
plugin add, remove a generation or try to publish from a worker.

## Prepare each host separately

Use the machine's normal deploy account and its local Formation stores.
Run one host through release or rollback before starting the next. Obtain
the full reviewed Git commit from the lead. Use Bash, Python 3.9+, Git, jq,
tmux and `timeout` or `gtimeout`. Darwin also needs `lsof`. Freeze CLI
upgrades and shell changes until release. Use the registered native
binary without a launcher override.

The reviewed commit's [CLI version file](../../scripts/lib/codex_deploy_cli.version)
is the single pin for this release. To bump it, rehearse the candidate's
thread index, queue delivery, hook review, paired controls and startup
holds in a private home first. Change that one file in the release PR,
record the results and obtain approval for the new commit. Never edit
the extracted kit to match a host. Each host records its own executable
SHA-256 alongside the approved CLI version and generation digests.

| Host | Initial local command | Required check before the first switch |
| --- | --- | --- |
| yoichi | `test "$(hostname -s)" = yoichi` | Check the macOS dispatcher links, every tmux server and the selected cache directories. Investigate an unowned app-server before proceeding. |
| chichibu | `test "$(hostname -s)" = chichibu` | Apply the remote prerequisite above. Inside WSL Linux check the sibling `cache/claude-harness/plugins` link and the actual selected directories independently. Legacy test residue requires fresh versions. Leave those directories intact. |
| laddie | `test "$(hostname -s)" = laddie` | First establish whether Codex uses this checkout or cache. If so apply the same remote prerequisite and inventory locally. If absent, record the host owner's confirmation and skip deployment. |
| taketsuru | `test "$(hostname -s)" = taketsuru` | Its checkout is on `main`, and the chichibu fleet sync pulls `main` every 12 minutes, so a push to `main` moves this checkout by itself. Run `scripts/release_switch.py` (or its equivalent) here right after the tag, before the next sync. |

Use the rest of this runbook **on each applicable host**, including hosts
with zero workers. Compare every home, dispatcher and plugin digest with
the reviewed release record. The same version must have the same bytes
on every host. Do not use a different worktree's registry or launcher.

**Check every registered Codex plugin** before cutting the release
([#720](https://github.com/hrmtz/claude-harness/issues/720)). Compare each
candidate bundle with both the live checkout and the generation selected
in each home's cache. Give every differing bundle a fresh, higher version.
On yoichi, `harness-rails` differed from the checkout and
`harness-magi-codex` matched the checkout but differed from the cache.
Never reuse a plugin version across commits with different bundle bytes,
even if neither commit was published.

## Switch a host with one script (#835)

Do not copy a private per-version kit. On the host, from its registered
checkout, with the Go build directory from
[Guard source changed](#guard-source-changed-new-go-binaries-first):

```bash
python3 -IB scripts/release_switch.py \
  --at "${SWITCH_UTC:?agreed UTC time required}" \
  --build-dir "${GO_GUARD_DIR:?fresh build directory required}" \
  --owner "${PROBE_PARENT:-fm-orch}" \
  --wait \
  "$RELEASE"
```

The commit is the only release argument. The script derives this machine's
checkout, home and short host name. `--wait` sleeps until `--at` and then
switches in that same run. Without `--wait`, backup, inventory, announce and
quiet still run, and a time that is still in the future is refused before
`switch` starts.

`--dry-run` prints every step and does not switch, back up, or write the
checkout or home. The scanner step is
`step install-scan-session-creds planned` plus the absolute path of
`~/.claude/bin/scan_session_creds.py`. A dry-run that fails the kit pre-check
still prints that plan and writes nothing; the verdict stays the pre-check
failure. It does `git fetch --no-tags origin dev`, so the
remote-tracking ref can move. Rehearse that way, with a temporary `HOME`,
before the first live switch. The lead runs the live one.

Before backup or any Codex phase the run fetches `origin dev` and refuses
with `origin-dev-missing` when that ref is absent, `origin-fetch-failed`
when the fetch fails, and `not-on-origin-dev` when the release is not
contained in it. It refuses `downgrade` unless `HEAD` is an ancestor of the
release (the same commit is allowed). It refuses `dirty-checkout` when
`git status --porcelain` is not empty. It refuses `formation-path` unless
`formation` on `PATH` resolves to
`plugins/harness-formation/bin/formation` in the same checkout that
`~/.local/bin/harness-hook` names. `make_kit` refuses `kit-member-missing`
without `plugins/harness-formation/lib/codex_gate.py` and
`scripts/lib/codex_deploy_controls.py`. A missing or invalid CLI pin gives
`codex-pin-missing`. If the native binary is missing, fails to start or
exits nonzero on `--version`, the reason is `codex-native-missing`.
If `codex --version` times out after 10 seconds, the check prints
`check kit=native-hang` and fails with `codex-native-hang`. On macOS, check
the screen for a dialog asking whether to open Codex. On success, the check
prints `codex-pin`, `codex-native`, the native `--version` line and `native`
plus the first 16 hex digits of that binary's sha256.
It also refuses when the release file
`plugins/harness-core/bin/harness-check.sha256` does not match the binary
in `--build-dir` for this OS and architecture, and when
`plugins/harness-core/hooks/bash_command_guard.sh` is missing from the
release. A missing check file is a failure. It is never reported as allow.

Codex `inventory`, `announce`, `quiet`, `switch` and `probe` are
`scripts/codex_deploy.py` from a git archive of that commit. This script
does not carry a second deployer. The run id is printed as `run=`. A
`probe: HOLD` line means the owner's probe has not finished; that does not
by itself fail the switch. Finish `probe` later with that same run id.
Immediately after `switch`, it refuses `switch-did-not-move` when
`git rev-parse HEAD` is not the release, and does not run the later phases.
When HEAD did move, it runs `plugins/harness-core/bin/install-harness-check`
on `--build-dir`, then copies
`plugins/harness-core/bin/scan_session_creds.py` to
`~/.claude/bin/scan_session_creds.py` (a symlink at that path is replaced, not
followed). The next check prints `stale` and that absolute path when the live
copy is a symlink or its bytes differ, `missing` and that path when it is
absent, and `scan-session-creds: IN SYNC` when the regular file matches.
It then predicts Claude settings from a `git clone --local` of the release
([#836](https://github.com/hrmtz/claude-harness/issues/836)). The temporary
clone is removed on every exit. The release's own sync script runs inside
it and resolves the clone as its primary.
An older release's own sync script has no `--source`, and a copy of this
script outside the checkout cannot resolve the primary. To read a chosen
tree and print primary-checkout paths, use
`sync_hooks_to_live.py --dry-run --source <tree>` from this repo. It then
syncs hooks.
It runs `scripts/check_hook_wiring_drift.py`. When `agy` is on `PATH`, it
reinstalls `plugins/harness-core` and `plugins/harness-rails` with
`agy plugin install` and runs `scripts/check_agy_plugin_drift.py`. A failure
in either step fails the verdict. If both `agy` and `~/.gemini/config/plugins`
are absent, it prints `agy-reinstall skipped (agy not installed)` once and
skips both steps. If the directory exists but `agy` is missing, both
reinstalls fail the verdict. The script then runs
`scripts/check_cross_cli_hooks.sh --live`.
It diffs only the release plugins that contain `.codex-plugin/plugin.json`
against their Codex cache. Other cache directories are reported as
`compare <name>:cache-extra` and do not fail the verdict. The guard deny
and allow controls run `bash_command_guard.sh` from an extracted
`plugins/harness-core` tree of that release, not from a single copied file.
Before `switch`, the backup stores Claude `settings.json` and `hooks`,
`harness-check`, Codex `config.toml` (`config.toml`), Kimi
`~/.kimi-code/config.toml` (`kimi-config.toml`), Grok
`~/.grok/hooks/harness.json` (`grok-harness.json`), agy
`~/.gemini/config/plugins` (`agy_plugins`) and
`~/.claude/bin/scan_session_creds.py` (`scan_session_creds.py`). The printed `undo:` command
restores each one. A path the backup does not contain prints
`backup missing <name>` and the command continues.
After the checkout has moved, the guard proof also runs the fp3 matrix
(plain deny, a denied command inside a heredoc then named as a bash script,
and one harmless command) through `bash`, `/bin/bash`, Homebrew bash when
that binary exists, and the dispatcher. It then times 20 allow calls
through the dispatcher and prints the median, the max and the
`go_guard fallback` delta. `--dry-run` prints those step names and does not
call the guard. It then prints one
`undo:` command and one `verdict` line, in that order, and one `state` line
(`HEAD` short sha, porcelain count, UTC time). It does not create
`~/.config/harness/enable/go_guard`.

### Obtain the tool without moving the checkout

A host switch is [one script](#switch-a-host-with-one-script-835). The steps
in this section are what that script archives from the release. Do not keep
a private per-version copy of them.

Close admission, including direct starts, timers and unattended publishers.
Arrange a pull window with every parent. In a fresh Bash shell set
`REVIEWED_COMMIT` to the approved full ID. The fetch below only obtains
objects. Verify the commit from the release record independently.

```bash
set -euo pipefail
umask 077
unset CODEX_REAL_BIN
REPO="$(python3 -IB -c 'from pathlib import Path; print((Path.home()/".local/bin/harness-hook").resolve(strict=True).parents[3])')"
test -x "$REPO/plugins/harness-core/bin/codex-cache-safe"
resolve_path() { python3 -IB -c 'import pathlib, sys; print(pathlib.Path(sys.argv[1]).resolve(strict=True))' "$1"; }
test "$(resolve_path "$(command -v codex)")" = "$REPO/plugins/harness-core/bin/codex-cache-safe"
test "$(resolve_path "$(command -v formation)")" = "$REPO/plugins/harness-formation/bin/formation"
git -C "$REPO" fetch --no-tags origin dev
RELEASE="$(git --no-replace-objects -C "$REPO" rev-parse --verify "${REVIEWED_COMMIT:?full ID required}^{commit}")"
test "$RELEASE" = "$REVIEWED_COMMIT"
git --no-replace-objects -C "$REPO" merge-base --is-ancestor HEAD "$RELEASE"
git --no-replace-objects -C "$REPO" merge-base --is-ancestor "$RELEASE" origin/dev
KIT="$(mktemp -d "${TMPDIR:-/tmp}/codex-deploy.XXXXXXXX")"
git --no-replace-objects -C "$REPO" archive --format=tar "$RELEASE" \
  scripts/codex_deploy.py scripts/lib plugins/harness-core/lib \
  plugins/harness-formation/lib | tar -xf - -C "$KIT"
test -f "$KIT/plugins/harness-formation/lib/codex_gate.py"
test -f "$KIT/scripts/lib/codex_deploy_controls.py"
CLI_PIN="$(cat "$KIT/scripts/lib/codex_deploy_cli.version")"
[[ "$CLI_PIN" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
NATIVE="$HOME/.local/libexec/claude-harness-codex-real"
if [[ ! -x "$NATIVE" ]]; then NATIVE="$HOME/.codex/packages/standalone/current/bin/codex"; fi
NATIVE="$(resolve_path "$NATIVE")"
test -x "$NATIVE"
test "$NATIVE" != "$REPO/plugins/harness-core/bin/codex-cache-safe"
RUN="$(hostname -s)-$(date -u +%Y%m%dT%H%M%SZ)"
DEPLOY=(python3 -IB "$KIT/scripts/codex_deploy.py" --repo "$REPO" --run "$RUN" --commit "$RELEASE")
```

Require exit 0 from each command. If the `codex` check fails after a Codex
update, the update has reset `~/.local/bin/codex`. The next Codex session start
repairs a link to the standalone binary. For anything else, rerun
`install-cache-safe-entrypoints --replace`. For a remote rollout verify the reviewed
#611 fix on sender and receiver, with `REMOTE_GATE_FIX` set to its full
merged commit ID.

```bash
git --no-replace-objects -C "$REPO" merge-base --is-ancestor "${REMOTE_GATE_FIX:?reviewed remote gate fix required}" "$RELEASE"
```

Keep this kit and the same `RUN` throughout retries. Reconstruct the array
with those exact paths and IDs if the operator shell closes. Add a repeated
`--fleet /absolute/formation-home`, `--socket /absolute/tmux-socket` or
`--home /absolute/codex-home` for each additional store, server or idle
profile. Include servers outside the operator's tmux session. Confirm the
list with every orchestrator.

## Inventory first

Run each deployer phase separately. Require exit 0 and the indicated counts
before moving on. Exit 2 is a validation or I/O failure. Exit 3 is a hold. Leave
the pause in place and resolve the cause. The initial inventory only reads
deployment state. Never use the old launcher's check mode as a dry run.
That launcher can still publish.

```bash
set +e
"${DEPLOY[@]}" inventory
```

Expect `inventory covered=N/N unknown=0` and `homes=H/H`. After a clean
inventory, check each phase's exit status in the same shell. Reconcile the
open rollout files with the workers, parents, process starts, pane IDs,
server bindings and home hashes. Every parent must independently check
for **loaded threads without an open file**. The count covers open files.
A selectable generation is what native selection sees in a disposable
home containing empty version directories. It cannot identify the bytes
already loaded in a running thread.

If a tmux server has exited, its socket contributes no panes. Inventory
still lists a job with no matching pane as `unowned` and holds the switch.
Other tmux errors still fail inventory.

A missing owner, inaccessible process, unbound app-server, ambiguous
thread, held gate or omitted home stops the host. Have the owner account
for or gracefully retire the process, then repeat inventory. Consolidate
multiple threads in one process before announcing or name **all** of them
as exceptions. Zero workers requires independent confirmation too. To map
a home or Formation path to its printed digest, use its absolute path.

```bash
python3 -IB -c 'import hashlib,json,pathlib,sys; print(hashlib.sha256(json.dumps(str(pathlib.Path(sys.argv[1]).resolve())).encode()).hexdigest())' "${CODEX_HOME:-$HOME/.codex}"
```

### If yoichi has two versions

The observed 0.180.0 managed app-server can run beside a 0.179.0 CLI.
Checking the CLI alone says nothing about that server's loaded threads.
On an inventory hold, identify the affected profile and the server's
owner. Have the owner check its local and running versions.

```bash
CODEX_HOME="${PROFILE:?affected absolute home required}" "$NATIVE" app-server daemon version
```

Keep admission closed. The owner must account for all attached clients,
save handoffs and check independent jobs before disconnecting them.
After an approved drain, confirm **zero clients**. Have the owner use
the built-in stop below, then repeat inventory. Leave the separate
updater (`daemon-updater.pid`) alone. It starts nothing while the
app-server daemon is stopped.

```bash
CODEX_HOME="${PROFILE:?drained absolute home required}" "$NATIVE" app-server daemon stop
"${DEPLOY[@]}" inventory
```

Require the unowned server to be gone. If a supervisor restarts it, a
client cannot disconnect, or ownership is uncertain, hold the host.
Do not kill a process by name, update the package or count a shared
server as an exception. Local `formation spawn --cli codex` already
passes `--no-daemon` to the replacement CLI.

### Verify the CLI and shell before announcing

From the operator shell, check the same native path used by the launcher.
Record the following output alongside the approved generation digests.

```bash
(
  set -euo pipefail
  TIMEOUT="$(command -v timeout || command -v gtimeout)"
  ACTUAL="$("$TIMEOUT" 10s "$NATIVE" --version)"
  test "$ACTUAL" = "codex-cli $CLI_PIN"
  python3 -IB - "$NATIVE" "$RELEASE" "$CLI_PIN" <<'PY'
import hashlib, sys
digest = hashlib.sha256()
with open(sys.argv[1], "rb") as binary:
    for block in iter(lambda: binary.read(1024 * 1024), b""):
        digest.update(block)
print(f"commit={sys.argv[2]} codex-cli={sys.argv[3]} native_sha256={digest.hexdigest()}")
PY
)
```

On macOS, if `--version` times out and the process sleeps in `_dyld_start`,
check Gatekeeper's `syspolicyd` log first. For
`Error checking with notarization daemon`, have the host owner restart
`syspolicyd` and repeat the check. Do not change quarantine or reinstall.

Each spawning parent, including the probe owner, checks its own target
tmux session. Run `formation whoami` there and set `PARENT_PANE` to the
verified pane ID. Check both the tmux session and the current parent
shell without printing the search paths. Record the executable paths.

```bash
python3 -IB - "${PARENT_PANE:?verified parent pane required}" <<'PY'
import os, shutil, subprocess, sys
pane = sys.argv[1]
data = subprocess.check_output(["tmux", "display-message", "-p", "-t", pane,
                                "#{pane_id}\t#{PATH}"], text=True, timeout=5)
actual, path = data.rstrip("\n").split("\t", 1)
inherited = shutil.which("bash", path=path)
current = shutil.which("bash")
if actual != pane or not all(p and os.path.isabs(p) for p in (inherited, current)):
    sys.exit("HOLD: cannot resolve an absolute Bash executable")
print(f"pane={pane} tmux_bash={inherited} parent_bash={current}")
PY
```

Require exit 0 from both checks. The two shells can differ. Startup files
may change the worker's search path again. The [#647 gate](https://github.com/hrmtz/claude-harness/pull/647)
checks the actual worker turn. It requires a request for `/bin/bash` with
`login=false` and accepts an absolute execution path ending in `/bash`,
including Homebrew Bash, with the exact arguments, status and nonce.
Compare the native build with the private rehearsal and the TUIs,
including retained exceptions. Resolve
any conflicting launcher overrides, shell startup changes or additional
daemon versions before announcing. Repeat these checks before the probe
and the replacement spawns. The deployer records the CLI version and
binary SHA-256 at `announce`, checks them on every later phase and
rechecks under the deploy lock before the move.

### Prove the release before announcing

**Stage on a copy.** For each live home (normally `~/.codex`), copy
`plugins/`, `config.toml` and `.tmp/marketplaces/` into a private directory
(mode 0700). Preserve the layout. Never copy auth or run `switch` as a
rehearsal.

1. Run the release kit's [`stage(repo, home, commit, stack)`](../../scripts/lib/codex_deploy_release.py)
   with the registered checkout, the copy, `$RELEASE` and an `ExitStack`.
   Check every version and digest. Before closing the stack, copy only
   missing bundles to the destinations verified by [`check_destination()`](../../plugins/harness-core/lib/codex_cache_safe.py)
   inside the private copy. Require exit 0.
2. In a fresh process, stage the previous release against that copy.
   Match the expected refusal for that release. A successful stage or
   any unrelated error fails this negative control.

   * `stage()` raises `Hold` with `version-reuse` or `target-not-selectable`.
   * `check_destination()` prints `existing generation has different bytes`
     or `recorded version has different bytes` to stderr and raises
     `SystemExit(70)`.

**Count approvals.** Use the candidate cache and a private copy of the
live hook trust state. Request `hooks/list` with `cwds: [probe_cwd]`
using the probe's CLI and profile. Require an error-free listing of the
expected bundles in the copy. Preserve intentional disables. Give the
owner the exact count of approvals per plugin and in total. Remeasure
after every cut. On yoichi, release 2 needed 48 approvals and release 3
needed 5, all in `harness-formation`.

**Run the real model.** Have the owner use the live home without copying
auth, a throwaway directory outside any repository and a private tmux
server (`unset TMUX`, `tmux -S`). Use `--no-daemon` and the default sandbox.
Generate each thread's sole turn with the kit's [`codex_gate.py prompt`](../../plugins/harness-formation/lib/codex_gate.py)
and a fresh nonce. Verify each completed turn with
`observe(path, thread, nonce)`. Fixtures missed the trailing newline
in code mode on yoichi.

* Require `pass` on 3/3 turns with hooks enabled.
* For one turn only, add `-c features.hooks=false`. Require 1/1 refusal
  with `DENY=fail ALLOW=pass`.
* Record all four thread IDs. Compare the live `config.toml` SHA-256
  before and after each run. Stop on any byte change or unexpected result.
  Close the test TUIs and repeat inventory before `announce`.

### Guard source changed: new Go binaries first

The Go guard verifies the digests of its shell sources. When a release changes a frozen guard source (`plugins/harness-core/hooks/bash_command_guard.sh`, `credential_file_read_guard.sh`, `credential_patterns.sh`, `guard_heredocs.py`, `lib.sh`) or the Go code under `prototypes/hook_runner/`, binaries that are still pinned to the old release make every host fall back to the shell guard as stale. Nothing shows an error, and the hooks are about 300 ms slower again. The v2.0.1 cut nearly shipped this way.

1. Build the three binaries from the release commit with `bash prototypes/hook_runner/build.sh <new-dir>`, using Go 1.27.5 (the version in `.github/workflows/hook-runner.yml`).
2. Put them, with a `SHA256SUMS` file, in `~/go-guard-<version>` on the build host.
3. Write the new hashes into `plugins/harness-core/bin/harness-check.sha256` in the release PR. The `binary-pins` job in `hook-runner.yml` builds from the PR head and fails if any hash differs from its pin.
4. Have a second host build the same commit and compare the hashes.
5. On every host, run [`scripts/release_switch.py`](#switch-a-host-with-one-script-835). It refuses `switch` when `plugins/harness-core/bin/harness-check.sha256` does not match the binary in `--build-dir`. Immediately after `switch`, and before the verdict, it runs `bash <checkout>/plugins/harness-core/bin/install-harness-check <dir>` in that same run, then copies `plugins/harness-core/bin/scan_session_creds.py` to `~/.claude/bin/scan_session_creds.py` and names that path with `stale` when the live bytes differ. The script prints `go_guard exists=` and does not create `~/.config/harness/enable/go_guard` (the owner sets it). When `~/.local/bin/harness-hook` is installed, the same run also sends the deny and allow controls through it and fails the verdict if `go_guard fallback` in `~/.claude/state/hook_logs/hooks.log` rises.

## Announce the window and checkpoint

Set `SWITCH_UTC` to the agreed future time in `YYYY-MM-DDTHH:MM:SSZ`.
`PROBE_PARENT` is the surviving local parent approved by fm-orch.
The default is `fm-orch`. Add `--exception THREAD_UUID` once per agreed
exception on the first announcement only. Keep the reason, job owner and
fallback with the handoff.

```bash
"${DEPLOY[@]}" announce --at "${SWITCH_UTC:?agreed UTC time required}" --owner "${PROBE_PARENT:-fm-orch}"
```

Match the printed `codex-cli` version and `native_sha256` to the release record.
Expect an ASK per parent in each fleet with the time, target, worker,
pane and thread list. `parents=0/P` is normal on the first call. Have
each parent pull `formation inbox` in its own store. Check the complete
list, release ID, time and owner. Each parent closes admission and sends
a message per live worker. For a [recovery](#recover-a-held-switch-before-the-move-732),
verify handoffs for `stopped=` and `retire=` entries without contacting or
reaping their old panes. Do not restart Claude.

```bash
formation msg "${WORKER:?owned Codex ID required}" 'Finish this turn. Save a private handoff with job status. Report the path and stop work until released.'
```

A badge proves no receipt. Confirm the worker pulled the message, finished
the turn and reported a private handoff path. Keep the note outside the
checkout under the normal account, mode 0600. Include no secrets, tool
outputs, raw mailbox bodies or session text. Use this template.

```text
Worker, parent, host, fleet, home, pane, spawn UUID, old thread UUID
Original briefing path and digest, additional instructions, launch options
Worktree absolute path, branch, HEAD, changed and untracked paths
Goal, completed steps, open items, blockers, next safe action
Tests and measurements, artifact paths and digests, outstanding checks
Issue, PR, review and ASK IDs with disposition and owner
Jobs with PID, start time, supervisor, log path, checkpoint and restart plan
What must survive, who will verify it, explicit hold until owner releases
```

The parent verifies the note, files and job ownership. Confirm the
supervisor is independent of the pane and worker before relying on a job
to survive. Otherwise checkpoint and stop it safely or agree on a named
exception **before** making this plan. Resolve outstanding requests and
reviews properly. Never force a reap. For each named stop, the owning
parent rechecks the pane and thread, then runs the following.

```bash
formation reap "$WORKER"
```

Confirm any retained jobs still match their PID and start time. Keep each
exception paused. After all its workers are accounted for, each parent
runs the exact `formation resolve` command printed in its ASK. ACK,
ordinary mail and a different summary cannot grant approval. The per-run
sender has no pane. **Exit 4 from `formation resolve` means the reply
is durable but notification failed. Do not resend.** This applies to
both rounds. Have the operator repeat the corresponding `announce` or
`reopen` phase with the same run ID and check for `status=confirmed`
on that request. Use `announce --retry` only after clearing a declined
decision with its parent.

Ask the owner to keep ordinary Codex TUIs closed from `quiet` until
fm-orch releases the host. Until [#719](https://github.com/hrmtz/claude-harness/issues/719)
lands, the launcher does not enforce this pause. One interactive start
can restart the managed app-server and make `switch` return
`HOLD inventory-gap`. For Codex, allow only the printed probes and gated
replacements.

If the owner also closes a tmux pane registered with `formation register`,
wait until the pane itself is gone. From another pane on the same running
tmux server, run `formation reap <id>` before `quiet` to remove the old
registration. Skip this if quitting Codex left the pane open. Never reap
an old pane ID after a tmux server restart. Wait for [host release](#reopen-for-gated-starts)
before registering a replacement.

```bash
"${DEPLOY[@]}" quiet
```

Require `quiet stopped=S/S exceptions=E/E live=E` and
`announce parents=P/P`, with `S + E = N`. Any new process or changed
exception requires reconciliation. Hold until the announced time.

## Switch and prove the first start

```bash
"${DEPLOY[@]}" switch
```

The script acquires the #601 host lock, locks every profile, prepares all
bundles from `git archive`, checks version selection and destination digests,
backs up the original commit under `~/sanada_backup_persistent` and
fast-forwards the clean registered checkout. Ignored hook bytecode in the
live tree never enters a bundle. Only missing generations get an exclusive
rename. Expect a `published` or `verified` digest per plugin and home,
then `switch published`. Compare the digests across hosts. If interrupted
after the move keep everyone paused. Re-run the identical `switch` to
finish a matching partial publication. A conflict requires a new reviewed
release. Never copy the checkout into the cache or remove a ledger entry.

Record the printed `probe=` ID for each `home=` hash and every exception
challenge. The first Codex start in **each** home is its owner's probe.
From the named parent in its original local tmux session, set `PROFILE`
to the approved absolute home and `PROBE` to the corresponding printed ID.
Only now run the check-only launcher and a no-work probe. The command
printed under each `probe=` line matches the last line below with the ID
filled in. The probe must copy the gate calls verbatim.
Review the model and effort each release and update this block with [`PROBE_SPAWN`](../../scripts/codex_deploy.py).

```bash
(
  set -euo pipefail
  umask 077
  CODEX_HOME="${PROFILE:?home required}" CODEX_CACHE_SAFE_CHECK_ONLY=1 "$HOME/.local/bin/codex-cache-safe"
  BRIEF="$(mktemp -d)/check.md"
  printf '%s\n' '## Mission' 'Gate rehearsal only. Report ready and hold. Do no project work.' > "$BRIEF"
  CODEX_HOME="${PROFILE:?home required}" formation spawn --cli codex --model gpt-6.3-astra --effort low "${BRIEF:?probe briefing required}" "${PROBE:?printed probe ID required}"
)
```

On a review hold, match the handlers and per-plugin counts at the probe's
own prompt to the pre-announcement measurement. Stop on any mismatch.
Approve only the expected hooks once for this home. Preserve intentional
disables. Use `/hooks` if needed. Only the spawning parent retries a held
gate after review.

```bash
formation gate "$PROBE"
```

Require `DENY=pass ALLOW=pass` and the probe acknowledgement. An uncertain
briefing delivery is a stop. Inspect its disposition without resending.
The gate needs the specific guard denial and a successful nonce echo in
one completed turn. It rejects an ordinary command error, a blocked echo,
stale evidence or a different shell. Keep all probes alive for verification.

```bash
"${DEPLOY[@]}" probe
```

Require `probe passed=H/H`. The probe, each replacement and each named
exception must run the same executable bytes as the recorded native CLI.
An unknown or different process digest holds the deployment even if the
turn passed both controls. The owner then retires just these no-work
probes, one `formation reap "$PROBE"` per ID. Do not restart workers yet.

### Sync Claude hooks on each host

`switch` updates the checkout but leaves Claude's settings and fallback
scripts untouched. Keep Claude workers running with work paused.

```bash
printf '%s\n' "$HOME"/.claude*/
ls -ld "$HOME"/.claude*/settings.json "$HOME"/.claude*/hooks
```

The scripts target `~/.claude`. In every other Claude config directory,
verify with `resolve_path` that `settings.json` and `hooks/` link to their
counterparts in `~/.claude`. If either link is missing or points elsewhere,
**stop and ask the owner**. Sync the shared pair once.

Record the Sanada backup path and both check statuses. The initial
[wiring check](../../scripts/check_hook_wiring_drift.py) may exit 1 with
a drift report. Exit 2 always stops.

```bash
set -o pipefail
BACKUP="$(mktemp -d "$HOME/sanada_backup_persistent/claude-$RUN.XXXXXXXX")"
python3 -IB "$REPO/scripts/check_hook_wiring_drift.py" | tee "${BACKUP:?}/before"
```

Use this host's pre-switch commit and the primary checkout at `$RELEASE`.
Every dry-run names the tree it actually read:

```text
source-tree: <checkout path>
source-commit: <40 hex chars>
source-dirty: 0
```

Without `--source` that checkout is the primary, even when the script is
started from a worktree
([#836](https://github.com/hrmtz/claude-harness/issues/836)). A dirty tree
is not that commit's plan. Stop unless `source-commit` equals `$RELEASE`
and `source-dirty` is 0.

To read a tree that is not the primary (a release worktree, before the
primary moves) and still print the paths from after the switch, set
`$RELEASE_TREE` to a checkout of `$RELEASE`:

```bash
python3 -IB "$REPO/scripts/sync_hooks_to_live.py" --dry-run --source "$RELEASE_TREE"
```

Hook paths in the plan are
`~/.claude/hooks/`. Other plugin paths are the primary checkout, not the
source tree. `--source` without `--dry-run` is refused and writes nothing.
The apply below always reads the primary. Do not apply until a plain
`--dry-run` (no `--source`) names the primary checkout at `$RELEASE`.

`scripts/release_switch.py` still predicts from a `git clone --local` of
the release commit. The release's own sync may predate `--source`, and the
clone makes that script its own primary. If the clone fails, the script
prints which tree it read. Non-hook paths in the clone's plan use the
clone directory. Prefer the `--source` command above when this repo's sync
script is the one that runs.

```bash
BEFORE="$(jq -er '.head' "$HOME/.local/state/harness/codex-deploy/$RUN.json")"
git --no-replace-objects -C "$REPO" diff "${BEFORE:?}" "$RELEASE" -- 'plugins/*/hooks/hooks.json'
python3 -IB "$REPO/scripts/sync_hooks_to_live.py" --dry-run --source "$REPO"
```

After the switch, `$REPO` is the release checkout. Require exit 0,
`source-commit` equal to `$RELEASE`, and `source-dirty` 0. Review the
`planned` lines, the totals and preserved live-only events by hand. Check
live registrations privately. Trace each planned change to the manifest
diff. Stop if any local setting, matcher or hook would be lost. Back up
both targets. [Sync](../../scripts/sync_hooks_to_live.py) also prints its
own `backup ->` path.

```bash
cp -p "$(resolve_path "$HOME/.claude/settings.json")" "$BACKUP/settings.json" &&
cp -a "$(resolve_path "$HOME/.claude/hooks")" "$BACKUP/hooks" &&
python3 -IB "$REPO/scripts/sync_hooks_to_live.py"
```

Require exit 0 from the backup and apply before checking again.

```bash
python3 -IB "$REPO/scripts/check_hook_wiring_drift.py" | tee "$BACKUP/after"
```

**Gate on the second check.** Require a complete report, exit 0 or 1 and
no `DORMANT` section. Compare `after` with `before`. Each remaining finding
must match the same section, event, name and count where shown. Stop on
any new or changed finding, even on exit 0. Accept exit 1 only if the
owner can explain every remaining finding as a local, non-plugin entry.

In a fresh Claude session, request both printed commands as separate
Bash calls. Require the PreToolUse denial citing `pgrep -f` (1/1), then
exit 0 with the exact nonce (1/1). A shell error fails the denial control.

```bash
(cd "$KIT/plugins/harness-formation/lib" &&
  python3 -B -c 'import codex_gate, uuid; print(*codex_gate.commands(str(uuid.uuid4())), sep="\n")')
CLAUDE_CONFIG_DIR="$HOME/.claude" claude
```

Close the control session. Hold `reopen` on any failure. To undo, move the
changed hook tree aside and copy the saved `hooks/` and `settings.json`
back to their resolved paths. Also restore or delete
`~/.claude/state/harness-sync-deployed.json`. The sync backup copies that
file as `harness-sync-deployed.json` when it is a regular file. That file
copy is the undo. Do not undo a hook sync by running
`sync_hooks_to_live.py` from an older tree. A sync that does not recognise
the current command text keeps those rows and appends its own, so each
hook runs twice
([#848](https://github.com/hrmtz/claude-harness/issues/848)). The record
lives beside other harness state, not in `settings.json`: Claude Code
validates that file, and other tools rewrite it. Each entry is
`{"text", "hook"}`. A later sync replaces a recorded text only when that
hook is still declared and the text is a harness dispatcher. A missing,
unreadable, or corrupt record drops nothing. A sync that predates the file
still appends.

### Only named exceptions

The parent must locate the original paused thread and verify its binding
again. At an agreed idle prompt the parent opens `/hooks`, inspects and
approves the expected changes, then sends a fresh line to wake that same
thread. Generate the line with the challenge printed by `switch` for
that UUID. Send exactly the generated prompt as one user turn. No pasted
shell transcript, extra instructions or automatic pane input.

```bash
python3 -IB "$KIT/plugins/harness-formation/lib/codex_gate.py" prompt "${CHALLENGE:?printed challenge required}"
```

Wait for completion and keep the exception paused. The deployer verifies
each fresh pair before reopening and again in the report. The challenge
must remain in the final 8 MiB of the thread log at both checks. If the turn
fails, keep the host closed. Do not reuse its nonce. Coordinate a new
reviewed recovery run with the owner.

## Reopen for gated starts

```bash
"${DEPLOY[@]}" reopen
```

Each parent pulls the new ASK and checks it against the original roster.
With `--carry`, the ASK includes earlier stops and retirements. For
[old-format runs](#rollback-and-recovery), the ASK omits earlier stops
and no parent gets an ASK if the new inventory is empty.

Set `PROFILE` to the worker's original home.
Recreate the launch options, use the same fleet, parent and worker ID,
and return to the recorded worktree. Verify the original briefing digest,
branch, HEAD and local changes. Combine the briefing and handoff under a
**hold** instruction.
Retain the old thread ID for reference. Use a fresh Formation spawn so
the gate runs before any task reaches the worker.

**Only consider `codex resume` after the owner has approved the new
hooks in a probe in that home and the probe has passed both controls.**
The [rehearsal](#what-the-yoichi-rehearsal-measured) preserved history
before approval but left the guard inactive. A resumed old UUID cannot
count as a fresh replacement in this procedure.

```bash
(
  set -euo pipefail
  umask 077
  cd -- "${WORKTREE:?original worktree required}"
  NEXT="$(mktemp -d)/restart.md"
  {
    printf '%s\n' 'Deployment hold. Read the context, verify the worktree, report ready and stop. Wait for parent release before acting on the original task.'
    cat -- "${ORIGINAL:?original briefing required}"
    printf '\n## Restart handoff\n'
    cat -- "${HANDOFF:?verified handoff required}"
    printf '\nRemain paused until your parent releases this deployment hold.\n'
  } > "$NEXT"
  CODEX_HOME="${PROFILE:?original home required}" formation spawn --cli codex "$NEXT" "${WORKER:?original worker ID required}"
)
```

A new prompt for review after a successful probe deserves investigation.
Check the selected version, profile and dispatcher before any approval.
A failed startup holds its briefing. Use `formation gate "$WORKER"`
only as that worker's parent after resolving the cause. Require both
controls to pass, confirm the new worktree and handoff with the worker
and check retained jobs again. Once all listed workers are ready, the
parent uses the exact `formation resolve` command from the **reopen**
ASK. As with announce, only `reopen --retry` replaces declined requests.

```bash
"${DEPLOY[@]}" report
```

Require `reopen parents=P/P`, `respawned=F/N exceptions=E/E retired=R/N`,
`missing=0 failed=0 unknown=0 live=L/L` and exit 0. The original
denominator includes exceptions and approved retirements. Require
`F + E + R = N` and `L = N - R`. Normally `R = 0`. Each replacement needs a new
process identity, spawn UUID and thread. A departure, an extra arrival,
a resumed old thread or an unverified survivor holds the host. Retain
`~/.local/state/harness/codex-deploy/$RUN.json` privately. Share only
IDs, counts and digests. Only fm-orch releases admission and tasks after
the host is green. Parents relay the release to their own workers.

For each manual registration removed before `quiet`, the owner starts
`codex --no-daemon` in a new pane after fm-orch releases the host. The owner
runs `formation register --cli codex <id>` **from the new pane** with the
original ID. Check `formation whoami` for `context=worker`.

## Rollback and recovery

**After an aborted run.** Keep the old run ID, inventory and handoffs.
For a recorded pre-move hold, [use `announce --carry`](#recover-a-held-switch-before-the-move-732).
Add `--retire` for each retirement recorded by the worker's parent.

**Old-format runs only (no hold record).** `--carry` refuses these runs.
If all workers stopped, recovery starts with an inventory of zero.
Never accept `0/0` for earlier stops. After replacements arrive,
`report` returns `HOLD unverified-respawns` (exit 3). Match every
stopped worker by hand against the old run. Verify a fresh process
(PID and start time), spawn UUID, thread ID and passing gate for each
replacement. Record each retirement separately with its parent's decision.
Keep the hold until fm-orch reconciles the full original roster and
explicitly releases the host.

**CLI or shell drift.** Keep the fleet paused. Have the host operator
pin or reinstall the recorded native CLI and restore the verified shell
resolution. Repeat the CLI and shell checks, including the binary
digest. Before publication, retry the held phase with the same run ID.
After publication, repeat from the probe with the recorded CLI. If a
failed probe needs replacing, resolve its delivery status first, retire
only that probe and reuse its printed ID for a fresh gated start. A
previously verified probe is cached for the run. If workers may have
started with a different build after that pass, account for them and
start a new approved window with a fresh probe. Retain the earlier
handoffs and denominator. A plugin version bump cannot fix a CLI mismatch.

Before the move, abort by leaving the checkout and cache untouched.
Each actual parent closes its outstanding ASK with
`formation resolve "$REQUEST_ID" aborted`. This declines the plan.
Account for already stopped workers and their handoffs. Reopen the prior
guarded environment only after approval, checking its selected versions,
startup controls and full roster first.

### Recover a held switch before the move (#732)

**Trust limit.** The restart count relies on honest records. Formation
stores the `[HOLD]` row in each parent's mailbox and the confirmed
`announce` ASK in its request log. Any process running as the same OS
user can append to or edit both. An agent with that access can forge a
hold or shrink the roster without detection. This is the same limit
measured for [ASK approvals in #621](https://github.com/hrmtz/claude-harness/issues/621).

For a switch held during preparation (for example, `version-reuse`), keep
the original handoffs and record `PREVIOUS_RUN` before preparing the new
reviewed kit, run ID and window. Repeat inventory, even if it shows zero.
On the first announcement of the recovery run, use the previous **run ID**.

```bash
"${DEPLOY[@]}" announce --at "${SWITCH_UTC:?agreed UTC time required}" --owner "${PROBE_PARENT:-fm-orch}" \
  --carry "${PREVIOUS_RUN:?held run ID required}"
```

Freeze `PREVIOUS_RUN`. The first valid carry reserves it for the new run
ID and prevents the old run from switching. Keep `$PREVIOUS_RUN.carried`
beside the original JSON. Retry with the same recovery ID.

The host and checkout must match. The deployer checks the full roster
against each parent's confirmed announce ASK and pre-move hold record.
A quiet run alone or a run that started moving cannot authorize a carry.
Keep the host paused if evidence is missing or inconsistent.

The recovery roster includes all previous workers and their homes.
Name each unchanged live exception again with `--exception` and prove
it with the new challenge. A departed exception needs a fresh gated
replacement or a recorded retirement. Each parent verifies the handoffs
for `stopped=` entries. Never reap a historical pane ID.

If a parent has retired a stopped worker, append
`--retire "$OLD_THREAD_UUID" no-open-items` to that same announcement,
once per retirement. Use the old thread UUID and a public reason code
(1–48 lowercase letters, digits or hyphens, starting with a letter).
Both ASKs bind the decision and reason to the original parent. Check
each `retire=` entry before resolving. Leave retired workers stopped.
Repeat quiet, switch and probe. [Sync and verify Claude hooks](#sync-claude-hooks-on-each-host)
before reopen and report. Match each `retired_by=` and `reason=` to the
handoff. A live retired worker holds the host.

### Recover after the move

After the move, **a checkout rollback alone leaves the new cache
selectable**. Keep all fleets paused. The backup tar preserves source
for comparison. Do not reset, overwrite, delete or retag a generation.

1. Restore service from an already verified isolated environment only if
   it includes the matching previous dispatcher, marketplace, home and
   selected cache. Verify the controls and the entire original roster.
2. On first distribution expect no such environment. Prepare a reviewed
   forward repair in a separate worktree on top of the current commit.
   Restore known-good handler contents and dispatcher, retain the startup
   and deployment checks, and give restored bundles **fresh, higher**
   versions. Verify native selection and the new digest record.
3. Close outstanding ASKs as aborted. Set `REVIEWED_COMMIT` to the approved
   recovery commit. Use a fresh kit, run ID and window. Repeat from
   inventory through report. The previous run has already started moving,
   so `--carry` refuses it. Reconcile the full original roster against the
   [restart and report checks](#reopen-for-gated-starts) before release.

## What the yoichi rehearsal measured

On 2026-12-23 the private fixture used Codex CLI 0.179.0, the startup
gate at `e05b8a1`, a private tmux server, disposable homes, a synthetic
local plugin wrapping the Bash guard and a loopback Responses fixture.
No production account, live checkout or fleet was involved.

* **Resume, one old thread.** Approve version 1.0.0, close the TUI,
  publish 1.0.1 from a disposable Git archive and resume the old UUID.
  The next model request contained the previous challenge. The first
  resume prompted for review (1/1). Skipping review in the fixture left
  zero hook calls and failed DENY while ALLOW succeeded. A fresh probe
  approved 1.0.1 and passed both calls. Another resume of the same UUID
  included both prior challenges, showed no review prompt (0/1) and
  passed with two 1.0.1 hook calls. History and trust are independent.
  This does not prove production login or restore a fresh launch's gate
  binding. Use new spawns with handoffs for this procedure.
* **Restart, one run without a switch.** One scripted parent used real
  Formation commands with three private Codex workers. Start the timer
  at the first pause message. A fixture wake queued each synthetic
  handoff, then the parent waited for reports, reaped its children and
  spawned replacements serially. Stop after all three new gate pairs
  and acknowledgements. Handoffs 3/3 took 10.407 s, reaps 3/3 took
  0.619 s and fresh starts 3/3 took 36.985 s. Total **48.010 s** from
  the unrounded clock. This excludes publication, probe approval,
  human coordination, real task completion and network model latency.
* **Shell selection.** Before #647, a Homebrew-first search path recorded
  `/opt/homebrew/bin/bash` and held the worker despite the matching nonce
  and exit 0. With `/bin` first it recorded `/bin/bash` and passed. The
  [#647 replay](https://github.com/hrmtz/claude-harness/pull/647) passed
  3/3 trusted starts for each path order and held 3/3 untrusted starts
  for each. Keep the request and the paired control unchanged.
