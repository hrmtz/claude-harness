# Harness lightening plan

Date: 2026-12-22. Base: dev `93ad3e1`. Author: fable-lighten (planning worker on yoichi).
Status: plan only, revision 2. Nothing here is implemented.

Revision 2 answers the cross-family review of `f5b1e1d` (verdict BLOCK, nine
findings). Section 6 lists each finding and what changed. The main changes:
the sync tool is repaired before any hook is unregistered; no guard that can
deny is moved out of the global set; the two credential scrubbers are not
merged; nothing with a live import or a pinned hash is deleted; the fallback
hook copies stay; and the numbers are the reviewer's chichibu measurements.

## 1. Summary

On chichibu one successful Bash tool call starts 19 harness hooks. Their
process time adds up to about 2.0–2.1 s, the session waits about 0.66 s for
them (hooks of one event run in parallel), and they consume 566 process IDs.
One hook, `bash_command_guard.sh`, takes 541–626 ms and runs `grep` 88 times,
so it sets the wait almost alone.

The plan, in order:

1. Repair `sync_hooks_to_live.py` so that removing a hook from a manifest
   removes it from the live settings, and prove the round trip.
2. Unregister advisory hooks that only inject a hint.
3. Make `bash_command_guard.sh` test its patterns in one pass.
4. Remove two process starts that happen on every tool call.
5. Trim always-injected text.
6. Delete code that nothing runs or imports.
7. Remove two `dirname` forks per hook from the dispatcher.

Merging hooks into one process is not planned (section 3, "Held").

Recommended execution: stages 0 to 3, then measure load on chichibu again and
decide the rest from that figure. Stage 5 is independent of runtime.

Targets on chichibu, to be judged at a load comparable to the baseline. They
are estimates until stage 0 fixes the method:

| Metric per Bash call | Baseline | Target |
|---|---|---|
| Summed hook process time | 2,034–2,104 ms | ≤ 1,450 ms |
| Parallel wait | 658 ms | ≤ 350 ms |
| Process IDs consumed | 566 | ≤ 380 |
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
| Summed time | 2,034 / 2,104 ms (two runs) | 702 ms |
| Parallel wait | 658 ms; 745 ms with the command prefix | not measured |
| Process IDs | 566; 588 with the command prefix | not measured |
| Shim-counted commands | 309 (308 without a transcript) | 308 |
| `bash_command_guard.sh` | 541 / 626 ms | 186 ms |

The command prefix is the `test … && grep -Fqx …` text that every live hook
command carries; its `grep` is outside the shim count.

Per hook on yoichi (chichibu was measured in total only):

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
`dirname` twice for every hook; after the stage 2 removals that is 26 of the
44 `dirname` calls in a Bash call.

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
| `dual-magi-review` / `ultramagi` SKILL.md bodies | 1,132 / 438 lines; hash-pinned, see stage 5 |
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
  the dispatcher is missing (stage 7).
- The per-CLI magi skill files are pinned by hash in `magi_protocol.py`.

`CLAUDE.md` states the Sanada backup rule twice and describes AgentShield
twice; #291 records that the AgentShield nightly scan does not exist.

## 3. Stages

Each stage is one pull request. Savings are estimates derived from the
baseline; only the baseline is measured. The check for every hook stage
includes re-measuring the three quantities of section 2.2 on chichibu at
comparable load. A stage is complete when its checks pass on each host, not
when its pull request merges.

### Stage 0 — Fix the measurement and fill the gaps (no change)

- Agree one measurement procedure and record the chichibu baseline per hook,
  not only in total.
- Count, from existing transcripts, how often each advisory hook injected text
  in the last 30 days.
- For #218, measure the two things it still lacks: tokens per response and how
  often a correction turn follows (issue comment 5099374721). The hook tables
  in this plan do not replace that.

### Stage 1 — Make sync remove what a manifest removes

`build_settings` in `scripts/sync_hooks_to_live.py` (lines 231–274) treats a
live command as the harness's own only if it equals a current manifest command
or is a plain `[bash] script` path. The commands it wrote earlier are compound
(`test … || { … }; exec … harness-hook …`), so once their manifest entry
changes or disappears they are kept as external hooks. The reviewer showed the
effect: after deleting 13 registrations the live file still had 51 commands and
19 on a Bash call, the drift check could not parse 13, and removing the prefix
in a simulation produced 26 duplicates, as did revert followed by sync.

- Change: recognise the known generated forms of the harness's own commands,
  migrate only those, and keep every other command as external.
- Before the first live sync, save and prove the restore of `settings.json`,
  `~/.claude/hooks/`, and each other CLI's hook configuration.
- Checks, as tests in `scripts/tests`:
  1. Delete 13 registrations, sync: the live file has 38 harness commands and
     no duplicate; the drift check parses all of them.
  2. Revert and sync: the live file is identical to the starting file.
  3. `qwen4-auto --hook` and `session_end_ingest.sh` survive both directions.
  4. Restore from the saved copies reproduces the starting state for Claude,
     Codex, Kimi and Grok.
- Risk: a wrongly recognised external hook would be removed. Check 3 and a
  dry-run diff before each live sync cover it.
- Rollback: restore the saved settings and hook directory.

### Stage 2 — Unregister advisory hooks

Only hooks that inject a hint and can never deny.

| Group | Hooks | Reason |
|---|---|---|
| Delete now | `code_review_suggest.sh`, `formation_suggest.sh` | each names a skill that the skill listing already shows every session |
| Delete unless stage 0 shows the hint was followed | `admission_reminder.sh`, `long_task_advisor.sh` | 559 log lines in 7 days, and one observed firing on an automated notification; named as noise in #3 |
| Owner decides | `self_check_reminder.sh`, `check_early_check_timer.sh`, `negative_claim_advisor.sh` | each was written after a specific incident |
| Stay | `fat_output_advisor.sh`, `mailbox_unread_advisor.sh` | measured basis in #218; mailbox delivery |

These stay global and are not moved to project settings:
`subaruedit_hex_codec_guard.py`, `pipeline_preflight_gate.sh`,
`phase_review_gate.sh`, `check_psycopg_placeholders.sh`,
`ssh_fanout_canonical_check.sh`, `vastai_create_followup_check.sh` and
`pg_rotation_propagation_guard.sh`. Project settings do not cover another
working directory or Codex, and the Kimi and Grok overlays name several of
them.

- `long_task_advisor.sh` and `admission_reminder.sh` are listed in
  `plugins/cross_cli_hooks.json`; the same pull request removes them there.
- Expected saving on a Bash call if `long_task_advisor` and
  `self_check_reminder` both go: 2 hooks, about 100 ms of summed time on
  chichibu, no change in wait. On a prompt: up to 3 hooks.
- Checks:
  1. From a directory outside any repository, sample inputs for cloud instance
     creation, phase launch and the old hex conversion are still denied, under
     Claude and under Codex.
  2. `scripts/check_cross_cli_hooks.sh` passes for Kimi and Grok.
  3. The SSH fan-out check still warns and the vast.ai hook still schedules its
     follow-up; neither is tested as a deny.
  4. Stage 1's round-trip tests pass with these removals.
  5. Two weeks after the live sync, the owner confirms that nothing was missed.
     Issue #3 closes on this observation, not on the merge.
- Rollback: revert and sync.

### Stage 3 — One pattern pass in `bash_command_guard.sh`

`guard_match` (line 134) runs `echo … | grep -qE` once per catalog pattern.
Put one `grep -E -f` over all patterns in front, the form the script already
uses at line 1684, and walk the catalog only when that call matches.

Kept exactly as now: the scans of both `SCRUBBED` and `DEOBF`; refusal when
`grep` exits with 2 or more; the separate scan of the raw input; the 3-second
watchdog; the catalog order and every deny message.

- Expected saving: most of the guard's 541–626 ms. Because the guard is the
  slowest PreToolUse hook, this is the only stage that shortens the wait
  materially (658 ms towards the next slowest hook). About 170 process IDs.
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
- Rollback: revert and sync.

### Stage 4 — Two process starts per tool call

1. `fabricated_user_turn_guard.py` starts Python before and after every tool
   call. Skip the start when its state directory holds no file. The directory
   is `$FABRICATED_USER_TURN_GUARD_STATE_DIR` when set, otherwise
   `~/.claude/state/fabricated_user_turn_guard`; the shell test must resolve it
   the same way. All three registrations (PreToolUse, PostToolUse,
   PostToolUseFailure) stay. This item is dropped if reading the guard shows
   that it writes state for a session that is not latched.
2. `pr_receipt.sh`: test the command text for `gh pr` before starting Python.

Not changed, each for a reason the review established:

- The two scrubbers are not merged. The HMAC scrubber alone removes a
  registered bare value; the pattern scrubber alone removes an unregistered
  assigned value and must work with no manifest. Their matchers differ.
- `context_lifecycle.py` keeps its PostToolUse registration: without it, 50
  responses followed by compaction and Stop lose the notification.
- `mailbox_unread_advisor.sh` is not gated on `FORMATION_SELF`; its presence
  does not identify a Formation session.
- `hooks.log`: no lines are dropped until the scrubber's lines are classified.
  Lines that record a failure or an unscanned output are kept.

- Expected saving: about 170 ms of summed time and 8 process IDs per tool call
  on chichibu from item 1; about 70 ms per Bash call from item 2.
- Checks for item 1:
  1. With the override set and a state file only in the override directory,
     the next tool call is asked for acknowledgement.
  2. A successful and a failed PostToolUse each clear the pending entry.
  3. The other detector still moves the session to the acknowledged state.
  4. The existing fabricated-turn tests pass.
- Rollback: revert and sync.

### Stage 5 — Trim always-injected text

1. Global `CLAUDE.md` (the owner's file; the pull request is a proposed diff).
   Target ≤ 20,000 bytes: one line and a pointer per distilled rule, as the
   section title says; one line per host in the topology table; one statement
   each of the Sanada rule and of AgentShield, with the nightly-scan claim
   corrected; the #163 method for any rule a hook already enforces.
2. `formation` SKILL.md: keep the steps needed on every invocation; move
   per-CLI, cross-host and recovery sections to files in the same directory
   that the skill names. Target ≤ 400 lines.
3. Repo `AGENTS.md`: remove text that restates `README.md`;
   `scripts/check_agents_md_drift.py` must pass.

The magi skill bodies are out of this stage. `magi_protocol.py` pins their
hashes, and shortening one makes it exit 2. Trimming them is a separate change
that regenerates the pinned contract and proves exit 0.

- Expected saving: about 3,000 tokens per session prefix; about 12,000 per
  formation invocation.
- Risk: a load-bearing rule is cut. The diff lists each removed sentence with
  the hook or memory entry that carries it.
- Checks: byte counts; first-response prompt tokens of a fresh session;
  `magi_protocol.py` still exits 0.
- Rollback: restore the previous files.

### Stage 6 — Delete what nothing runs or imports

Each row is the owner's decision; the default is deletion.

| Item | Size | Condition |
|---|---|---|
| `experiments/` | 33 files, 4,535 lines | nothing outside the directory refers to it |
| Design documents for closed issues in `docs/designs/` | part of 11,053 lines | no test or script reads the file |
| `plugins/harness-craft` (#91) | 4 skills, 376 lines | delete unless the pressure test is run |
| `magi-battle` skill (#128) | 193 lines | run once or delete; if it is pinned in `magi_protocol.py`, regenerate the contract |
| CLI chassis nobody runs | harness-kimi 5,848 lines; harness-grok | owner states which CLIs are in use; overlays and installers go with them |

Removed from this stage after review: `deja_review_slice0.py`
(`magi_deja_context.py:22` imports it and both fan-out scripts render through
it; #207 is merged), the per-CLI magi skill copies (hash-pinned), and the
`portable.sh` copies (each plugin sources its own).

- Expected saving: 5,000–12,000 tracked lines, by the owner's choices.
- Checks: in an isolated copy with the deletion applied, every script under
  `plugins/*/scripts` imports, `magi_protocol.py` exits 0, CI passes, and the
  drift and cross-CLI checks pass.
- Rollback: `git revert`.

### Stage 7 — Dispatcher forks

`plugins/harness-core/bin/harness-hook` calls `dirname` twice per hook.
Replace both with parameter expansion.

- Expected saving: 2 process IDs per hook, 38 per Bash call before stage 2.
- The earlier estimate of 60 forks from `lib.sh` had no basis and is
  withdrawn. `lib.sh` is changed only if a per-hook measurement after stage 3
  shows where its forks are.
- The command prefix and the 61 fallback copies stay. Without the dispatcher
  the copies still deny Bash commands and commits on main and still save a
  Sanada backup before an overwrite; a fallback for deny guards alone would
  lose the backup and the scrubbers.
- Checks: the dispatcher resolves the same script through a symlink and from a
  moved checkout; with the dispatcher absent, a guarded Bash command and a
  commit on main are denied and the backup is written.
- Rollback: revert.

### Held — one process per event

Not planned. Combined guards would share one timeout: `sanada_autobackup.sh`
has 12 seconds today, and inside a shared 5-second limit a slow backup would
take every other deny with it. It can be reconsidered only with tests that
inject a failure into each guard and show the others still deny and recover.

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
| #91 pressure-test craft skills | Fold into stage 6 | the test is the condition for keeping `harness-craft` |
| #103 shared timer | Close | idea only; names the retired mailbox path |
| #106 Deja Review | Keep separate | slice 0 is a live dependency of the magi scripts; update its stale status text |
| #118 split harness-core | Fold into stage 2, in part | stage 2 covers only its always-on-hook point; duplication and ownership stay open in the issue |
| #128 magi-battle validation | Fold into stage 6 | run once or delete |
| #141 scope-budget rail | Keep separate | scope drift at the start of a task is not caught by the stopping rule of #143 |
| #143 bound review growth | Keep separate | review campaigns; absorbs #184 |
| #153 job owns its checkout | Keep separate | formation correctness |
| #173 coordinator pane per session | Close | idea only; its own comment narrows it to one coordinator |
| #184 slice-scoped review | Close into #143 | its trigger was refuted by the #143 measurement |
| #185 spread load across quotas | Close | guidance shipped; reopen with a measured imbalance |
| #218 token reduction | Fold into stage 0 | closes when tokens per response and the correction rate are posted |
| #233 review flow port | Keep separate | shipped slices still lack the effect measurement; narrow the issue to that |
| #282 wake idle parent | Keep separate | solved for a Claude lead only; a Codex lead has no Monitor (formation SKILL.md line 683); narrow to that |
| #284 fabricated user turn | Keep separate | detector correctness; stage 4 item 1 must be agreed there |
| #291 reality-check layer | Keep separate | narrow to the HOST and DRIFT probes this repository owns (comment 5524914790); stage 5 corrects the AgentShield claim |
| #292 worktree per session | Keep separate | adds entry and exit hooks; must fit the hook count limit |
| #293 off-net reachability probe | Keep separate | holds the REACH part split from #291 |
| #306 token lifecycle epic | Fold into stage 4 | its PostToolUse registration stays; closes when activation is confirmed on each host |
| #350 qclaim and Stop gate | Close | adds a plugin and an eighth Stop hook; its decision point passed without a result |
| #398 cross-host mailbox | Keep separate | active work |
| #436 Qwen as reviewer | Keep separate | small and active |

Totals: fold 6, close 9, keep separate 13.

## 5. Not verified

- Per-hook times on chichibu (stage 0).
- How often each advisory hint was followed.
- Whether `fabricated_user_turn_guard.py` writes state for an unlatched session.
- What the scrubber's `hooks.log` lines record.
- Whether `magi-battle` is pinned in `magi_protocol.py`.
- Which CLIs are still in use.
- The savings; all are estimates.

Reported separately, outside this plan: the reviewer found that after the HMAC
scrubber replaces the transcript file, lines appended through a file descriptor
opened earlier are lost from the current transcript. That is an existing defect
and needs its own issue.

## 6. Review findings and changes

| # | Finding | Change |
|---|---|---|
| 1 BLOCK | sync keeps old compound commands as external | new stage 1, before any removal, with the round-trip and restore tests |
| 2 BLOCK | deletion targets have live imports and pinned hashes | Deja, per-CLI magi copies and `portable.sh` removed from stage 6; magi bodies removed from stage 5; isolated-copy check added |
| 3 HIGH | project settings cannot replace global deny hooks | no deny-capable hook is moved; stage 2 checks 1–3 are the reviewer's reproduction |
| 4 HIGH | the scrubbers detect different things | merge dropped; log lines kept until classified; the lost-append defect reported separately |
| 5 HIGH | state override, Post transitions, lifecycle notification, `FORMATION_SELF` | override-aware test, all registrations kept, lifecycle and mailbox items dropped; stage 4 checks 1–3 |
| 6 HIGH | guard invariants; fallback copies; shared timeout | invariants listed in stage 3 with `test_guard_scanner_failclosed.py`; copies and prefix kept (stage 7); merge held |
| 7 MED | fork arithmetic; parallel hooks; `if` field | three quantities separated; `lib.sh` estimate withdrawn; dispatcher `dirname` is stage 7; `if` not used |
| 8 HIGH | #282, #291, #293, #141 closed too early | all four kept, narrowed as stated |
| 9 MED | merging is not completion | completion conditions added for #3, #118, #218, #233, #306 |
