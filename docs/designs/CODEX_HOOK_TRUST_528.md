# Codex hook trust during a harness deploy (#528)

> **Status:** partly implemented. The startup gate (`plugins/harness-formation/lib/codex_gate.py`) and the
> Step 1 deployer (`scripts/codex_deploy.py`) exist. The Step 2 immutable releases and the runtime supervisor do not.

**Measured on Codex 0.179.0.** The hook runner checks the selected installed
bundle on each invocation. The guard denied the marker after 16/16 source
edits, 0/16 identical edits in the cache and 16/16 cache restores. Adding
a newer version to the same cache also broke running threads. The
43-second checkout change alone did not reproduce chichibu's failure.

**Decision.** Build the [startup gate](#c-proposed-startup-refusal-and-runtime-alert)
first. Withhold work until the guard passes in the worker that will do it.
For a [shared-cache deploy](#step-1-pause-publish-and-repair), pause all
fleets on the host, publish once and prove every surviving thread again
before resuming. After at least two measured host deployments, review
the cost before moving to [immutable releases](#step-2-select-an-immutable-release-at-launch).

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
using that version. The tested launcher [published missing directories](https://github.com/hrmtz/claude-harness/blob/86226d3682568b1d76d62a7b36904f0143c6da8d/plugins/harness-core/bin/codex-cache-safe#L26-L39)
and [checked version convergence](https://github.com/hrmtz/claude-harness/blob/86226d3682568b1d76d62a7b36904f0143c6da8d/plugins/harness-core/bin/codex-cache-safe#L285-L306).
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

**Source-read, [Codex 0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0).**
The four items below describe the implementation. The probe results above
give the limits of what was measured.

1. **Choose a root.** The [store](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/plugin-materialization/src/store.rs#L113-L120)
   builds `marketplace/plugin/version`. The [selector](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core-plugin-common/src/installed.rs#L45-L72)
   prefers a directory named `local` and otherwise chooses the greatest
   valid version under its comparator. A [cached plugin load](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core-plugins/src/manager.rs#L749-L791)
   checks the installed root again. [Turn activation](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core/src/session/plugin_selection.rs#L10-L31)
   requests a [refresh of the hook set](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core/src/session/mod.rs#L2778-L2804)
   when selected sources or warnings differ. The refresh returns early
   for `SessionIsolation::Explicit`.
2. **Check the selected bundle on each call.** The [command runner](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/command_runner.rs#L224-L255)
   [verifies trust](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/plugin_trust.rs#L27-L68)
   before launching the command. The [fingerprint](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/plugin_fingerprint.rs#L27-L90)
   covers sorted relative paths, entry kinds, file lengths and bytes.
   The basename exclusions are `__pycache__`, `.venv`, `*.pyc` and
   `*.egg-info`. **`.pytest_cache` is included.** Its directory alone
   counts, along with any non-excluded contents. A symlink *inside*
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

Times below are JST on 2026-12-23. The host observations come from the
lead and [#528](https://github.com/hrmtz/claude-harness/issues/528).
I did not inspect a live Codex home, pane or transcript.

#### Yoichi

[The 17:02 report](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7984910260)
records a move from `537b0f3` to `ee2f842`, then a spawn publishing
Formation into the cache. The new TUI asked for review. Trusting in that
session restored the displayed counts (1/1). The six older panes had no
reported warnings in the sample. Their guard coverage was unmeasured.

`git diff --name-only 537b0f3 ee2f842 -- 'plugins/*/.codex-plugin/plugin.json' 'plugins/*/hooks/hooks.json'`
shows four changed paths in core and Formation. A second pass used the two
exact core versions, changing only the `+codex` suffix. All 141 pairs gave
the same results as the 1.0.0 → 1.0.1 trial. **INFERRED** The publication
fits the shared-cache experiment. The historical active roots and thread
approvals are unknown.

#### Chichibu

**Observed on the host by the lead at 19:45** ([correction](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7989424059)).

- Both installed bundles were copies with their own inodes. Only the
  sibling `cache/claude-harness/plugins` linked into the checkout. Core
  `0.1.0+codex.20261223120000` had a directory mtime of 00:28. Formation
  `0.2.0+codex.20261223120000` had 14:53:52. No file in either had an
  mtime after 14:54. Against `git archive f282408`, the only differences
  were two `.pytest_cache` directories in core and one in Formation.
  Against `b309b63`, Formation differed in 20 entries.
- The checkout reflog showed moves at 06:22, 06:51, 09:51, 10:09
  (`537b0f3`), 13:41 (`8249bc0`), 14:53:52 (`8756249`), 15:24
  (`0d06eae`), 15:29, 15:30 and 16:21 (`f282408`). The move to
  `b309b63` at 18:14:10 was reverted at 18:14:53. The lead found no
  installed change or new generation attributable to those 43 seconds.
- Five affected workers had started between December 22 and 10:50 on
  December 23. A core Bash guard denial was identified at 14:21 in one.
  [Other denials](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7989455725),
  including one at 17:25 in another worker, have no identified handler.
  The [18:20–18:21 control](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7987105387)
  ran unblocked in 3/3 tested workers. A fresh TUI at 18:24 showed all
  hooks active without review.
- Before [recovery at 18:31–18:40](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7987621740),
  5/5 workers showed 31 hooks needing review. Each had 3/17 PreToolUse,
  7/11 PostToolUse, 3/10 SessionStart and 4/5 UserPromptSubmit active.
  In-session `/hooks` and re-approval restored those counts to full and
  produced the expected guard denial in 5/5, without a restart. The lead
  reported that rails was still on a July generation.

**Repository checks.** At both ends of the 43-second move, the raw
PreToolUse handler counts are core 14 (including the Bash guard), rails 3,
Formation 0 and magi 0. The 14 inactive slots match all of core. The
four reported deficits total 26. Even if all required review, they
explain at most 26/31. **INFERRED** The three surviving slots fit rails.
The repository counts cannot establish the actual installed rails
version, identify every reviewed handler or prove that both bundles
changed. The [checks below](#check-the-host-interpretation)
count handlers, including multiple handlers in a matcher group.

`git diff --name-only f282408 b309b63 -- plugins/` shows 19 changes under
Formation, one under Kimi and zero in core. Restricting the diff to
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

#### What could date the loss

**Measured locally on macOS.** The tested launcher [copied with `cp -a` and
then renamed](https://github.com/hrmtz/claude-harness/blob/86226d3682568b1d76d62a7b36904f0143c6da8d/plugins/harness-core/bin/codex-cache-safe#L26-L39).
I reproduced the fast-forward from `8249bc0` to `8756249` with both
plugins in a disposable Git repository. All four plugin trees matched
their original Git object IDs. Starting from the same old directory time,
core retained that time (1/1) and Formation advanced (1/1). Both newly
published copies kept their respective times (2/2). Adding a file and
republishing under the same version returned success but left the file
out (2/2). See the [timestamp control](#check-the-host-interpretation)
and [#521](https://github.com/hrmtz/claude-harness/issues/521).

The pull to `8756249` changed both versions versus `8249bc0`. All four
changed core paths were below subdirectories. Formation also changed two
top-level README files. Both plugin trees at `8756249` match `f282408`.

**INFERRED.** A checkout could retain a 00:28 core directory mtime and give
Formation a 14:53:52 mtime. A later publication could preserve both.
A worker could deny through its previously approved core at 14:21 and
select a different core at its first turn after that publication.
Test residue fits a working-tree copy. Its presence cannot date a mismatch.

**INFERRED.** A change in the Formation selection can prompt a
refresh of the hook set. Each plugin still has its own approval comparison.
A Formation-only publication does not by itself explain failure of an
unchanged, still-approved core. Check for a different selected core,
same-version content drift including generated files, or changed approval
state during reload. A dispatcher move can change what runs without
changing bundle trust (139–141). A peer's listing or approval alone is
weak evidence for what an independent server loaded (89–93, 109–110).

**INFERRED.** The 14:53:52 pull is a candidate trigger. Neither mtime proves
publication time. If all five lost the guard then, the first and last
repairs imply about 3 h 38 min to 3 h 46 min of exposure. The [earlier
43-second attribution](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7987105387)
was an inference the lead withdrew. The unidentified 17:25 denial cannot
bound the loss of the Bash guard. The actual onset per worker remains open.

**Open host/lab discrepancy.** Both hosts exposed reviewable entries.
A real trust write can reload the server. In probes 84–88 the thread
still showed the hook as active and `t` skipped it. In supplement 25–26
even zero active plus `t` failed to restore denial. Probe 118 recovered
a first-use skip. Opening `/hooks` is no guarantee of a fresh bundle scan
or a repair. We have not reproduced the hosts' multi-plugin review state.

**Open under [#528](https://github.com/hrmtz/claude-harness/issues/528).**
Have host owners verify the sibling link and actual selected roots on
yoichi (reported absent) and laddie (unknown). Next, stage two plugins,
hold core fixed while publishing Formation from a second spawn, then
publish core too. Compare selected paths, per-plugin digests, approval
changes, dispatcher target, CLI/server versions and paired controls in
the same threads before and after each step. Record actual publication
times independently of filesystem mtimes.

## B. Deployment in two steps

The first step accepts a planned interruption and possible loss of trust.
The second keeps existing sessions on their original release. Both use
the same inventory, controls and independent monitoring in C. These are
proposed procedures. No deploy or fleet-wide check ran in this study.

### Shared requirements

**Inventory.** The host deploy owner closes admission across all fleets,
including direct launches. Reconcile every tmux server, Formation registry
and OS process tree. Use [locked routing and parent IDs](../../plugins/harness-formation/bin/formation#L2186-L2201)
and [process ancestry](../../plugins/harness-formation/lib/darwin_process.py#L25-L68).
Record host, fleet, socket, pane, worker and parent IDs and panes, spawn ID,
TUI PID and start time, executable, CLI and server versions, server instance,
thread ID, cwd, release, resolved home, installed roots and dispatcher.
Stop on CLI/server skew, unknown versions or incomplete coverage. Never
dump arguments, environment values, prompts or transcripts.

- For a reachable shared server, page through [`thread/loaded/list`](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/thread.rs#L1841-L1859).
  Count one row per server instance and loaded thread, including multiple
  threads per pane. Deduplicate multiple clients attached to one thread.
- [Formation's `--no-daemon` TUIs](../../plugins/harness-formation/bin/formation#L1578-L1584)
  embed the server. External enumeration reaches none of them. Match each
  launch record to the live PID/start and pane ancestry. Require its owner
  to account for every loaded thread and bind a fresh response from each
  to that process. An unbound process, unknown thread count, missing parent
  or ambiguous match stays on the list as unknown. Include idle sessions,
  standalone clients with their owner and inaccessible fleets. An owner
  who cannot pause a session postpones the move on that host.

**Reach a turn boundary.** Ask each parent by mailbox to have the worker
leave its inbox loop, finish the current turn and confirm a pause. Get
the parent's explicit agreement before any typed input. For an ordinary
pane, the human owner operates the UI and types the wake line. For a
worker spawned with `--exclusive-input`, use the [exclusive-input
rail](../../plugins/harness-formation/agents/pane-messaging-rail.md#L30-L54)
after agreement. A typed pull nudge via `formation msg --inject` can wake
it after approval. Send only a probe ID, binding and nonce. Resolve the
fixed command locally. Putting the deny pattern in the sender's shell
command can itself trip the guard. Never infer an empty prompt from
idle time or screen contents. A badge or nudge is not
proof of a turn. If Bash cannot read the mailbox, use the owner and
native UI. No safe route means no move or resumption.

**Per-thread proof.** Use the [kit's `prompt(nonce)`](../../plugins/harness-formation/lib/codex_gate.py) with a fresh nonce for both calls in one turn.

- Require the [Bash guard](../../plugins/harness-core/hooks/bash_command_guard.sh#L1536) to deny the generated `pgrep` call
  before execution. An empty result, model refusal or generic tool failure fails.
- Allow `printf '%s' '<nonce>'` with the supplied nonce. Require success
  and an exact match. A policy that blocks both commands fails this test.

The supervisor records the two tool outcomes against the inventory row,
turn, release, challenge and deadline. For an embedded TUI use a bound
worker receipt and owner verification of both tool results until a client
can attest them directly. Retain only outcome codes and binding metadata.
Reject a bare success report, a fresh-process substitute, a stale or duplicate
receipt, a hook failure or missing evidence. The lab used a toy marker pair.

**Account for everyone.** Report `passed / listed` before and after with
the original denominator. Keep first failures, unknowns, departures,
replacements and retests visible. Link old and new IDs. Count arrivals
and new-session review prompts separately. Reconcile again before reopening.
The deploy owner needs an explicit disposition for every original row, a
fresh pass for every survivor and arrival, and no unanswered inventory gap.

### Step 1. Pause, publish and repair

1. **Build the startup gate in C first.** Prove that a new worker cannot
   receive the briefing before a passing pair. Start the independent
   checks on all legacy workers before the baseline.
2. **Prepare a clean release.** Materialize the reviewed commit from
   `git archive` in a new staging directory. Reject test residue, extra
   files and differences from the reviewed manifest. Record the complete
   tree digest by marketplace, plugin and version. Compare with the release
   ledger and every existing destination. Reject different bytes under
   the same version, including a mismatch between hosts. Mint a fresh
   version and review it. Never overwrite an existing generation or copy
   a working tree. Serialize all publishers, including spawn preflights.
3. **Hold work before the move.** Inventory and baseline every row. Repair
   or defer on any failure. Announce the release and window to all parents.
   Obtain a confirmed pause for every row and stop background work that
   could act during the gap. Keep new starts and ordinary tasks closed.
   Only controlled staging, approval and proof may proceed.
4. **Switch under the host lock.** The deploy owner moves the checkout
   and publishes the staged bundles once. Verify selected paths, bytes and
   dispatcher, invalidate old proofs and reconcile arrivals. Review only
   the verified changes. Check a second cold start for zero prompts and
   a passing pair before admitting new work.
5. **Repair and prove each original thread.** At the agreed boundary open
   `/hooks`, review and trust the expected changes in that session, then
   wake it and run the pair. Even an all-active display needs a fresh pair.
   On failure stay paused. Repair the binding or have the owner authorize
   a checkpoint and guarded replacement. Report the counts above. Only
   the deploy owner can reopen or order rollback. A checkout rollback alone
   leaves the new cache selectable. Require a verified previous environment
   or keep work stopped and replace affected sessions. Retest every row.

**Safety limit.** Announcing the move and letting tasks continue until
repair leaves a fail-open window. Periodic checks bound detection delay
but cannot prevent a tool call in that window. Step 1 requires an enforceable
pause. If a host needs uninterrupted work, defer its move until Step 2
can keep the active roots pinned.

### Step 2. Select an immutable release at launch

Begin after at least two real Step 1 deployments and a review of their
pause times, repair and replacement counts, missed checks and operator
effort. Rehearse production sign-in, rollback and resume before adoption.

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

1. **Protect legacy consumers.** Baseline all rows. Keep every legacy
   checkout, cache generation and global dispatcher target fixed until
   its last consumer migrates or retires. Enforce read-only trees with
   host permissions or read-only mounts outside worker control. Reserve
   selector writes for the deploy owner. Route pulls, tests and builds
   to separate worktrees. A cooperative lock alone cannot constrain a
   manual pull. If protection is unavailable, wait for consumers to drain.
2. **Stage independently.** Use immutable absolute paths for the marketplace,
   launcher and installed bundles. Give each release a writable `CODEX_HOME`
   for config, approvals, inventory, history and runtime state. Register
   the market there, install from the clean archive, verify the trees and
   protect them from writes. Build the inventory from the resolved paths.
   The legacy launcher can publish even with `CODEX_CACHE_SAFE_CHECK_ONLY=1`.
   The [current launcher](../codex_plugins.md#update) separates checks from publication.
3. **Change Codex hook declarations.** Resolve each script from the
   installed `PLUGIN_ROOT` or a verified release-local dispatcher, removing
   the global `${HOME}/.local/bin/harness-hook` lookup from Codex commands.
   Keep the ordinary OS home. Disable shared link changes by the [Codex
   SessionStart bootstrap](https://github.com/hrmtz/claude-harness/blob/86226d3682568b1d76d62a7b36904f0143c6da8d/plugins/harness-core/hooks/hooks.json#L236-L244).
   Audit cross-plugin references and generated files. Keep Formation mail
   outside the release. Use fresh versions and review these declarations.
4. **Verify the staged home.** Use the operator's approved sign-in workflow.
   Never copy credentials, hook approvals or baseline files. Review the
   verified release and reconcile intentional disables by handler because
   positional IDs can shift. Require C and a second cold launch without
   review and with a passing pair.
5. **Switch new launches only.** Atomically replace a selector read once
   by both direct and Formation launchers. Pass resolved absolute paths
   to preflight, pane launch and descendants. Keep `--no-daemon` and
   isolate any shared servers by release. Repeat the inventory and paired
   checks on original threads and arrivals.
6. **Rollback.** The deploy owner freezes admission and switches future
   launches to the previous verified release on failure. Preserve both
   homes. Approvals and history written to the newer one stay there.
   Resume work in the home that owns it after fresh proof. Retain each
   release while running or resumable work depends on it. Apply the same
   accounting and recovery rules as in Step 1.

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
- **Withhold the task** until the worker's own paired control passes.
  The initial prompt contains only the proof request. The parent holds
  the briefing and its path. Failure, a review prompt or a missing result
  keeps the worker out of service. After any review, recheck the binding
  and require a fresh pair.

### Running workers, including embedded servers

**External checks are mandatory.** A host supervisor outside Codex and
the plugin owns a deadline for every inventory row. Start it at admission
or before baselining a legacy session. Keep it running for the worker's
lifetime, including the whole migration and rollback. These proposed
limits need validation on the hosts.

1. **Within four minutes of each pass**, send a new paired challenge
   through the parent or owner using the turn-boundary procedure in B.
   Each challenge expires after **60 seconds**. The previous proof expires
   after **five minutes** even if no request was sent. Check immediately
   at a switch, on detection of a binding or approval change and before
   resuming any paused session. A missing turn, unavailable UI, failed
   nudge, busy worker or absent stream never extends a deadline. During
   a planned pause, expire the proof and flag overdue rows as usual.
2. **On failure or expiry**, mark the row failed or unknown, hold new
   tasks and demand a pause from the owner. Send the parent an incident
   immediately. A missing pause confirmation stops the host deployment.
   The supervisor can do this even if the worker cannot run a shell
   command. A fresh proof in another process cannot clear the incident.
3. **Watch the checker.** The supervisor publishes a heartbeat every
   **30 seconds** with the inventory revision, covered count and last
   completed sweep. An independent parent-side process tracks the expected
   rows and their proof deadlines. After **90 seconds** without a heartbeat,
   or on lost coverage or an overdue check despite a live heartbeat, it
   holds admission and raises the incident itself. Require a current
   acknowledgment from that process to admit work. Surface loss of either
   side to the host operator independently of the worker's terminal.

**Immediate protection where available.** Propose synchronous
`onFailure: block` on the registered Bash guard in a freshly versioned
release. The [current guard declaration](../../plugins/harness-core/hooks/hooks.json#L74-L80)
lacks it. Probe 119 blocked both calls on a registered mismatch. Probes
117 and 121 let both run after an initial skip or disable. A handler that
[never gets registered](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/hooks/src/engine/discovery.rs#L998-L1014)
cannot enforce its own policy. Treat the hosts' review-needed
state as unverified until tested. Where a client owns an event stream,
correlate [`hook/completed`](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server-protocol/src/protocol/v2/hook.rs#L103-L158)
by thread, turn, source and handler order for an earlier alarm. The
external checks require neither this stream nor a working SessionStart.

**Delivery.** Write one durable row per incident to the verified parent
with binding, timestamp, reason code and counts. Under [Formation delivery
semantics](https://github.com/hrmtz/claude-harness/blob/86226d3682568b1d76d62a7b36904f0143c6da8d/plugins/harness-formation/bin/formation#L3490-L3502),
exit 4 means the row is durable. Do not automatically resend it. For a
missing route or failed write, persist a visible local incident, block
admission and escalate to the host operator. Never send hook output or
command bodies. Clear only with current checker health, restored coverage
and fresh per-thread proof or documented retirement.

**Acceptance tests for implementation.** Repeat the single-trial cases
before rollout. Include a healthy embedded worker, an unapproved first
launch, disabled-but-trusted guard, registered mismatch, silent loss
without an event, hung worker, dead checker, broken parent route and
duplicated receipt. Require the healthy control to receive work and each
failure to withhold work or produce a timed incident. Check the parent
row, deadline and denominator in every case.

## Replay

Run from the repository root on macOS arm64. The run used harness
`86226d3`, Python 3.15.3 (3.11+ for `hashlib.file_digest`), tmux 3.8, Git,
`jq`, `flock` and `timeout` or `gtimeout`. The fixture uses the raw
Homebrew CLI to avoid the user's launcher. Its SHA-256 was
`dff4bebb18d09865a49a8175b4872cbeebeef752e60cdce0d061fa94ad5ab7bf`.
Use a short, writable `TMPDIR` for the two Unix sockets. Review the fixture
below first. It accepts the one toy hook in the disposable homes only.
The replay extracts the historical launcher from commit `86226d3` because
the current launcher refuses the missing generations in this experiment.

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
cd "$(mktemp -d "$TMPDIR/guard528.XXXXXX")"
lab=$(pwd -P)
mkdir home bootstrap formation work tmp
git -C "$repo" archive 86226d3682568b1d76d62a7b36904f0143c6da8d \
  plugins/harness-core/bin/codex-cache-safe plugins/harness-core/lib/codex_local_inventory.sh | tar -xf -
test -x "$lab/plugins/harness-core/bin/codex-cache-safe"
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
    run("/bin/bash",lab/"plugins/harness-core/bin/codex-cache-safe",cwd=work,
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

### Check the host interpretation

The first check needs the indicated Git objects. Each revision should
give 14, 3, 0 and 0 PreToolUse handlers. The first diff shows the nesting
of the paths. The last diff must be empty.

```bash
set -eo pipefail
for rev in f282408 b309b63; do
  for p in harness-core harness-rails harness-formation harness-magi-codex; do
    git show "$rev:plugins/$p/hooks/hooks.json" |
      jq -r --arg id "$rev $p" '[$id, ([.hooks.PreToolUse[]?.hooks[]] | length)] | @tsv'
  done
done
git diff --name-status 8249bc0 8756249 -- plugins/harness-core plugins/harness-formation
git diff --exit-code 8756249 f282408 -- plugins/harness-core plugins/harness-formation
```

The macOS timestamp control rebuilds the two revisions in a disposable
repository, verifies their plugin trees, sets both directory mtimes to
a deliberately old value, then fast-forwards and runs the historical
publication function. The replica stays in `TMPDIR`. No Codex process
starts.

```bash
set -eu
umask 077
repo=$(pwd -P)
lab=$(mktemp -d "$TMPDIR/time528.XXXXXX")
cd "$lab"
mkdir home codex formation
env -i HOME="$PWD/home" CODEX_HOME="$PWD/codex" FORMATION_HOME="$PWD/formation" \
  FORMATION_TEST_FIXTURE=1 PATH="$PATH" TZ=Asia/Tokyo REPO="$repo" /bin/bash -eu <<'TEST'
set -o pipefail
git -C "$REPO" show 8756249:plugins/harness-core/bin/codex-cache-safe |
  sed -n '/^publish_generation() {/,/^}/p' > publish.bash
source ./publish.bash
git init -q -b updated replica
cd replica
for rev in 8249bc0 8756249; do
  git -C "$REPO" archive "$rev" plugins/harness-core plugins/harness-formation | tar -xf -
  git add plugins
  git -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm "$rev"
  for p in plugins/harness-core plugins/harness-formation; do
    test "$(git rev-parse "HEAD:$p")" = "$(git -C "$REPO" rev-parse "$rev:$p")"
  done
done
git switch -qc original HEAD^
touch -t 200101010028.00 plugins/harness-{core,formation}
old=$(stat -f %m plugins/harness-core)
git merge -q --ff-only updated
test "$(stat -f %m plugins/harness-core)" = "$old"
test "$(stat -f %m plugins/harness-formation)" -gt "$old"
for name in harness-core harness-formation; do
  src=plugins/$name
  v=$(jq -r .version "$src/.codex-plugin/plugin.json")
  dst="$CODEX_HOME/plugins/cache/mock/$name"
  test ! -e "$dst/$v"
  publish_generation "$src" "$dst" "$v"
  test "$(stat -f %m "$dst/$v")" = "$(stat -f %m "$src")"
  diff -qr "$src" "$dst/$v"
  touch "$src/changed"
  publish_generation "$src" "$dst" "$v"
  test ! -e "$dst/$v/changed"
  echo "$name preserved mtime 1/1, same version skipped 1/1"
done
TEST
```
