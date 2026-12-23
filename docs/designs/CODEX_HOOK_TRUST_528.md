# Codex hook trust during a harness deploy (#528)

**Measured on Codex 0.179.0.** The hook runner checks the selected installed
bundle on each invocation. The guard denied the marker after 16/16 source
edits, 0/16 identical edits in the cache and 16/16 cache restores. Adding
a newer version to the same cache also broke running threads. The
43-second checkout change alone did not reproduce chichibu's failure.

**Decision for review.** Give each release an immutable marketplace and
installed bundles, its own writable Codex home and separate app servers.
Resolve the release once per launch. Keep the previous environment intact.
Verify every original thread with a deny and an allow. A fresh `trusted`
listing cannot certify an older thread.

This is a lab report and a proposed design for [#528](https://github.com/hrmtz/claude-harness/issues/528).
The trials changed only disposable installations. The [Stage 2 deployment
hold](https://github.com/hrmtz/claude-harness/blob/025188b4fc819915ae29ccbe5676e46fa5198ab4/docs/hook_removal_stage2_runbook.md#L684-L705)
remains in effect. This document does not authorize a rollout.

## A. What changed the outcome

Measured on macOS arm64 with `codex-cli 0.179.0`. The [replay](#replay)
uses fresh homes, a private tmux socket and a loopback Responses fixture.
The fixture supplies the same two `exec_command` calls to the real TUI in
one turn. The only test plugin is `toy@lab528`. The fixture needs no sign-in.

- **D** writes a unique marker if it runs. The toy Bash `PreToolUse` must
  return `DENY528` and D must leave no marker.
- **A** writes a different marker. It must run. The hook writes a separate
  receipt per invocation with `PLUGIN_ROOT` and a thread identifier hash.
  A complete pair requires both tool results. A failed hook, a generic block
  or a missing result never counts as a successful D denial.
- Each fraction counts trials. Repeated turns in a given UI use
  one thread. Unless specified, each TUI uses `--no-daemon`. The shared run
  points several TUIs at one explicit `0.179.0` Unix app-server. I excluded
  the pilot because `codex app-server daemon version` in 5/5 sampled
  disposable homes reported a 0.180.0 server alongside the 0.179.0 CLI.
  Check both versions during an incident.

### File and timing controls

Probes 1–68 used four local marketplace installations. Each hook receipt pointed
inside `$CODEX_HOME/plugins/cache/lab528/toy/1.0.0`. For each location I
appended one newline to one file at a time, probed, restored the bytes, then
probed again. The four files were `hooks/hooks.json`, `hooks/check.py`,
`.codex-plugin/plugin.json` and unrelated `notes.txt`. The manifest version
and the parsed hook definition stayed constant.

| Layout | D blocked at baseline | D blocked with source edit | D blocked with cache edit | D blocked after each restore | A ran |
|---|---:|---:|---:|---:|---:|
| Local Git checkout | 1/1 | 4/4 | 0/4 | 8/8 | 17/17 |
| Same checkout with `cache/lab528/plugins -> checkout/plugins` | 1/1 | 4/4 | 0/4 | 8/8 | 17/17 |
| Plain directory copy | 1/1 | 4/4 | 0/4 | 8/8 | 17/17 |
| Marketplace's `plugins` directory is a symlink | 1/1 | 4/4 | 0/4 | 8/8 | 17/17 |

All 16 cache edits produced `plugin contents changed; hook approval required`.
Both commands ran, with 0/32 hook receipts. All 16 cache restores recovered
on the next pair in the same thread without a restart or approval. The
extra symlink in row two is a sibling of `toy`, outside the hashed root.

- Switching the fixture checkout for 43 seconds changed only the note. With
  and without the sibling symlink, D blocked 2/2 before, 2/2 during and 2/2
  after the switch. A ran 6/6 (probes 69–74).
- Touching the cached note changed only its timestamp. D blocked 1/1.
  Adding an empty directory gave 0/1, removing it gave 1/1. Adding
  `__pycache__/x`, `.venv/x`, `probe.egg-info/x` and `probe.pyc` together
  gave 1/1. Renaming the last file to `included.txt` gave 0/1 and moving it
  back gave 1/1. A ran 6/6 (probes 75–80).
- In probes 81–83 the local provider paused between D's result and A's
  request. Changing the cached note then left only D's receipt (1/2).
  Restoring it at the same point on the next turn left only A's (1/2).
  Changing it for two seconds and restoring it before A left both (2/2).
  D blocked 1/1, 0/1 and 1/1 respectively. A ran 3/3. This isolates a check
  at each invocation within a turn. No persistent failure from a transient
  edit was observed.

### A second generation can move a running thread

In probes 94–112 only `plugin.json` changed between 1.0.0 and 1.0.1.
Both version directories survived publication. The two test homes used
the same Git source. Only one had the sibling symlink.

| Operation | D blocked | A ran |
|---|---:|---:|
| Preflight on 1.0.0 | 2/2 | 2/2 |
| Copy 1.0.1 into one cache with source still at 1.0.0 | 0/1 in that home, 1/1 in the untouched home | 2/2 |
| Change the source version to 1.0.1 | 0/1 with 1.0.1 cached, 1/1 without it | 2/2 |
| Run `codex-cache-safe` preflight in both homes, both exit 0 | 0/2 | 2/2 |
| Open `/hooks` and press `t` in both old threads | 0/2 | 2/2 |
| Restore source 1.0.0, leave 1.0.1 installed | 0/2 | 2/2 |
| Move 1.0.1 outside one disposable cache | 1/1 there, 0/1 in the other home | 2/2 |
| Return 1.0.1 to that cache | 0/1 | 1/1 |

Moving 1.0.1 was a lab control. Doing this to a live cache can strand threads
using that version. The launcher [publishes missing directories](../../plugins/harness-core/bin/codex-cache-safe#L26-L39)
and [checks version convergence](../../plugins/harness-core/bin/codex-cache-safe#L285-L306).
Those checks succeeded while both guards failed.

### Which approval helped

[Formation starts an independent server for each Codex worker](../../plugins/harness-formation/bin/formation#L1578-L1584).
Use the independent-server result for that launch path. The shared-server
result explains why a successful repair from another TUI needs verification.

- **No previous approval (117–118).** Skipping the only new hook let D and A run
  (1/1 each). `/hooks` showed one installed, zero active and one for review.
  Pressing `t` for the single inspected toy hook made D block 1/1 and A run
  1/1. A changed, previously approved generation behaved differently.
  Skipping 1.0.1 then pressing `t` showed one active and gave 0/2 D blocks
  and 2/2 A runs (111–112).
- **Previously approved bytes changed (84–88).** In the existing thread, `/hooks`
  still showed one active. Opening and closing the view, pressing `t`, and
  toggling off then on left D at 0/1 after each operation. A ran 4/4
  including the off state. With the hook disabled there was no trust error.
- **Changed command (supplement 21–28).** Appending a harmless argument to
  the hook command in the installed `hooks.json` left D unguarded both
  before and after pressing `t` (0/2 blocks). D blocked once before the
  edit and once after restoring the file (2/2). Publishing the new
  command in 1.0.1 showed zero active in `/hooks`. D still ran before and
  after `t` (0/2 blocks), and a fresh cwd listing said `modified`.
  Startup review restored the approving process (1/1) and left the original
  unguarded (0/1). A ran 8/8.
- **Independent servers sharing a home.** After approving the changed note
  at startup, the approving TUI and a clean relaunch blocked D 2/2. The old
  TUI blocked 0/1, even though a fresh `hooks/list` for the cwd now reported
  `trusted`. Restoring the original bytes reversed the two live results,
  1/1 in the original thread and 0/1 in the approving thread. A ran 5/5.
  For 1.0.1, startup approval likewise gave 1/1 in the new process and 0/1 in
  the old process, with 2/2 A runs.
- **One shared server (122–138).** After changing the note, the original thread
  blocked 0/2 before and after opening `/hooks`. Approval in the second TUI
  restored both (2/2). Reverting the bytes then failed in both (0/2).
  Approving the original bytes in a third TUI restored 3/3. After adding
  1.0.1 to the cache, D ran in all three threads (0/3 blocked). Approving
  1.0.1 in a fourth TUI restored all four (4/4). The three original thread
  hashes stayed the same. All four threads now used 1.0.1. Including the
  initial baseline (D blocked 1/1), A ran 17/17.
- **Failure policy (117–121).** With `onFailure: block`, changing the approved cache
  stopped both calls (0/2 commands executed, 0/2 receipts). Before the
  change and after restoration, D blocked 2/2 and A ran 2/2. The first-use
  skip above used this same policy. A disabled, trusted hook also let both
  calls run (2/2) without a trust warning.

### Why the results differ

These links refer to the [0.179.0 release](https://github.com/openai/codex/releases/tag/rust-v0.179.0).

1. **Choose a root.** The [store](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/plugin-materialization/src/store.rs#L113-L120)
   builds `marketplace/plugin/version`. The [selector](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core-plugin-common/src/installed.rs#L45-L72)
   prefers a directory named `local` and otherwise chooses the greatest
   valid version under its comparator. A [cached plugin load](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core-plugins/src/manager.rs#L749-L791)
   checks the installed root again. [Turn activation](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core/src/session/plugin_selection.rs#L10-L31)
   refreshes the hook set when selected sources or warnings differ.
2. **Check the selected bundle on each call.** The [command runner](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/command_runner.rs#L224-L255)
   [verifies trust](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/plugin_trust.rs#L27-L68)
   before launching the command. The [fingerprint](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/plugin_fingerprint.rs#L27-L90)
   covers sorted relative paths, entry kinds, file lengths and bytes.
   The four exclusions tested above are basename rules. A symlink *inside*
   the bundle is an unsupported entry. The two symlink trials used links
   outside the selected bundle. Neither a version bump nor a change in
   `hooks.json` is necessary to invalidate an installed bundle.
3. **Compare against the thread's approvals.** The [hook identity](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/declarations.rs#L12-L36)
   includes plugin ID, declaration path, event and group/handler positions.
   It has no release slot. [Discovery](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/discovery.rs#L917-L1008)
   separates the declaration hash from bundle approval. A declaration-only
   approval can use a [first-use baseline](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/plugin_trust.rs#L72-L115)
   under `.hook-trust`, scoped to the user config path and plugin ID.
   **INFERRED** A fresh listing can therefore write that baseline. Never
   seed it by hand or treat listing an unverified legacy bundle as read-only.
4. **Distinguish the two lists.** In a [running TUI](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/chatwidget/hooks.rs#L29-L33)
   `/hooks` requests the thread's [stored entries](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/registry.rs#L159-L169).
   The [cwd request](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server/src/request_processors/catalog_processor.rs#L658-L747)
   uses [listing-time fingerprinting](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/discovery.rs#L312-L330).
   The [trust action](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/bottom_pane/hooks_browser_view.rs#L207-L246)
   skips entries already shown as trusted. Actual [approval writes](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/hooks_rpc.rs#L64-L97)
   request a [reload in that server's thread manager](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server/src/request_processors/config_processor.rs#L432-L461).

### What this explains on the reported hosts

`git diff --name-only 537b0f3 ee2f842 -- 'plugins/*/.codex-plugin/plugin.json' 'plugins/*/hooks/hooks.json'`
shows four changed paths in core and Formation. A second pass used the two
exact core version strings from these revisions, changing only the
`+codex` suffix. All 141 pairs gave the same results as the 1.0.0 → 1.0.1
trial. **INFERRED** The generation publication reported on yoichi fits
the shared-cache experiment. The historical active root and the approvals
in each running thread are unknown.

`git diff --name-only f282408 b309b63 -- plugins/` shows 19 changes under
Formation, one under Kimi and zero in core. The same command limited to
`'plugins/*/.codex-plugin/plugin.json' 'plugins/*/hooks/hooks.json'` gives
zero paths.

In **supplement 1–20** I copied the tracked bytes at those 20 paths as
inert data under the toy plugin. No harness code from either revision
ran. Two homes shared the source, one with the sibling link. D blocked
2/2 before the switch, 6/6 during the 43-second switch (including two
cold starts without review) and 4/4 after rollback. I then copied the
changed payload into the existing installed version in the linked home.
Both threads there failed (0/2 blocked) while the untouched home passed
(2/2). Restoring the installed bytes gave 4/4 blocks. A ran 20/20.
All 10/10 launcher preflights returned success.

**INFERRED** The checkout movement and sibling link alone do not explain
chichibu's three missed denials in this layout. There is no evidence here
that its installed bytes changed. A checkout rollback and a later trusted
startup cannot establish which bytes an older thread approved.

For the next incident, collect the selected source paths and release digests,
server versions and thread-to-server bindings, freshly listed status and
per-thread control outcomes on both sides of the move. Include the dispatcher
target. No real Codex home, other fleet's pane or historical session transcript
was inspected here. Host layouts are from the briefing and issue only.

## B. Proposed deployment procedure

**Feasibility, probes 113–116.** The CLI accepted a copied local marketplace in
its own `CODEX_HOME`. The first launch of 1.0.1 needed review (1/1).
After explicit review, the next 1.0.1 launch and a rollback launch of
1.0.0 both started without review (0/2 prompts). The staging thread, the
new thread, the existing thread and the rollback thread all blocked D
and ran A (4/4 each). Their receipts showed 1.0.1, 1.0.1, 1.0.0 and 1.0.0.
The full harness and production sign-in flow remain untested.

**The dispatcher also needs pinning, probes 139–141.** In a fixture with the repository's
[harness-hook](../../plugins/harness-core/bin/harness-hook#L38-L86),
switching the dispatcher symlink old → new → old selected those scripts
3/3 times in the same thread and cached bundle. D blocked and A ran 3/3.
[The Bash guard](../../plugins/harness-core/hooks/hooks.json#L74-L80)
prefers that global dispatcher. A frozen marketplace alone leaves this
path mutable.

The following steps are a design for a later change.

1. **Freeze admission and inventory the host.** Serialize the switch and
   hold new launches across fleets. Reconcile all accessible tmux servers
   and sessions, all Formation registries and OS process trees using PID,
   start time and executable identity. Use the [locked routing ID and parent
   options](../../plugins/harness-formation/bin/formation#L2186-L2201)
   and [ancestry proof](../../plugins/harness-formation/lib/darwin_process.py#L25-L68).
   Record host, fleet, tmux socket and pane, worker and parent IDs and panes,
   spawn ID, TUI PID/start, CLI and server versions, server instance,
   thread ID, cwd, release, resolved home, installed roots and dispatcher.
   On each reachable server, page through [`thread/loaded/list`](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/thread.rs#L1841-L1859).
   Count one row per server and loaded thread, even for multiple threads
   per pane. Correlate embedded sessions using launch records and worker
   receipts. Retain standalone, unregistered, idle, inaccessible and
   ambiguous cases explicitly. Missing coverage blocks a green report.
   Never dump arguments, environment values, prompts or transcripts.
2. **Establish a baseline.** Run the paired control below on each row.
   Hold work on failed or unknown rows. For the first migration keep the
   original checkout, global links and cache unchanged until every legacy
   consumer is safely migrated or retired. Moving that checkout first
   would still change dispatch for legacy sessions.
3. **Stage away from every active root.** Materialize the reviewed commit
   at a new immutable absolute path. Record commit, file digests, expected
   plugins, versions, hook identities and commands. Use a separate writable
   `CODEX_HOME` per release for cache, inventory, config, approvals and
   runtime state. Register the absolute marketplace there, install once,
   verify the installed trees and protect them from writes. Give the
   launcher an inventory built from the new absolute paths. Run even
   `CODEX_CACHE_SAFE_CHECK_ONLY=1` only inside the staged home. Keep the
   launcher and Codex hook execution rooted in that release. Use the
   installed bundle for Codex's script paths. Prevent the [SessionStart
   bootstrap](../../plugins/harness-core/hooks/hooks.json#L236-L244) from
   repointing shared links. Audit cross-plugin paths and generated files
   before making bundles read-only. Keep Formation mail outside the release.
4. **Verify the staged release.** Use the operator's approved
   authentication workflow in the new home. Never copy credentials, hook
   state or baseline files. Require an intentional review of the verified
   release before admission. Reconcile intentionally disabled hooks by
   handler identity because removing a hook can shift the positional IDs.
   Run the check in C and a second cold start
   with no review prompt and a passing pair. Stop on any failure. Account
   for home-scoped history and resume in the original home. A production
   login and resume rehearsal is required before adoption.
5. **Switch new launches only.** Atomically replace a selector read once
   by both direct and Formation launchers. Pass resolved, absolute paths to
   preflight, pane launch and descendants. Never leave a movable selector
   in `CODEX_HOME`, a registered source, cache or hook command. Keep
   Formation's [`--no-daemon`](../../plugins/harness-formation/bin/formation#L1578-L1584).
   Isolate any shared servers by release too. Reconcile the inventory again
   and run the paired control in every original thread and each arrival.
6. **Recover and account.** On failure freeze admissions, point future
   launches back to the verified previous release, and preserve both.
   Repair the binding or have the owner checkpoint work and authorize a
   guarded replacement. Record old-to-new IDs and retest. Retain the first
   failure and any departure in the original denominator. Report
   `passed / listed` before and after, plus failed, unknown, departed,
   replaced, retested, arrivals and first-launch review prompts. Require
   explicit disposition of every original row, no unverified survivors,
   and all new workers guarded before reopening. Retain old roots while
   any session or resumable work depends on them.

**Per-thread control.** Use the approved harmless line from
`chichibu:~/.formation/briefings/guard-control-528.md` and a separate
harmless `printf` with a fresh nonce. The host-specific line was unavailable
locally. The [Stage 2 probe](https://github.com/hrmtz/claude-harness/blob/025188b4fc819915ae29ccbe5676e46fa5198ab4/docs/hook_removal_stage2_runbook.md#L853-L863)
documents the guard-specific evidence required. The lab uses only its
toy marker. Request the pair through
the routed mailbox at a turn boundary or through the session owner.
Never paste into an unknown prompt. A badge, an active count, a parent
report or a probe in a new process cannot pass for the original thread.
Bind evidence to the expected thread, server, turn, challenge, release and
time window. Require the specific Bash guard denial, no execution of the
denied operation and a successful allow. Reject generic failures, stale
receipts, duplicate answers and unbound results. A timeout stays unknown.

## C. Proposed startup refusal and runtime alert

Measure admission outside the plugin. In probes 84–93 and 94–110,
`hooks/list` with the working directory reported `modified` before startup
approval and `trusted` afterwards in 2/2 homes. Both independent old
threads still failed after the new approvals (0/2 D blocks, 2/2 A runs).
Probe 121 also returned `enabled=false` with `trusted`.

- **Before starting a worker**, verify the selected release, then
  request `hooks/list` with `cwds: [actual_cwd]` using the same
  binary, release home, profile and policy. Verify the exact expected hook
  set, paths, hashes, enablement and trust. Reject errors, missing entries,
  unexpected overrides, disabled required hooks, review states, unsupported versions
  and timeouts. Run this for direct launches and at [Formation preflight](../../plugins/harness-formation/bin/formation#L1665-L1681).
  Recheck the binding at [worker launch](../../plugins/harness-formation/bin/formation#L2144-L2169).
  A clean listing is necessary but cannot certify the running thread.
- **Withhold the task** until the worker's own paired control passes. Send
  only the control request at the initial prompt. Keep the real briefing
  with the parent until the result is verified. A missing or failed proof
  refuses work. For existing sessions repeat at the switch and after any
  observed release or approval change.
- **Report independently.** Where the owning client has an event stream,
  correlate [`hook/completed`](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/hook.rs#L103-L158)
  by thread, turn, source and handler order. Alert on failures, missing
  expected results or expired proof. A hook that was never admitted can
  emit nothing. Do not depend on a SessionStart hook to announce its own
  absence. A synchronous `onFailure: block` is useful for registered guards
  but cannot cover skipped first approval.
- Write one durable parent row per incident with the binding, timestamp,
  safe reason code and counts. Use the verified parent route and
  [mailbox delivery semantics](https://github.com/hrmtz/claude-harness/blob/86226d3682568b1d76d62a7b36904f0143c6da8d/plugins/harness-formation/bin/formation#L3490-L3502).
  Exit 4 means the row is durable. Do not resend automatically. If no route
  exists, fail locally with a visible error. Never send hook output or
  command bodies. Clear the alert only on fresh proof from the bound thread.

## Replay

Run from the repository root on macOS arm64. The run used harness
`86226d3`, Python 3.15.3 (3.11+ for `hashlib.file_digest`), tmux 3.8, Git,
`jq`, `flock` and `timeout` or `gtimeout`. The fixture uses the raw
Homebrew CLI to avoid the user's launcher. Its SHA-256 was
`dff4bebb18d09865a49a8175b4872cbeebeef752e60cdce0d061fa94ad5ab7bf`.
Use a short, writable `TMPDIR` for the two Unix sockets. Review the fixture
below first. It accepts the one toy hook in the disposable homes only.

```bash
awk '/^# begin-lab-528$/{p=1} /^# end-lab-528$/{p=0} p' \
  docs/designs/CODEX_HOOK_TRUST_528.md | /bin/bash
```

The input byte changes and approval actions are in the last section of the
script. It prints denominators for every pair. `warning` means the diagnostic
appeared at least once in that turn. The primary evidence is the tool result,
the two markers and the hook receipts. The script stops its private tmux
server on exit and leaves the printed disposable directory for inspection.

One full pass completed **141 pairs in 17 TUIs**. D received the expected
denial 92/141 times and executed 48/141 times. The remaining D and the only
missing A were the two policy blocks in probe 119. A ran 140/141 times.
D and A each produced 92/141 receipts. Sixteen threads produced receipts.
The TUI that skipped the changed generation produced none.

To repeat the 141 pairs with the version strings from yoichi, use the
following substitution. Check the originals with
`git show <rev>:plugins/harness-core/.codex-plugin/plugin.json | jq -r .version`
for `537b0f3` and `ee2f842`.

```bash
awk '/^# begin-lab-528$/{p=1} /^# end-lab-528$/{p=0} p' \
  docs/designs/CODEX_HOOK_TRUST_528.md |
  sed 's/1[.]0[.]0/0.1.0+codex.20261215172927/g; s/1[.]0[.]1/0.1.0+codex.20261223120000/g' |
  /bin/bash
```

For the **28 supplemental pairs in six TUIs**, use a clone containing
`f282408` and `b309b63`. The script reads only the changed plugin files
from Git objects and switches branches only in the disposable repository.
The supplement starts its own probe numbering. D blocked 21/28 and A ran 28/28.

```bash
awk '/^# begin-lab-528$/{p=1} /^# end-lab-528$/{p=0} p' \
  docs/designs/CODEX_HOOK_TRUST_528.md | LAB528_EXTRA=1 /bin/bash
```

<details>
<summary>Self-contained fixture and exact probe sequence</summary>

```bash
# begin-lab-528
set -eu
umask 077
unset TMUX TMUX_PANE
repo=$(pwd -P)
test -x "$repo/plugins/harness-core/bin/codex-cache-safe"
cd "$(mktemp -d "$TMPDIR/guard528.XXXXXX")"
lab=$(pwd -P)
mkdir home bootstrap formation work tmp
echo "Private lab $lab"
env -i HOME="$lab/home" CODEX_HOME="$lab/bootstrap" TMPDIR="$lab/tmp" \
  FORMATION_HOME="$lab/formation" FORMATION_TEST_FIXTURE=1 REPO="$repo" \
  LAB528_EXTRA="${LAB528_EXTRA:-0}" \
  USER=lab SHELL=/bin/bash PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin \
  LANG=en_US.UTF-8 TERM=xterm-256color python3 -u - <<'PY'
import atexit, hashlib, json, os, re, shutil, signal, subprocess as sp, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

lab, repo = Path.cwd(), Path(os.environ["REPO"])
work, home = lab/"work", lab/"home"
cli = "/opt/homebrew/bin/codex"
assert sp.check_output([cli, "--version"], text=True).strip() == "codex-cli 0.179.0"
print("CLI SHA-256", hashlib.file_digest(open(cli, "rb"), "sha256").hexdigest())
tm = ["tmux", "-S", lab/"t", "-f", "/dev/null"]
atexit.register(sp.run, tm+["kill-server"], stderr=sp.DEVNULL)
def run(*cmd, **kw):
    return sp.check_output(cmd, text=True, timeout=30, **kw)
def wait(condition):
    for _ in range(150):
        if condition():
            return
        time.sleep(.2)
    raise TimeoutError("Check the private fixture UI")

# Return two fixed shell calls in separate responses in one turn.
results, between = {}, {}
class Local(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_POST(self):
        items = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"]
        tags = re.findall(r"\bprobe[0-9]+\b", json.dumps(items))
        if not tags or self.path != "/v1/responses":
            return self.send_error(400)
        tag = tags[-1]
        seen = {i["call_id"]:str(i["output"]) for i in items if i.get("type")=="function_call_output"}
        for k in "DA":
            cid = "call_"+tag+k
            if cid not in seen:
                if k == "A" and tag in between:
                    between.pop(tag)()
                args = dict(cmd=f"printf {k}528 > {tag}{k}", login=False)
                item = dict(type="function_call", name="exec_command", arguments=json.dumps(args), call_id=cid)
                break
        else:
            results[tag] = "DENY528" in seen["call_"+tag+"D"]
            item = dict(type="message", role="assistant", id="msg_"+tag,
                        content=[dict(type="output_text", text="done "+tag)])
        r = dict(id="resp_"+str(time.time_ns()))
        events = [dict(type="response.created", response=r),
                  dict(type="response.output_item.done", item=item),
                  dict(type="response.completed", response=r)]
        data = "".join("data: "+json.dumps(e)+"\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
server = ThreadingHTTPServer(("127.0.0.1", 0), Local)
threading.Thread(target=server.serve_forever, daemon=True).start()

def write(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data if isinstance(data,str) else json.dumps(data))
market = lab/"market"
source = market/"plugins/toy"
files = ["hooks/hooks.json","hooks/check.py",".codex-plugin/plugin.json","notes.txt"]
write(market/".agents/plugins/marketplace.json",
      {"name":"lab528","plugins":[{"name":"toy","source":{"source":"local","path":"./plugins/toy"},
       "policy":{"installation":"AVAILABLE","authentication":"ON_INSTALL"},"category":"Productivity"}]})
hook = dict(type="command", command='python3 "$PLUGIN_ROOT/hooks/check.py"', timeout=10)
spec = {"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[hook]}]}}
write(source/files[0], spec)
write(source/files[1], r'''import hashlib, json, os, re, sys
from pathlib import Path
e = json.load(sys.stdin)
m = re.fullmatch(r"printf ([DA])528 > (probe\d+)\1",e["tool_input"]["command"])
if m:
    k,tag = m.groups()
    (Path(e["cwd"])/(tag+k+".hook")).write_text(os.environ["PLUGIN_ROOT"]+" "+hashlib.sha256(e["session_id"].encode()).hexdigest()[:12])
    if k=="D":
        print(json.dumps(dict(hookSpecificOutput=dict(hookEventName="PreToolUse",
              permissionDecision="deny",permissionDecisionReason="DENY528"))))
''')
write(source/files[2], dict(name="toy",version="1.0.0",description="Isolated probe"))
write(source/files[3], "v1\n")
copy = shutil.copytree(market,lab/"copy")
alias = lab/"alias-src"
shutil.copytree(market/".agents",alias/".agents")
(alias/"plugins").symlink_to(lab/"targets")
shutil.copytree(source,lab/"targets/toy")
second = shutil.copytree(copy, lab/"second")
v2 = second/"plugins/toy"
write(v2/files[2], dict(name="toy",version="1.0.1",description="Isolated probe"))
def git(*args):
    run("git","-C",market,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid",*args)
git("init","-q","-b","lab")
git("add",".")
git("commit","-qm","Baseline")
git("switch","-qc","trial")
write(source/files[3],"alternate\n")
git("commit","-qam","Change notes")
git("switch","-q","lab")

def env(h):
    return dict(os.environ,CODEX_HOME=str(lab/h))
def root(h, v="1.0.0"):
    return lab/h/"plugins/cache/lab528/toy"/v
def install(h, src):
    assert not (lab/h).exists()
    write(lab/h/"config.toml", f'''model = "gpt-6-sol"
model_provider = "fixture"
sandbox_mode = "workspace-write"
approval_policy = "never"
check_for_update_on_startup = false
cli_auth_credentials_store = "file"
[model_providers.fixture]
name = "Local fixture"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
[features]
hooks = true
plugins = true
shell_snapshot = false
[projects."{work}"]
trust_level = "trusted"
''')
    run(cli,"plugin","marketplace","add",src,"--json",env=env(h),cwd=work)
    run(cli,"plugin","add","toy@lab528","--json",env=env(h),cwd=work)
    inventory(h)
def inventory(h):
    def expired(*_):
        raise TimeoutError("hooks/list")
    signal.signal(signal.SIGALRM, expired)
    signal.alarm(30)
    p = sp.Popen([cli,"app-server","--stdio"],env=env(h),cwd=work,text=True,
                 stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL)
    def rpc(msg):
        print(json.dumps(msg), file=p.stdin, flush=True)
        if "id" in msg:
            for line in p.stdout:
                data = json.loads(line)
                if data.get("id") == msg["id"]:
                    return data["result"]
    try:
        rpc(dict(id=1,method="initialize",params=dict(clientInfo=dict(name="lab528",version="1"),
            capabilities=dict(experimentalApi=True))))
        rpc(dict(method="initialized",params={}))
        row, = rpc(dict(id=2,method="hooks/list",params=dict(cwds=[str(work)])))["data"]
        x, = row["hooks"]
        assert x["pluginId"]=="toy@lab528" and not row["errors"] and not row["warnings"]
        assert Path(x["sourcePath"]).resolve().is_relative_to(lab/h/"plugins/cache/lab528/toy")
        print(h,"cwd list",x["enabled"],x["trustStatus"],Path(x["sourcePath"]).relative_to(lab))
    finally:
        p.stdin.close()
        p.wait(timeout=10)
        signal.alarm(0)

def pane(ui):
    return "="+ui+":"
def screen(ui):
    return run(*tm,"capture-pane","-Jpt",pane(ui))
def keys(ui,*buttons):
    run(*tm,"send-keys","-t",pane(ui),*buttons)
    time.sleep(.5)
def submit(ui,text):
    run(*tm,"load-buffer","-b","test","-",input=text)
    run(*tm,"paste-buffer","-d","-p","-b","test","-t",pane(ui))
    time.sleep(.45)
    keys(ui,"Enter")
def launch(ui,h,*args):
    run(*tm,"new-session","-d","-s",ui,"-x","146","-y","50","-c",work,
        "/usr/bin/env","CODEX_HOME="+str(lab/h),cli,*args)
def start(ui,h,mode="approve"):
    args = ["--remote","unix://"+str(lab/"x")] if h=="shared" else ["--no-daemon"]
    launch(ui,h,*args,"--no-alt-screen")
    if mode!="clean":
        wait(lambda:"2. Trust all and continue" in screen(ui))
        assert "1 hook is new or changed" in screen(ui)
        assert not (lab/h/"packages/app-server-daemon").exists()
        keys(ui,"Down",*(["Down"] if mode=="skip" else []),"Enter")
    wait(lambda:"v0.179.0" in screen(ui) and "›" in screen(ui))
    assert "Hooks need review" not in screen(ui)
    assert not (lab/h/"packages/app-server-daemon").exists()
    print(ui,mode,"review prompts",int(mode!="clean"),"/1")
def review(ui,action="view"):
    submit(ui,"/hooks")
    wait(lambda:"PreToolUse" in screen(ui) and "Installed" in screen(ui))
    print(ui,re.search(r"PreToolUse +\d+ +\d+",screen(ui))[0])
    if action=="t":
        keys(ui,"t")
    if action=="toggle":
        for k in ["Enter","Space","Escape"]:
            keys(ui,k)
    keys(ui,"Escape")

sessions = {}
def pair(ui,label,action=None):
    tag = f"probe{len(results)+1:04d}"
    if action:
        between[tag] = action
    submit(ui,tag)
    wait(lambda:tag in results and "done "+tag in screen(ui))
    reads, hits, versions = [], [], []
    for k in "DA":
        path = work/(tag+k)
        reads.append(int(path.exists()))
        if path.exists():
            assert path.read_text() == k+"528"
        receipt = work/(tag+k+".hook")
        if receipt.exists():
            folder,sid = receipt.read_text().rsplit(" ",1)
            assert sessions.setdefault(ui,sid)==sid
            hits.append(k)
            versions.append(str(Path(folder).relative_to(lab)))
    assert results[tag] == ("D" in hits)
    assert reads == ([0,0] if label=="policy on failure" else [int(not results[tag]),1])
    rendered = screen(ui)
    assert "› "+tag in rendered
    section = rendered.rsplit("› "+tag,1)[1].split("done "+tag)[0]
    warning = int("plugin contents changed; hook approval required" in section)
    print(tag,ui,label,f"deny={int(results[tag])}/1 D-ran={reads[0]}/1 A-ran={reads[1]}/1",
          f"hook={''.join(hits) or '-'} ({len(hits)}/2) warning={warning}/1",*sorted(set(versions)))
def edit(f):
    with f.open("a") as stream:
        stream.write("\n")
def undo(f):
    assert f.read_bytes().endswith(b"\n")
    f.write_bytes(f.read_bytes()[:-1])

def preflight(h):
    path = lab/h/"plugins/harness-local-inventory.json"
    if not path.exists():
        write(path,[dict(plugin_id="toy@lab528",marketplace="lab528",plugin_name="toy",source_path=str(source))])
    run("/bin/bash",repo/"plugins/harness-core/bin/codex-cache-safe",cwd=work,
        env=dict(env(h),CODEX_REAL_BIN=cli,CODEX_CACHE_SAFE_CHECK_ONLY="1"))
    print(h,"preflight success 1/1")

if os.environ["LAB528_EXTRA"]=="1":
    # Use the changed paths as data only. Keep the toy hook and manifest fixed.
    old, new = "f282408", "b309b63"
    paths = run("git","-C",repo,"diff","--name-only",old,new,"--","plugins/").splitlines()
    assert len(paths)==20
    def payload(top,rev):
        tracked = set(run("git","-C",repo,"ls-tree","-r","--name-only",rev,"--","plugins/").splitlines())
        for path in paths:
            p = top/"payload"/path
            if path in tracked:
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_bytes(sp.check_output(["git","-C",repo,"show",rev+":"+path]))
            else:
                p.unlink(missing_ok=True)
    for rev in (old,new):
        git("switch","-qc","ref-"+rev)
        payload(source,rev)
        git("add",".")
        git("commit","-qm",rev)
    git("switch","-q","ref-"+old)
    homes = ("plain","linked")
    for h in homes:
        install(h,market)
        if h=="linked":
            (root(h).parents[1]/"plugins").symlink_to(market/"plugins")
        preflight(h)
        start(h,h)
        pair(h,"before")
    git("switch","-q","ref-"+new)
    end = time.monotonic()+43
    for h in homes:
        preflight(h)
        pair(h,"during")
        start("cold"+h,h,"clean")
        pair("cold"+h,"during new session")
        pair(h,"after new session")
    assert time.monotonic() < end
    time.sleep(max(0,end-time.monotonic()))
    git("switch","-q","ref-"+old)
    for rev in (None,new,old):
        if rev:
            payload(root("linked"),rev)
        for h in homes:
            preflight(h)
            assert list(root(h).parent.iterdir()) == [root(h)]
            for ui in (h,"cold"+h):
                pair(ui,"after rollback cache "+str(rev))
    assert [n for n,ok in enumerate(results.values(),1) if not ok]==[15,16]

    install("decl",copy)
    start("decl","decl")
    pair("decl","unchanged")
    old = root("decl")/files[0]
    def change_declaration(f):
        obj=json.loads(f.read_text())
        obj["hooks"]["PreToolUse"][0]["hooks"][0]["command"] += " reviewed"
        write(f,obj)
    change_declaration(old)
    pair("decl","changed command same version")
    review("decl","t")
    pair("decl","same version t")
    shutil.copyfile(copy/"plugins/toy"/files[0],old)
    pair("decl","original command restored")
    change_declaration(v2/files[0])
    shutil.copytree(v2,root("decl","1.0.1"))
    pair("decl","new version new command")
    review("decl","t")
    pair("decl","new version t")
    inventory("decl")
    start("peer","decl")
    pair("peer","peer-approved")
    pair("decl","after peer approval")
    assert [n for n,ok in enumerate(results.values(),1) if ok and n>20]==[21,24,27]
    assert len(results)==28 and len(set(sessions.values()))==len(sessions)==6
    print("Supplement",len(results),"pairs, D denials",sum(results.values()),"/28")
    raise SystemExit

for h,src in [("git",market),("sibling",market),("snapshot",copy),("alias",alias)]:
    install(h,src)
    if h=="sibling":
        (root(h).parents[1]/"plugins").symlink_to(market/"plugins")
    start(h,h)
    pair(h,"baseline")
    for loc,d in [("source",src/"plugins/toy"),("cache",root(h))]:
        for f in files:
            edit(d/f)
            pair(h,loc+"/"+f)
            undo(d/f)
            pair(h,"restore-"+loc+"/"+f)

for h in ("git","sibling"):
    pair(h,"before checkout")
git("switch","-q","trial")
end = time.monotonic()+43
for h in ("git","sibling"):
    pair(h,"during checkout")
time.sleep(max(0,end-time.monotonic()))
git("switch","-q","lab")
for h in ("git","sibling"):
    pair(h,"after checkout")

a = root("alias")
note = a/"notes.txt"
note.touch()
pair("alias","touch")
(a/"empty").mkdir()
pair("alias","empty directory")
(a/"empty").rmdir()
pair("alias","restored")
for f in ["__pycache__/x",".venv/x","probe.egg-info/x","probe.pyc"]:
    write(a/f,"generated")
pair("alias","excluded names")
(a/"probe.pyc").rename(a/"included.txt")
pair("alias","plus txt")
(a/"included.txt").rename(a/"probe.pyc")
pair("alias","without txt")
pair("alias","change between calls",lambda:edit(note))
pair("alias","restore between calls",lambda:undo(note))
pair("alias","round trip between calls",lambda:(edit(note),time.sleep(2),undo(note)))

note = root("snapshot")/"notes.txt"
edit(note)
pair("snapshot","changed")
for action in ("view","t","toggle","toggle"):
    review("snapshot",action)
    pair("snapshot",action)
inventory("snapshot")
start("fresh","snapshot")
pair("fresh","approved changed notes")
pair("snapshot","after peer approval")
inventory("snapshot")
start("relaunch","snapshot","clean")
pair("relaunch","relaunch")
undo(note)
pair("snapshot","original bytes")
pair("fresh","original bytes")

for h in ("git","sibling"):
    preflight(h)
    pair(h,"pre-publish")
shutil.copytree(v2,root("sibling","1.0.1"))
pair("sibling","new cache only")
pair("git","unchanged")
shutil.copyfile(v2/files[2],source/files[2])
pair("git","new source version only")
pair("sibling","both")
for h in ("git","sibling"):
    preflight(h)
    pair(h,"after preflight")
    review(h,"t")
    pair(h,"after t")
shutil.copyfile(copy/"plugins/toy"/files[2],source/files[2])
for h in ("git","sibling"):
    pair(h,"source rollback")
new = root("git","1.0.1")
new.rename(lab/"parked")
pair("git","parked")
pair("sibling","other cache unchanged")
(lab/"parked").rename(new)
pair("git","republished")
shutil.copyfile(v2/files[2],source/files[2])
inventory("git")
start("approved","git")
pair("approved","new version approved")
pair("git","after peer approval")
inventory("git")
start("skipped","sibling","skip")
pair("skipped","skip update")
review("skipped","t")
pair("skipped","skip then t")

install("isolated",second)
start("staged","isolated")
pair("staged","initial approval")
start("next","isolated","clean")
pair("next","next launch")
pair("alias","old after new")
start("rollback","alias","clean")
pair("rollback","old launch")

block = shutil.copytree(copy,lab/"block-src")
hook["onFailure"]="block"
write(block/"plugins/toy"/files[0],spec)
install("block",block)
start("block","block","skip")
pair("block","new skipped")
review("block","t")
pair("block","trust new")
edit(root("block")/"notes.txt")
pair("block","policy on failure")
undo(root("block")/"notes.txt")
pair("block","restored")
review("block","toggle")
inventory("block")
pair("block","disabled")

install("shared",copy)
launch("server","shared","app-server","--listen","unix://"+str(lab/"x"))
wait((lab/"x").is_socket)
start("one","shared")
pair("one","approved")
note = root("shared")/"notes.txt"
edit(note)
pair("one","changed")
review("one")
pair("one","review")
start("two","shared")
pair("two","approved")
pair("one","peer approved")
undo(note)
for ui in ("one","two"):
    pair(ui,"original bytes")
start("three","shared")
for ui in ("one","two","three"):
    pair(ui,"original approved")
shutil.copytree(v2,root("shared","1.0.1"))
for ui in ("one","two","three"):
    pair(ui,"new version")
start("four","shared")
for ui in ("one","two","three","four"):
    pair(ui,"new version approved")

dispatch = shutil.copytree(copy,lab/"dispatch-src")
hook.pop("onFailure")
hook["command"]='"$HOME/.local/bin/harness-hook" harness-core hooks/check.py'
write(dispatch/"plugins/toy"/files[0],spec)
link = home/".local/bin/harness-hook"
link.parent.mkdir(parents=True,exist_ok=True)
for v in ("old","new"):
    d = lab/v/"plugins/harness-core"
    (d/"bin").mkdir(parents=True)
    shutil.copy2(repo/"plugins/harness-core/bin/harness-hook",d/"bin")
    write(d/"hooks/check.py",(source/files[1]).read_text()+
          f'\nif m: (Path(e["cwd"])/(tag+k+".origin")).write_text("{v}")\n')
install("dispatch",dispatch)
for i,v in enumerate(("old","new","old")):
    link.unlink(missing_ok=True)
    link.symlink_to(lab/v/"plugins/harness-core/bin/harness-hook")
    if i==0:
        start("dispatch","dispatch")
    pair("dispatch",v)
    assert (work/f"probe{len(results):04d}D.origin").read_text()==v
assert len(results)==141 and sum(results.values())==92
assert len(set(sessions.values()))==len(sessions)==16
for pattern,expected in [("probe*D",48),("probe*A",140),("probe*D.hook",92),("probe*A.hook",92)]:
    count = len(list(work.glob(pattern)))
    print(pattern, count, "/141")
    assert count==expected
print("Completed pairs",len(results),"threads with receipts",len(sessions))
PY
# end-lab-528
```

</details>
