# First Codex hook deployment on a shared host (#528)

**Deploy owner is fm-orch.** This manual procedure needs the lead's approval
for the exact release and host. Run from an operator shell outside Codex.
Keep work and launches closed across **all** fleets through the final decision.
A host whose owners cannot enforce this pause waits. The
[design and limits](../designs/CODEX_HOOK_TRUST_528.md#step-1-pause-publish-and-repair)
apply even when every hook appears active.

Never put #601 (`d313cb8`) live by itself. The checkout move activates
its launch checks immediately. Every new Codex start can be refused until
publication. Include #604 and this deployer in the same reviewed target.
Before the **first remote deployment** require a reviewed, merged fix for
[#611](https://github.com/hrmtz/claude-harness/issues/611) in the release on
both ends. Local `formation gate` alone cannot protect `spawn --host`.
Keep remote starts disabled until the remote briefing hold and same-thread
recovery have passed on a private fixture. An open issue, a draft or a
sender-only change does not satisfy this condition.

On any launcher exit 70, **stop, report the block to your own parent and name
fm-orch as the deploy owner**. Include the host, pane and generation ID.
The parent coordinates with fm-orch. Never bypass the launcher, run a
plugin add, remove a generation or try to publish from a worker.

## Prepare each host separately

Use the machine's normal deploy account and its local Formation stores.
Run one host through release or rollback before starting the next. Obtain
the full reviewed Git commit from the lead. Use Bash, Python 3, Git, jq,
tmux and `timeout` or `gtimeout`. Darwin also needs `lsof`. Confirm the
native Codex build matches the TUIs and supports `queue --thread`. Use
the registered native binary, without a launcher override.

| Host | Initial local command | Required check before the first switch |
| --- | --- | --- |
| yoichi | `test "$(hostname -s)" = yoichi` | Check the macOS dispatcher links, every tmux server and the selected cache directories. Investigate an unowned app-server before proceeding. |
| chichibu | `test "$(hostname -s)" = chichibu` | Apply the remote prerequisite above. On Linux check the sibling `cache/claude-harness/plugins` link and the actual selected directories independently. Legacy test residue requires fresh versions. Leave those directories intact. |
| laddie | `test "$(hostname -s)" = laddie` | First establish whether Codex uses this checkout or cache. If so apply the same remote prerequisite and inventory locally. If absent, record the host owner's confirmation and skip deployment. |

Use the rest of this runbook **on each applicable host**, including hosts
with zero workers. Compare every home, dispatcher and plugin digest with
the reviewed release record. The same version must have the same bytes
on every host. Do not use a different worktree's registry or launcher.

### Obtain the tool without moving the checkout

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
test "$(readlink -f "$(command -v codex)")" = "$REPO/plugins/harness-core/bin/codex-cache-safe"
test "$(readlink -f "$(command -v formation)")" = "$REPO/plugins/harness-formation/bin/formation"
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
RUN="$(hostname -s)-$(date -u +%Y%m%dT%H%M%SZ)"
DEPLOY=(python3 -IB "$KIT/scripts/codex_deploy.py" --repo "$REPO" --run "$RUN" --commit "$RELEASE")
```

Require exit 0 from each command. For a remote rollout verify the reviewed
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

## Run one phase at a time

**First run only the read-only inventory.** No installer or launch check
from the old checkout is safe as a dry run. The old launcher can publish
even when asked to check only.

```bash
"${DEPLOY[@]}" inventory
set +e
```

Expect `inventory covered=N/N unknown=0`, `homes=H/H`, one binding per open thread and
a generation map per home. IDs and path hashes identify the fleet, server,
pane, worker, parent, process start, thread and Codex home. Native selection
runs against disposable empty version directories. It identifies the
selectable version. The paired check establishes actual guard behavior.
Reconcile the result with all parents, including idle and standalone users.
A shared server with no verifiable owner, an unregistered process, a
missing thread, a held startup gate or any mismatch blocks the host.
Do not hide a process by omitting a store. Have its owner account for it
or gracefully retire it and repeat inventory. A zero denominator is
acceptable only after independently confirming a drained host.

```bash
"${DEPLOY[@]}" baseline
```

Expect `parents=0/P`, `passed=0/N` and exit 3 on the first request.
Each parent pulls `formation inbox`, checks all listed loaded threads,
brings them to a turn boundary and runs the exact `formation resolve`
command in that ASK only if agreed. An ACK, a badge, a message or a
different answer grants nothing. The sender is a per-run deploy ID with
no pane. A reply may be durable even if notification fails. Check the
request ID before retrying. No keystrokes are sent. Repeat the same phase.

```bash
"${DEPLOY[@]}" baseline
"${DEPLOY[@]}" announce
```

The setup uses errexit through inventory. After that, run each command
separately and inspect its status. Require a full pass with
`baseline passed=N/N failed=0 unknown=0` before `announce`.
The announcement asks every parent to stop tasks and background work and
hold new launches. Exit 3 means decisions are outstanding. Have all parents
pull, verify the hold and resolve the new ASKs. Keep ordinary work stopped
throughout the following phases.

```bash
"${DEPLOY[@]}" pause
```

Require `pause parents=P/P` and exit 0. Any change of process, thread,
parent, binding, checkout or generation invalidates the pre-move plan.
Resolve it while held and repeat inventory and baseline under a new run ID.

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

After the lock releases, use the new launcher for each inventoried home.

```bash
CODEX_CACHE_SAFE_CHECK_ONLY=1 "$HOME/.local/bin/codex-cache-safe"
"${DEPLOY[@]}" repair
```

Require exit 0 from each launch check. Set `CODEX_HOME` explicitly when
checking another profile. Expect a fresh round of ASKs. Each parent must
account for departures and replacements, open `/hooks` in each current
session, inspect the changed handlers and approve only the expected
changes. Preserve intentional disables. Resolve only when ready for a
queued wake and paired control. On a held **new** local worker only its
spawning parent runs `formation gate WORKER_ID` after review. This releases
the held briefing on success. For a running worker `repair` uses the same
gate's queue, prompt and verifier without releasing any briefing. No pane
capture, paste or automatic trust action is involved.

```bash
"${DEPLOY[@]}" repair
"${DEPLOY[@]}" report
```

Require `repair passed=L/L failed=0 unknown=0`. Expect `before passed=N/N`,
`after passed=S/N` with the original denominator, explicit departed and
replaced counts, arrivals and `live=L/L`. Every departure needs disposition
and each replacement needs its own pass. A report after drift stays closed
until fresh parent confirmation and proof. The private run record is
`~/.local/state/harness/codex-deploy/$RUN.json`. Retain it and the digests.
Share only IDs, counts and hashes.

The control requires the specific Bash guard denial and an executed nonce
echo in the same fresh turn. A missing result, a generic refusal and a
blocked echo all fail. On exit 2 (validation or I/O) or 3 (hold), stay
paused and inspect the failing phase. Repeat it for pending decisions.
For a declined ASK or failed pair, first have the parent inspect any
uncertain queue delivery. Use the same phase with `--retry` to request
fresh agreement, then repeat it without `--retry`. Never replay blindly.

### Check new starts before reopening

Designate one spawning parent for each home. Run these commands in that
parent's own tmux session after the host owner authorizes the two test
starts. Use a fresh ID for each attempt. Keep real assignments closed.

```bash
CHECK_ID="guard-$(date -u +%Y%m%dT%H%M%SZ)"
BRIEF="$(mktemp -d)/check.md"
printf '%s\n' '## Mission' 'Gate rehearsal only. Stay paused. Do no project work.' > "$BRIEF"
formation spawn --cli codex "$BRIEF" "$CHECK_ID-a"
```

Expect `DENY=pass ALLOW=pass` before briefing delivery. If the first
worker is held for review, approve the expected changes there and run
`formation gate "$CHECK_ID-a"` as its spawning parent. Stop on an uncertain
delivery. Only proceed after a verified first start.

```bash
formation spawn --cli codex "$BRIEF" "$CHECK_ID-b"
```

Require a passing pair and **zero review prompts** on this second start.
Have the parent finish these two checks, record their dispositions and
retire just the two rehearsal workers. Reconcile again with `repair` and
`report`. Only fm-orch can release the hold after all checks succeed.

## Rollback and recovery

Before the move, abort by leaving checkout and cache untouched. After a
move, **a checkout rollback alone leaves the new cache selectable**. The
backup tar preserves the previous source for comparison.
Do not reset, overwrite, delete or re-tag a generation.

1. Keep all fleets paused. Record the last verified commit, dispatcher
   target, per-plugin digests and home IDs. Restore service from an already
   verified isolated previous environment only if it includes the matching
   dispatcher, marketplace, home and selected cache.
2. Otherwise prepare a reviewed forward repair on top of the current
   commit in a separate worktree. Restore the known-good handler contents
   and dispatcher, retain the startup and deployment checks, and assign
   **fresh, higher** versions to the restored bundles. Verify those versions
   win native selection and review the new digest record.
3. Set `REVIEWED_COMMIT` to the approved recovery commit. Use a fresh kit
   and run ID. Repeat the exact inventory, baseline, announcement, pause,
   switch, launcher checks, repair, cold starts and report above. If a
   broken session cannot pass baseline, its owner must repair it or
   checkpoint and retire it while held. Account for every replacement
   before release. Without full coverage, keep the host closed.
