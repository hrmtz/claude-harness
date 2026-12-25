# Harness lightening plan

Date: 2026-12-22. Base: dev `93ad3e1`. Author: fable-lighten (planning worker on yoichi).
Status: plan, revision 6. Merged: Stage 1 option 2 (#494), part of Stage 4
(#483), the harness-craft removal of Stage 5 (#504), Stage 6 (#503). Stage 2:
five hooks unregistered (#518, #648), removal on the hosts open (#497).
Stage 3: open (#508).

Revision 2 answers the cross-family review of `f5b1e1d` (verdict BLOCK, nine
findings). The main changes:
the sync tool is repaired before any hook is unregistered; no guard that can
deny is moved out of the global set; the two credential scrubbers are not
merged; nothing with a live import or a pinned hash is deleted; the fallback
hook copies stay; and the numbers are the reviewer's chichibu measurements.

Revision 3 answers the second review of `93d47f6` (verdict REVISE; stages 0
and 1 cleared to start). Deployment and rollback now cover every CLI, not only
Claude; the cross-CLI overlay and the tests move with each removed hook; the
per-tool-call stage is dropped because both of its items fail; and the Kimi
chassis and `magi-battle` leave the deletion list.

Revision 4 answers the third review of `e40ecb9` (verdict REVISE; no proposal
left that removes a protective hook). Time is now judged by paired old/new
runs, not by an absolute figure; stage 1 names the existing test that the
migration inverts; the sync test gets its own fixture hook; the formation
skill keeps a command index; and `experiments/` is not counted as a saving.

Revision 5 answers the fourth review of `1d97cce` (verdict REVISE). Stage 1
identifies a registration by event, matcher and command with its count; the
deployment record is saved and restored with the settings; and the `grep`
target is stated for a named sample.

Revision 6 (2026-12-23) records that Stage 1 took option 2 after
[PR #482](https://github.com/hrmtz/claude-harness/pull/482) was closed
unmerged. The sync tool is not repaired to remove what a manifest removes.
It now leaves untouched every entry not identical to one it writes
([#496](https://github.com/hrmtz/claude-harness/issues/496)), and a dropped
hook is removed by hand. Earlier revisions' references to a repaired sync are
superseded by that.

## 1. Summary

On chichibu one successful Bash tool call starts 19 harness hooks, which
consume 566 process IDs. Those counts repeat exactly between runs. Time does
not: with nothing changed, the summed process time of the 19 hooks measured
1,529, 2,034, 2,104 and 2,777 ms in four runs at load 32–48, and the session
waited 580–658 ms (hooks of one event run in parallel). One hook,
`bash_command_guard.sh`, took between 386 and 1,027 ms and runs `grep` 88
times, so it sets the wait almost alone.

The plan, in order:

1. Make `sync_hooks_to_live.py` touch only entries identical to one it
   writes ([#496](https://github.com/hrmtz/claude-harness/issues/496)), and remove a hook a manifest dropped from the live
   settings by hand (Stage 1, option 2).
2. Unregister advisory hooks that only inject a hint.
3. Make `bash_command_guard.sh` test its patterns in one pass.
4. Trim always-injected text.
5. Delete code that nothing runs or imports.
6. Remove two `dirname` forks per hook from the dispatcher.

Merging hooks into one process is not planned (section 3, "Held").

Recommended execution: stages 0 to 3, then measure load on chichibu again and
decide the rest from that figure. Stage 4 is independent of runtime.

Targets on chichibu. Counts are compared directly. Time is compared only as
the difference between old and new code run alternately in the same period,
because the unchanged baseline alone spans 1,529–2,777 ms:

| Metric per Bash call | Baseline | Target |
|---|---|---|
| Process IDs consumed | 566 | ≤ 380 |
| `grep` calls in `bash_command_guard.sh`, for the baseline sample command | 88 | ≤ 5 |
| Summed process time and parallel wait | 1,529–2,777 ms; 580–658 ms | paired median difference below zero by more than the spread of the paired runs |
| Global `CLAUDE.md` | 30,835 bytes | ≤ 20,000 bytes |

## 2. Baseline

### 2.1 How it was measured

- **Inventory.** The four plugin manifests register 51 hook commands. The live
  settings add two external ones (`qwen4-auto --hook`, `session_end_ingest.sh`).
  A successful Bash call matches 10 PreToolUse and 9 PostToolUse hooks.
- **Time.** Each hook was run 7 times with a sample payload; the figure is the
  median of runs 2–7. `HOME` was an empty scratch directory, so no live
  mailbox, memory or settings were touched. The reviewer repeated this on
  chichibu through the symlinked dispatcher with a sample transcript, twice.
- **Three separate quantities.** *Summed time* adds every hook's time and
  reflects load. *Parallel wait* is a simulated wait for the slowest hook of
  each event and reflects what the session feels. *Process IDs* is the real
  count consumed in an isolated run, including the hook bodies. A fourth,
  narrower count logs calls to 50 common commands through `PATH` shims.
- **Tokens.** First-response `usage` in the transcripts on yoichi. Token
  figures for text are estimates (ASCII characters ÷ 4 plus one per non-ASCII
  character).

Limits: the scratch `HOME` makes each hook take its "nothing to do" path, so
times are lower bounds. Claude Code itself and the live logs were outside the
measurement. Codex, Kimi and Grok sessions were not measured.

Facts confirmed by the reviewer: the installed Claude Code is 2.1.355; its
hooks of one event run in parallel; the `if` field of a hook entry takes one
permission rule and cannot express a state-file condition.

### 2.2 Runtime cost of one Bash call

| Quantity | chichibu (load 32–48) | yoichi |
|---|---|---|
| Hooks started | 19 | 19 |
| Summed time | 2,034 / 2,104 ms, then 2,777 / 1,529 ms at load 32–41 | 702 ms |
| Parallel wait | 658 ms, then 580 ms; 745 / 643 ms with the command prefix | not measured |
| Process IDs | 566; 588 with the command prefix | not measured |
| Shim-counted commands | 309 (308 without a transcript) | 308 |
| `bash_command_guard.sh` | 541 / 626 ms, then 1,027 / 386 ms | 186 ms |

The command prefix is the `test … && grep -Fqx …` text that every live hook
command carries; its `grep` is outside the shim count.

Per hook on yoichi. The reviewer also took per-hook medians on chichibu; the
two quoted to this plan are `long_task_advisor.sh` 46.6 / 46.1 ms and
`self_check_reminder.sh` 32.3 / 29.2 ms:

| Hook | Time | Shim count | Note |
|---|---|---|---|
| `bash_command_guard.sh` | 186 ms | 103 | 88 are `grep`: one `echo … \| grep -qE` per catalog pattern |
| `sanada_autobackup.sh` | 60 ms | 37 (38 on chichibu) | its own timeout is 12 s, not the usual 5 s |
| `credential_scrub.sh` | 46 ms | 11 | PostToolUse, almost every tool |
| `pr_receipt.sh` | 40 ms | 8 | starts Python after every Bash call |
| `credential_value_scrub.sh` | 37 ms | 24 | a different detector from the one above |
| `fabricated_user_turn_guard.py` | 30 ms, before and after | 4 each | Python start around every tool call |
| `context_lifecycle.py` | 27 ms | 4 | Python start after every tool call |

Other events on yoichi: Edit/Write 10 hooks, 268 ms, 91; Read 6 hooks, 188 ms,
46; UserPromptSubmit 5 hooks, 119 ms, 57; Stop 7 hooks, 174 ms, 42;
SessionStart 8 hooks, 153 ms, 65.

A hook that does nothing still costs 9–25 ms on yoichi. The dispatcher calls
`dirname` twice for every hook. With `long_task_advisor.sh` and
`self_check_reminder.sh` removed, a Bash call on chichibu has 17 hooks, a shim
count of 291, and 58 `dirname` calls, of which 34 are the dispatcher's.

chichibu `hooks.log`, last 7 days. It records only hooks that write to it, so
it is not a count of starts: `credential_scrub` 12,993; `bash_command_guard`
7,374; `credential_value_scrub` 2,160; `sanada_autobackup` 1,971;
`credential_leak_followup` 1,526; `admission_reminder` 559; `autorotate` 178;
`pg_rotation_propagation_guard` 138; `branch_policy_guard` 28.

### 2.3 Context cost

| Item | Measured |
|---|---|
| First-response prompt, plain session in this repo (yoichi) | 23,986–24,076 tokens |
| Global `~/.claude/CLAUDE.md` | 30,835 bytes on chichibu, 30,837 on yoichi; ≈ 9,000 tokens; it was 22,327 bytes on 2026-07-27 after the #163 trim (+38%) |
| Largest `CLAUDE.md` sections | distilled rules 9,532 B; topology 4,406 B; Sanada 2,926 B; SOPS 2,785 B; security context 2,605 B |
| Repo `AGENTS.md` | 11,327 bytes on both hosts |
| Skill descriptions listed each session (10 user skills) | ≈ 1,400 tokens |
| `formation` SKILL.md body | 1,318 lines, ≈ 19,000 tokens per invocation |
| `dual-magi-review` / `ultramagi` SKILL.md bodies | 1,132 / 438 lines; hash-pinned, see stage 4 |
| SessionStart hook output | 1,659 bytes on chichibu (1,463 of text); 1,707 on yoichi, the difference being path length |

### 2.4 Code and document surface

| Area | Files | Lines |
|---|---|---|
| Whole repo (tracked) | 567 | 127,768 |
| Tests | 164 | ≈ 41,000 |
| `plugins/harness-magi-codex/scripts` | 29 | 15,945 |
| Hooks (all plugins) | 64 | 12,608 |
| `docs/` (of which `docs/designs` 11,053) | 78 | 18,230 |
| `plugins/harness-kimi` | 37 | 5,848 |
| `experiments/` | 33 | 4,535 |

Three things that look like duplication are load-bearing and stay:

- `lib/portable.sh` is identical in three plugins, and each plugin sources the
  copy beside it (`harness-formation/lib/mailbox.sh:6`).
- `~/.claude/hooks/` holds 61 copies. They are the path that still denies when
  the dispatcher is missing (stage 6).
- The per-CLI magi skill files are pinned by hash in `magi_protocol.py`.

`CLAUDE.md` states the Sanada backup rule twice and describes AgentShield
twice; #291 records that the AgentShield nightly scan does not exist.

## 3. Stages

Each stage is one pull request. Savings are estimates derived from the
baseline; only the baseline is measured. The check for every hook stage
includes re-measuring the three quantities of section 2.2 on chichibu at
comparable load. A stage is complete when its checks pass on each host, not
when its pull request merges.

**Deploy and roll back on every CLI.** `sync_hooks_to_live.py` writes only the
Claude settings (lines 295–317). Kimi and Grok are wired by their installers,
Codex reads the plugin manifests natively, and agy runs a separate copy
(`docs/agy_hooks.md:14`). So "redeploy" below means: Claude sync, the Kimi and
Grok installers, the Codex plugin refresh and the agy copy, for each CLI in
use on that host. After a deploy and after a rollback, the real wiring of each
CLI is compared with the expected one. Reverting the commit and syncing Claude
alone would leave old wiring or a changed guard on the other CLIs.
Stage 2 is the exception: its rollback restores only the removed entries
and is defined with the Stage 2 procedure
([#497](https://github.com/hrmtz/claude-harness/issues/497)).

### Stage 0 — Fix the measurement and fill the gaps (no change)

- Agree one measurement procedure. For time it is paired: old and new code
  run alternately in the same period, and the stage is judged on the
  difference. An absolute time threshold is not used; the unchanged baseline
  already falls below 1,600 ms in one run of four.
- Count, from existing transcripts, how often each advisory hook injected text
  in the last 30 days.
- For #218, apply the decision rule of issue comment 5099374721 as written
  there: the fixed measurement window; verdict A at 741 tokens per response or
  fewer, C at 890 or more, B (extend one week) between; and a single correction
  caused by compression turns A into B. A general next-turn correction rate
  does not close the issue, and the hook tables in this plan do not replace
  the measurement.

### Stage 1 — Sync leaves what it does not write; dropped hooks are removed by hand

**Status (2026-12-23): not done this way. Option 2 was taken: sync never
removes a registration a manifest dropped, and such a hook is removed from the
live settings by hand.** [PR #482](https://github.com/hrmtz/claude-harness/pull/482) implemented the design below and then a
narrowed form (removal only of a hard-coded list holding the two Stage 2
triples). Every one of its five codex review rounds ended in BLOCK, and each
fix added machinery (a deployment record, `--previous`, staged writes and
rollback, masking, restore of the saved state) that the next round found new
ways to break. The fifth round still had HIGH findings on both properties
the stage needs: stopping before any write on a doubtful input, and keeping
personal registrations and the protections (credential scrubbers, bash guard,
branch policy, sanada) registered. Under the owner's stop rule the PR was
closed unmerged. Automatic removal is not worth that risk for the two entries
Stage 2 removes.

What Stage 1 changes instead:

- [#496](https://github.com/hrmtz/claude-harness/issues/496): sync on dev also removed personal entries that only shared a path
  or a command with a declared hook. Sync now treats an entry as its own
  only when it is identical, in every field and in its block's attributes
  (the `matcher` key present or absent, as written), to
  an entry it writes now. It rewrites those entries and keeps every other
  entry untouched. The drift check reports the kept copies and duplicates it
  can identify; it does not compare every entry.
- Removing a retired hook from the live settings is a manual step, taken
  after a backup. Its procedure, per CLI, ships with Stage 2
  ([#497](https://github.com/hrmtz/claude-harness/issues/497)); the review
  findings on the drafts in PR #494 are tracked there.

[#492](https://github.com/hrmtz/claude-harness/issues/492) holds the findings left from [PR #482](https://github.com/hrmtz/claude-harness/pull/482). Most of them concern automatic
removal and apply only if it is attempted again. Item 13 does not apply to
dry-run: that gate compiles Python to a temporary file and does not write
`.pyc` into the tree. A real sync still runs `py_compile` in place.

Below the status paragraph is the original design, kept for reference; it was
not implemented. The checks that follow it do not apply.

Before #848, `build_settings` in `scripts/sync_hooks_to_live.py` (then lines
377–424) treated a live command as the harness's own only if it equalled a
current manifest command or was a plain `[bash] script` path. The commands
it wrote earlier were compound
(`test … || { … }; exec … harness-hook …`), so once their manifest entry
changed or disappeared they were kept as external hooks. The reviewer showed
the effect: after deleting 13 registrations the live file still had 51
commands and 19 on a Bash call, the drift check could not parse 13, and
removing the prefix in a simulation left 26 commands, 13 of them duplicates,
as did revert followed by sync.

[#848](https://github.com/hrmtz/claude-harness/issues/848) records each
command a sync writes, with its manifest script, in
`~/.claude/state/harness-sync-deployed.json`
(`scripts/sync_hooks_to_live.py` `stage_deployed`). The file is not a key
in `settings.json`: Claude Code validates that file, and other tools
rewrite it. The next sync drops a recorded text only when that script is
still declared and the text is a harness dispatcher, so re-running that
older sync replaces the newer commands. A hook removed from the manifest
is not trusted. A missing, unreadable, or corrupt record drops nothing.
Re-running a sync that predates the file still duplicates. Undo remains
restoring the settings backup and that record, not an older sync.

- Change: migrate a live registration only when it can be proven to come from
  an earlier manifest. A registration is the triple of event, matcher and
  exact command text, with a count. Event and command alone are not enough:
  the 51 manifest registrations form only 50 such pairs, because
  `credential_file_read_guard.sh` is registered twice under PreToolUse with
  the same command and two matchers (`harness-core/hooks/hooks.json:114–130`).
  With two-field matching an external registration under a third matcher is
  removed and a harness one duplicated while the total stays the same; the
  current `build_settings` removes that external registration too.
- The earlier manifest is given as a git revision on the first migration;
  after that, sync records the triples and counts it deployed and uses that
  record. Registrations of unknown origin, wrapped commands and edited
  commands are kept, as now.
- The deployment record is part of the saved state. It is saved and restored
  together with the settings, and "no record yet" is a state that a restore
  also brings back. Otherwise a restore of the settings alone leaves a newer
  record, and the next deploy treats the restored registrations as external.
- `check_hook_wiring_drift.py:146–155` reports IN SYNC and exits 0 when the
  MCP-matcher registration alone is missing (live 50, plugin 51). Make it
  compare triples and counts.
- An existing test asserts the opposite and must change with the code:
  `scripts/tests/test_cross_cli_canonical_root.py:480–487` removes a
  declaration and then requires the command to remain and the drift check to
  report 1. After the change it requires the command to be gone and drift 0.
  The neighbouring assertions that unknown, wrapped and edited commands
  survive stay as they are.
- The same test file takes its sample hook from the real manifest
  (`admission_reminder.sh`, lines 233, 263–264 and 384). Give it a fixture
  hook of its own, so that unregistering a real hook later cannot break the
  sync test.
- `--dry-run` prints counts today. Make it print the difference per
  registration: each triple added, removed, and kept as external. A wrongly
  removed external registration is otherwise invisible. The arguments of an
  external command are masked in that output, as the drift check already does
  (line 142).
- Before the first live deploy, save and prove the restore of `settings.json`,
  `~/.claude/hooks/`, and the hook configuration of each other CLI in use.
- Checks, as tests in `scripts/tests`:
  1. Delete 13 registrations, sync: the live file has 38 harness commands and
     no duplicate; the drift check parses all of them.
  2. Revert and sync: the live file is identical to the starting file.
  3. `qwen4-auto --hook` and `session_end_ingest.sh` survive both directions.
  4. The dry-run difference lists exactly the 13 removed commands and names
     every external command as kept, including ones other than the two above.
  5. For each CLI in use, the wiring read back from its real configuration
     after a deploy equals the expected wiring, and after a restore equals the
     saved one, compared as triples with counts.
  6. An external registration that shares event and command with a harness
     one but has a different matcher survives the round trip, whether it is
     placed first or last in the event.
  7. With the MCP-matcher registration of `credential_file_read_guard.sh`
     removed from the live file, the drift check exits non-zero.
  8. Restore, then deploy again: from manifest A (51 registrations) deploy B
     (49), restore the saved state of A, deploy B again; the result has 49.
     The same holds when the saved state had no record.
  9. The dry-run output contains no argument of an external command.
- Risk: a wrongly recognised external hook would be removed. Checks 3 and 4
  cover it; the difference is read before each live deploy.
- Rollback: restore the saved configuration of every CLI.

### Stage 2 — Unregister advisory hooks

Only hooks that inject a hint and can never deny.

| Group | Hooks | Reason |
|---|---|---|
| Delete | `code_review_suggest.sh`, `formation_suggest.sh` | each names a skill that the skill listing already shows every session |
| Owner decides | `admission_reminder.sh`, `long_task_advisor.sh`, `self_check_reminder.sh`, `check_early_check_timer.sh`, `negative_claim_advisor.sh` | the injection count from stage 0 does not show whether a hint was followed, so "unknown" is not a reason to delete; a hook in this group goes only on the owner's explicit decision |
| Stay | `fat_output_advisor.sh`, `mailbox_unread_advisor.sh` | measured basis in #218; mailbox delivery |

These stay global and are not moved to project settings:
`subaruedit_hex_codec_guard.py`, `pipeline_preflight_gate.sh`,
`phase_review_gate.sh`, `check_psycopg_placeholders.sh`,
`ssh_fanout_canonical_check.sh`, `vastai_create_followup_check.sh` and
`pg_rotation_propagation_guard.sh`. Project settings do not cover another
working directory or Codex, and the Kimi and Grok overlays name several of
them.

What moves with each removal, in the same pull request:

| Hook | Overlay entry in `plugins/cross_cli_hooks.json` | Test that uses the file |
|---|---|---|
| `code_review_suggest.sh` | Kimi, line 55 | — |
| `formation_suggest.sh` | — | `harness-formation/tests/test_formation_suggest.sh:20` |
| `admission_reminder.sh` | Grok line 17, Kimi line 53 | `harness-core/tests/test_portable_userland.sh:42` |
| `long_task_advisor.sh` | Grok line 15, Kimi line 38 | `harness-core/tests/fp_corpus/run_fp_eval.py:33` |
| `check_early_check_timer.sh` | Kimi, line 50 | — |

Unregistering the two "Delete" hooks without the Kimi entry at line 55 turns
`scripts/check_cross_cli_hooks.sh` from 0 to 1. With that entry removed, the
reviewer ran the two deletions clean: overlay 14 checks, sync tests 3, agy 8,
Codex manifest 9.

Unregistering alone can break a test, not only deleting the file:
`admission_reminder.sh` unregistered with its file kept fails
`test_cross_cli_canonical_root.py` (lines 233, 263–264 and 384 at plan time). Stage 1's
fixture hook was to remove that coupling; with option 2 it was not merged, so
unregistering `admission_reminder.sh` needs that test change first (the two
"Delete" hooks do not). When a hook file
is deleted, its own tests go with it; besides the right-hand column these are
`harness-core/tests/test_negative_claim_advisor.sh` and
`harness-rails/tests/test_self_check_reminder.sh`.

- Expected saving: none on a Bash call from the two certain deletions (both
  are UserPromptSubmit hooks); on a prompt, 22 shim-counted commands and 31
  process IDs. If the owner also removes `long_task_advisor`
  and `self_check_reminder`: 2 hooks and 75–79 ms of summed time per Bash call
  on chichibu, no change in wait.
- Checks:
  1. `scripts/check_cross_cli_hooks.sh` exits 0 after the removals, for Kimi
     and Grok.
  2. From a directory outside any repository, sample inputs for cloud instance
     creation, phase launch and the old hex conversion are still denied, under
     Claude and under Codex.
  3. The SSH fan-out check still warns and the vast.ai hook still schedules its
     follow-up; neither is tested as a deny.
  4. On each host, the live entries are removed with the Stage 2 procedure
     ([#497](https://github.com/hrmtz/claude-harness/issues/497)), and each step's before/after comparison (the drift result for Claude,
     the `tomllib` comparison for Kimi) shows only the removed entry. The drift check
     need not pass: a personal copy kept on purpose still counts.
  5. CI passes with the tests listed above moved or removed.
  6. Two weeks after the live deploy, the owner confirms that nothing was
     missed. Issue #3 closes on this observation, not on the merge.
- Rollback: restore only the removed entries, on each host and CLI, and
  leave every other registration as it is. A plain revert and redeploy is
  not enough: the Kimi installer and a Codex cache that keeps the newer
  version act on more than the target entry. The exact rollback is defined
  with the Stage 2 procedure ([#497](https://github.com/hrmtz/claude-harness/issues/497)).

### Stage 3 — One pattern pass in `bash_command_guard.sh`

`guard_match` (line 134) runs `echo … | grep -qE` once per catalog pattern.
Put one `grep -E -f` over all patterns in front, the form the script already
uses at line 1684, and walk the catalog only when that call matches.

The 88 `grep` calls for the baseline sample are 84 over the catalog, 3 in the
pre-checks and 1 on the raw input. The single pass replaces the 84 with 1, so
a command that matches nothing runs 5. The pre-checks and the raw-input scan
are not touched.

Kept exactly as now: the scans of both `SCRUBBED` and `DEOBF`; refusal when
`grep` exits with 2 or more; the separate scan of the raw input; the 3-second
watchdog; the catalog order and every deny message.

- Expected saving: most of the guard's time (386–1,027 ms in the baseline
  runs). Because the guard is the slowest PreToolUse hook, this is the only
  stage that shortens the wait materially. About 170 process IDs.
- Risk: this is the main credential guard.
- Checks:
  1. `fp_corpus`, `pi_corpus`, `test_audit0803_guard_holes.py`,
     `test_cross_cli_guard.sh` and `test_guard_scanner_failclosed.py` pass
     unchanged.
  2. Old and new script give the same decision and message for every corpus
     line, for the `SCRUBBED` and the `DEOBF` form.
  3. A forced `grep` failure refuses the tool; a scan held past 3 seconds
     refuses the tool.
  4. Cross-family review before merge.
  5. The guard behaves the same on each CLI in use after the redeploy.
  6. For the baseline sample command the measured `grep` count, pre-checks
     included, is 5 or fewer.
- Rollback: revert and redeploy.

### Stage 4 — Trim always-injected text

1. Global `CLAUDE.md` (the owner's file; the pull request is a proposed diff).
   Target ≤ 20,000 bytes: one line and a pointer per distilled rule, as the
   section title says; one line per host in the topology table; one statement
   each of the Sanada rule and of AgentShield, with the nightly-scan claim
   corrected; the #163 method for any rule a hook already enforces.
2. `formation` SKILL.md: keep the steps needed on every invocation; move
   per-CLI, cross-host and recovery sections to files in the same directory
   that the skill names. Target ≤ 400 lines. Two tests read the body, so it
   keeps a short index that names `remote-check`, `remote-close`,
   `remote-ingest`, `remote-register` and `spawn --host`, and `whoami` if the
   CLI or recovery sections move. Moving lines 767–1032 out with only a link
   left turns `test_docs_match_dispatch.py` from 0 to 1 and removes the
   `spawn --host` string that `test_remote_spawn.sh:699` looks for.
3. Repo `AGENTS.md`: remove text that restates `README.md`. Section 7 is
   kept. `scripts/check_agents_md_drift.py` exits 1 today because section 7
   differs from `plugins/harness-kimi/AGENTS.md.template`; this stage brings
   the template into line so that the check exits 0.

The magi skill bodies are out of this stage. `magi_protocol.py` pins their
hashes, and shortening one makes it exit 2. Trimming them is a separate change
that regenerates the pinned contract and proves exit 0.

- Expected saving: about 3,000 tokens per session prefix; about 12,000 per
  formation invocation.
- Risk: a load-bearing rule is cut. The diff lists each removed sentence with
  the hook or memory entry that carries it.
- Checks: byte counts; first-response prompt tokens of a fresh session;
  `magi_protocol.py` still exits 0; `check_agents_md_drift.py` exits 0;
  `test_docs_match_dispatch.py` and `test_remote_spawn.sh` pass.
- Rollback: restore the previous files.
- Result: [`stage4/ledger.md`](stage4/ledger.md) (bytes, tokens, checks, removed-sentence ledger).

### Stage 5 — Delete what nothing runs or imports

Each row is the owner's decision; the default is deletion.

| Item | Size | What moves with it |
|---|---|---|
| `experiments/` | 33 files, 4,535 lines | not deletable as it stands: `formation` SKILL.md links to three of its reports (lines 153–154 and 191). Either those reports stay or the links are replaced first; the lines are not counted as a saving until then |
| Design documents for closed issues in `docs/designs/` | part of 11,053 lines | nothing, provided no test or script reads the file |
| `plugins/harness-craft` (#91) | 4 skills, 376 lines | its entry in `.claude-plugin/marketplace.json` (lines 39–43); `.agents/plugins/marketplace.json` has four plugins and does not list it; done: deleted in PR #504 (427 lines with its README and plugin.json; the pressure test was not run) |

Not in this stage:

- `deja_review_slice0.py`: `magi_deja_context.py:22` imports it and both
  fan-out scripts render through it (#207 is merged).
- The per-CLI magi skill copies: pinned by hash in `magi_protocol.py`.
- The `portable.sh` copies: each plugin sources its own.
- `plugins/harness-kimi`: it holds `AGENTS.md.template`, the baseline of
  `check_agents_md_drift.py`, and four skill files pinned in
  `magi_protocol.py`. Deleting the directory makes both checks exit 2.
  Retiring Kimi is a separate change that relocates the template and
  regenerates the pinned contract.
- `magi-battle`: `magi_protocol.py` still exits 0 without it, but the pinned
  `ultramagi/SKILL.md` refers to it at line 232. It stays until #128 is
  decided; removal then updates that reference and the contract.

- Expected saving: 376 lines for `harness-craft` (done: 427 lines deleted in PR #504) plus the design documents
  the owner chooses; `experiments/` is excluded for now.
- Checks: in an isolated copy with the deletion applied, every script under
  `plugins/*/scripts` imports, `magi_protocol.py` exits 0,
  `check_agents_md_drift.py` exits 0, both marketplace files parse and name
  only existing plugins, and CI passes.
- Rollback: `git revert`.

### Stage 6 — Dispatcher forks

`plugins/harness-core/bin/harness-hook` calls `dirname` twice per hook.
Replace both with parameter expansion.

- Expected saving: 2 process IDs per hook; 34 per Bash call with 17 hooks.
- The earlier estimate of 60 forks from `lib.sh` had no basis and is
  withdrawn. `lib.sh` is changed only if a per-hook measurement after stage 3
  shows where its forks are.
- The command prefix and the 61 fallback copies stay. Without the dispatcher
  the copies still deny Bash commands and commits on main and still save a
  Sanada backup before an overwrite; a fallback for deny guards alone would
  lose the backup and the scrubbers.
- Checks: the dispatcher resolves the same script through a symlink and from a
  moved checkout; with the dispatcher absent, a guarded Bash command and a
  commit on main are denied and the backup is written; the same holds on each
  CLI in use after the redeploy.
- Rollback: revert and redeploy.

### Held — one process per event

Not planned. Combined guards would share one timeout: `sanada_autobackup.sh`
has 12 seconds today, and inside a shared 5-second limit a slow backup would
take every other deny with it. It can be reconsidered only with tests that
inject a failure into each guard and show the others still deny and recover.

### Dropped — fewer process starts per tool call

Revision 2 had a stage for this. Both items fail and the stage is removed.

- Skipping `fabricated_user_turn_guard.py` when its state directory is empty:
  the guard creates an empty `<session_id>.lock` for a session that is not
  latched, on PreToolUse and on a successful or failed PostToolUse (lines 128,
  584, 614). One such file defeats the test for every session.
- Testing the command text for `gh pr` before `pr_receipt.py` starts: the
  script parses with `shlex` (line 31). `gh  pr create` with two spaces, a tab
  separator, and `"gh" pr create` all produce a receipt today and would
  produce none, after which `babysit-pr` cannot prove ownership.
- Also not changed, as established in the first review: the two scrubbers stay
  separate; `context_lifecycle.py` keeps its PostToolUse registration;
  `mailbox_unread_advisor.sh` is not gated on `FORMATION_SELF`; no `hooks.log`
  line is dropped before the scrubber's lines are classified.

### Keeping it light

One assertion in `check_hook_wiring_drift.py`: the number of hooks per event
and matcher must not exceed the count after stage 2. A new global hook then
needs an explicit change to that number.

## 4. Issue verdicts

| Issue | Verdict | Reason and completion condition |
|---|---|---|
| #3 hook noise | Fold into stage 2 | closes after the two-week observation, with the preflight-gate audit recorded |
| #13 SNet court game | Close | adds a skill; no activity since 2026-06-04; `magi-battle` covers the format |
| #19 SAST and secret layer | Keep separate | CI scanning, not session weight |
| #25 agy port | Close | stale since 2026-06-17 on an unmerged branch; agy now converts the manifests directly |
| #56 commit vocabulary lint | Close | adds a hook; the manual fix sufficed |
| #60 Claude × Qwen dev loop | Close | superseded by `formation --cli qwen` and #436 |
| #91 pressure-test craft skills | Fold into stage 5 | the test is the condition for keeping `harness-craft`; not run, so `harness-craft` is deleted in PR #504 |
| #103 shared timer | Close | idea only; names the retired mailbox path |
| #106 Deja Review | Keep separate | slice 0 is a live dependency of the magi scripts; update its stale status text |
| #118 split harness-core | Fold into stage 2, in part | stage 2 covers only its always-on-hook point; duplication and ownership stay open in the issue |
| #128 magi-battle validation | Keep separate | run once; deleting the skill needs the pinned `ultramagi` reference and contract updated |
| #141 scope-budget rail | Keep separate | scope drift at the start of a task is not caught by the stopping rule of #143 |
| #143 bound review growth | Keep separate | review campaigns; absorbs #184 |
| #153 job owns its checkout | Keep separate | formation correctness |
| #173 coordinator pane per session | Close | idea only; its own comment narrows it to one coordinator |
| #184 slice-scoped review | Close into #143 | its trigger was refuted by the #143 measurement |
| #185 spread load across quotas | Close | guidance shipped; reopen with a measured imbalance |
| #218 token reduction | Fold into stage 0 | closes only by the decision rule of comment 5099374721 (stage 0) |
| #233 review flow port | Keep separate | shipped slices still lack the effect measurement; narrow the issue to that |
| #282 wake idle parent | Keep separate | solved for a Claude lead only; a Codex lead has no Monitor (formation SKILL.md line 683); narrow to that |
| #284 fabricated user turn | Keep separate | detector correctness; this plan no longer touches the guard |
| #291 reality-check layer | Keep separate | narrow to the HOST and DRIFT probes this repository owns (comment 5524914790); stage 4 corrects the AgentShield claim |
| #292 worktree per session | Keep separate | adds entry and exit hooks; must fit the hook count limit |
| #293 off-net reachability probe | Keep separate | holds the REACH part split from #291 |
| #306 token lifecycle epic | Keep separate | its PostToolUse registration stays; closes when activation is confirmed on each host |
| #350 qclaim and Stop gate | Close | adds a plugin and an eighth Stop hook; its decision point passed without a result |
| #398 cross-host mailbox | Keep separate | active work |
| #436 Qwen as reviewer | Keep separate | small and active |

Totals: fold 4, close 9, keep separate 15. The reviewer found no other live
defect behind the nine issues marked Close.

## 5. Not verified

- Deploy and restore on the real CLIs; the review tested in isolation only.
- How the previous manifest is best identified on the first migration.
- The reduction each stage achieves; all savings are estimates.
- How often each advisory hint was followed.
- What the scrubber's `hooks.log` lines record.
- Which CLIs are in use on each host.

Reported separately, outside this plan: the reviewer found that after the HMAC
scrubber replaces the transcript file, lines appended through a file descriptor
opened earlier are lost from the current transcript. That is an existing defect
and needs its own issue.

## 6. Review findings and changes

The tables for the first review (`f5b1e1d`, BLOCK) and the second (`93d47f6`,
REVISE) are in this file at `93d47f6` and `e40ecb9`. Their changes still hold,
except that revision 3 dropped the per-tool-call stage.

Third review (`e40ecb9`, REVISE).

| # | Finding | Change |
|---|---|---|
| 1 HIGH | an existing sync test requires the old command to stay | stage 1 migrates only exact matches proven from an earlier manifest and names the test lines that invert; unknown, wrapped and edited commands stay kept |
| 2 HIGH | unregistering alone breaks the sync test; two tests missing from the table | fixture hook for the sync test in stage 1; stage 2 corrected and the two tests added |
| 3 MED | formation skill split breaks two tests | command index kept in the body; both tests are acceptance checks of stage 4 |
| 4 MED | unchanged baseline spans 1,529–2,777 ms | absolute time targets removed; paired old/new runs; counts as targets; 22 commands and 31 process IDs for the certain deletions |
| 5 LOW | `harness-craft` is in one marketplace file; `experiments/` is referenced | corrected; `experiments/` not counted; `harness-craft` deleted in PR #504 |

Fourth review (`1d97cce`, REVISE).

| # | Finding | Change |
|---|---|---|
| 1 HIGH | event and command do not identify a registration | stage 1 matches event, matcher and command with counts, in the record, the migration, the drift check and the restore comparison; checks 5–7 and 9; external arguments masked |
| 2 MED | the deployment record must travel with the settings | record saved and restored with the settings, including the no-record state; check 8 |
| 3 MED | `grep` count of 4 is not reachable | breakdown 84 + 3 + 1 stated; target 5 for the baseline sample, measured with the pre-checks |
