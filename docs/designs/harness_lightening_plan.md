# Harness lightening plan

Date: 2026-12-22. Base: dev `93ad3e1`. Author: fable-lighten (planning worker on yoichi).
Status: plan only, revision 5, with the stage 7 amendment of 2026-12-23
(design, revision 4, 7a shadow / 7b switch, under review). Nothing here is implemented.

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

## 1. Summary

On chichibu one successful Bash tool call starts 19 harness hooks, which
consume 566 process IDs. Those counts repeat exactly between runs. Time does
not: with nothing changed, the summed process time of the 19 hooks measured
1,529, 2,034, 2,104 and 2,777 ms in four runs at load 32–48, and the session
waited 580–658 ms (hooks of one event run in parallel). One hook,
`bash_command_guard.sh`, took between 386 and 1,027 ms and runs `grep` 88
times, so it sets the wait almost alone.

The plan, in order:

1. Repair `sync_hooks_to_live.py` so that removing a hook from a manifest
   removes it from the live settings, and prove the round trip.
2. Unregister advisory hooks that only inject a hint.
3. Make `bash_command_guard.sh` test its patterns in one pass.
4. Trim always-injected text.
5. Delete code that nothing runs or imports.
6. Remove two `dirname` forks per hook from the dispatcher.
7. Run the checks of each tool event from one compiled library, one
   process start per event and matcher instead of one chain per hook;
   `sanada_autobackup.sh` keeps its own registration. First step: the
   whole `bash_command_guard.sh` is ported and run as a shadow with no live
   change (7a), then switched on Claude and Codex after zero mismatches
   (7b); the prototype there decides the language and whether a resident
   pair is ever needed (section 3, stage 7).

Recommended execution: stages 0 to 3, then measure load on chichibu again and
decide the rest from that figure. Stage 4 is independent of runtime. Stage 7
needs stage 1; its prototype can run once the design passes review.

Targets on chichibu. Counts are compared directly. Time is compared only as
the difference between old and new code run alternately in the same period,
because the unchanged baseline alone spans 1,529–2,777 ms:

| Metric per Bash call | Baseline | Target |
|---|---|---|
| Process IDs consumed | 566 | ≤ 380 |
| `grep` calls in `bash_command_guard.sh`, for the baseline sample command | 88 | ≤ 5 |
| Summed process time and parallel wait | 1,529–2,777 ms; 580–658 ms | paired median difference below zero by more than the spread of the paired runs |
| Global `CLAUDE.md` | 30,835 bytes | ≤ 20,000 bytes |
| Process IDs after stage 7 | 588 with the live prefix | set from stage 0's per-hook split (7.13) |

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

### Stage 1 — Make sync remove what a manifest removes

`build_settings` in `scripts/sync_hooks_to_live.py` (lines 231–274) treats a
live command as the harness's own only if it equals a current manifest command
or is a plain `[bash] script` path. The commands it wrote earlier are compound
(`test … || { … }; exec … harness-hook …`), so once their manifest entry
changes or disappears they are kept as external hooks. The reviewer showed the
effect: after deleting 13 registrations the live file still had 51 commands and
19 on a Bash call, the drift check could not parse 13, and removing the prefix
in a simulation left 26 commands, 13 of them duplicates, as did revert
followed by sync.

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
`test_cross_cli_canonical_root.py` at lines 233, 263–264 and 384. Stage 1's
fixture hook removes that coupling and must be merged first. When a hook file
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
  4. Stage 1's round-trip and per-CLI wiring checks pass with these removals.
  5. CI passes with the tests listed above moved or removed.
  6. Two weeks after the live deploy, the owner confirms that nothing was
     missed. Issue #3 closes on this observation, not on the merge.
- Rollback: revert and redeploy.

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

### Stage 5 — Delete what nothing runs or imports

Each row is the owner's decision; the default is deletion.

| Item | Size | What moves with it |
|---|---|---|
| `experiments/` | 33 files, 4,535 lines | not deletable as it stands: `formation` SKILL.md links to three of its reports (lines 153–154 and 191). Either those reports stay or the links are replaced first; the lines are not counted as a saving until then |
| Design documents for closed issues in `docs/designs/` | part of 11,053 lines | nothing, provided no test or script reads the file |
| `plugins/harness-craft` (#91) | 4 skills, 376 lines | its entry in `.claude-plugin/marketplace.json` (lines 39–43); `.agents/plugins/marketplace.json` has four plugins and does not list it; delete unless the pressure test is run |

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

- Expected saving: 376 lines for `harness-craft` plus the design documents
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

### Stage 7 — One entry per event, one compiled check library

Status: design, amendment of 2026-12-23, revision 4 after ultramagi round 2
(log: `docs/designs/harness_lightening_stage7_rounds.md`). It replaces the
section "Held — one process per event" (see "Held, superseded" below).
Owner decisions it follows: #479, the lead's briefing of 2026-12-23, and the
scope decisions relayed by the lead on 2026-12-23 (`req-471f8cd3`,
`req-78926ac6`).
Nothing is built before the design passes review; the first build is the
prototype in 7.2.

#### 7.0 Delivery: 7a shadow, 7b switch

Decision of 2026-12-23 (cinder-wren, relayed by the lead after round 2):
the guard is moved whole, in two steps. The earlier Phase 1 split (only the
text-only rules ported, the rest kept in a second registration) is
withdrawn; it caused round 2's causes 2, 4, 6 and 7.

| | 7a: shadow | 7b: switch |
|---|---|---|
| Live wiring | **not changed at all** | Claude and Codex: the guard's one registration becomes one entry line (no split, no skip flag) |
| What is ported | the whole decision of `bash_command_guard.sh`, its four embedded Python scanners included, into the library and one binary | nothing more |
| Kimi, Grok, agy | unchanged | unchanged (today's script, today's wiring) |
| `branch_policy_guard.sh` and other checks | unchanged | unchanged; later stages |
| Decided here | the language (7.3), from the prototype's measurements (7.2) | — |
| Entry condition | the design passes review | 7a's shadow shows zero decision mismatches over at least 2,000 real calls on chichibu, and the open items of 7b below are closed |

**What 7a ports.** Everything the guard decides on: the `SCRUBBED` and
`DEOBF` derivations, every `guard_match` rule, the credential-value scan on
the command and on body files, symlink target classification (the logic of
`credential_file_read_guard.sh --classify-path`, which the guard calls), the
`sops exec-env` target checks, the execution-output risks (`$TMUX`,
`systemctl`, `pkill -f`), the agy, Grok and Codex output shapes, and every
fail-closed path (`guard_scan_failed`, `refuse_tool`). agy is detected as
`lib.sh` `is_agy_hook` detects it, from the environment **and** from the
payload (round 2 cause 1).

**The shadow (7a).** Nothing live calls the new binary. A batch runner on
chichibu (and on yoichi, for the BSD and ugrep side of the oracle) reads the
Bash tool calls the CLIs already recorded: Claude transcripts under
`~/.claude/projects/` and Codex sessions under `~/.codex/sessions/`. For each
call it feeds the same hook input, in the call's recorded working
directory, to today's `bash_command_guard.sh` and to the binary, one after
the other, and compares:

- decision (allow, deny, ask), the reason text after normalization, and the
  output shape for the call's CLI;
- per call it appends one record to `~/.claude/state/harness-check/shadow.jsonl`:
  SHA-256 of the hook input, CLI, both decisions, the binary's rule ID, a
  hash of each reason, and match or mismatch. **No command text, no reason
  text, no path** is written: commands can hold credentials. A mismatch is
  found again through the session ID and tool-use ID, also in the record,
  in the CLI's own transcript, which the scrubbers already cover.

The shadow is used for nothing else: it never answers a CLI. Both sides run
with the hook log redirected to a scratch file, so `hooks.log` and every
other live state file stay untouched (gate G11). Both see the same file
system at replay time; this is not the file system of the original call,
so file-reading rules are compared on equal footing but on today's files.
Inputs the scrubbers have redacted reach both sides redacted; the
credential-value rule is therefore also covered by G4's corpora.

The prototype (7.2) measures, on the same inputs: process IDs, parallel
wait (wall time as the CLI would see it) and summed peak memory per call,
today's guard against the binary.

**7b.** On Claude and Codex the guard's registration is replaced by the
entry line of 7.4 for `core.pre.bash.guard`, with the registered timeout of
today and, on Claude, `onFailure: block`. The script stays the full guard
for Kimi, Grok, agy, sessions started before the switch, and rollback.
While those CLIs keep it, the rules exist twice; gate G10 keeps the two in
step, and the shadow keeps running on Claude and Codex transcripts against
the script after the switch. That exception ends when the last of the three
CLIs moves.

Open items that must be closed in the design before 7b (lead's condition):

- **A deny path independent of the binary on Codex** (round 2 cause 3).
  Answered in 7.4: the entry line, not the binary, owns the deadline. It
  reads the binary's answer with `read -t`; when the time is up it kills the
  binary and denies, whatever state the binary is in (hung, `SIGSTOP`ped,
  runtime wedged). Its deadline is 2 s before the CLI's, so the deny is
  written before Codex kills the registration. What remains is a CLI kill
  of the shell itself, which today's guard has too. Gate G12 proves it.
- **agy and Grok reading the shared `hooks.json`.** agy converts the same
  manifest; Grok can run Claude-compatible settings. On both, the entry
  line's first test, made in the binary from environment and payload as in
  7a, answers in their shape; on failure the shell tail gives the combined
  deny of 7.4 (gate G7, G12).

**Process count.** 7b replaces, per Bash call on Claude and Codex, the
guard's chain (the prefix, the dispatcher, `lib.sh`, one `grep` pipeline per
`guard_match`, up to four `python3` starts, `perl`, `sed`, `head`) with one
shell, one supervisor and one worker. The figure is measured in 7a, not
assumed here.

Sections 7.1–7.13 describe the whole stage. Where they name more than the
guard, Kimi, Grok, agy wiring or option B, they describe later stages, each
reviewed again before it is built.

#### 7.1 What changes

The load comes from the chain of process starts inside each hook, not from
the number of registrations. Section 2.2 counts 566 process IDs for the 19
hooks of one Bash call without the live command prefix and 588 with it; the
live wiring has the prefix, so 588 is the baseline here. How those IDs split
between the chain before each hook body (CLI shell, prefix `grep`,
dispatcher `readlink`, `cd`, `dirname`, `lib.sh`'s `mkdir`) and the bodies
(`grep`, `jq`, `sed`, `python3`) is not measured; stage 0's per-hook count
provides it before this stage starts.

This stage removes both parts, check by check:

1. **One library.** Each check this stage covers is written once, in one
   compiled library (Go or Rust, 7.3), built into one binary,
   `harness-check`.
2. **A check joins an entry only after it is ported.** Until then it keeps
   its own registration exactly as today. There is no path where the binary
   starts an unported script.
3. **One entry per entry key.** Each CLI registration for the ported checks
   is a thin shell line naming one entry ID. The key is plugin, event,
   matcher, registered timeout and `onFailure`, so no check gets a longer or
   shorter outer limit than today.
4. **The old script path stays as a stub** that runs that one check through
   the binary and denies on failure. Running sessions keep the commands they
   started with; out-of-scope events, direct callers
   (`bash credential_file_read_guard.sh --classify-path`) and old Kimi and
   Grok configurations keep working.
5. **Isolate mode is the fallback.** When the fast path fails, the binary
   runs each check in its own process: today's isolation of one process per
   hook, from the same library.
6. **Option B only:** a resident pair answers entries over a private socket.
   Whether B is built is decided by the prototype in 7.2.

**Not in this stage; their registrations stay exactly as they are:**

| Hook | Why it stays |
|---|---|
| `sanada_autobackup.sh` | owner decision: own registration, 12 s |
| `credential_scrub.sh` / `.py`, `credential_value_scrub.sh` / `.py` | they wait for the CLI to write the tool result (up to 600 s, `credential_value_scrub.py`), keep per-transcript state, answer `overwriteResult` on agy, and are imported by `kimi_session_scrub.py` and each other. Combining them would make one binary failure stop both. They move only in a later stage that migrates their importers with them |
| `fabricated_user_turn_guard.py` | answers `ask`, runs on PreToolUse, PostToolUse and PostToolUseFailure, is imported by `fabricated_user_turn_advisor.py`, and is registered fail-open; changing that is an owner decision (7.13) |
| UserPromptSubmit, SessionStart, Stop, SubagentStop, PreCompact hooks | once per turn or session; two walk the process tree (`identity_owner.sh`) |

Candidates for porting are the remaining PreToolUse, PostToolUse and
PostToolUseFailure hooks. Which of them are ported, in what order, and which
stay registered is the registry's content; the gates in 7.11 decide whether
a port is admissible, not this prose.

```mermaid
flowchart TD
  subgraph S7A["7a: shadow, live wiring unchanged"]
    TR["recorded Bash calls: Claude transcripts, Codex sessions"] --> RUN["batch runner (chichibu, yoichi)"]
    RUN -->|"same input, same cwd"| OLD["today's bash_command_guard.sh"]
    RUN -->|"same input, same cwd"| NEW["harness-check (whole guard ported)"]
    OLD --> CMP{"decision, reason hash, shape equal?"}
    NEW --> CMP
    CMP --> REC["shadow.jsonl: input hash, decisions, rule ID; no command text"]
  end
  REC -->|"0 mismatches over 2,000+ real calls"| SW["7b switch"]
  subgraph S7B["7b: Claude and Codex"]
    CLI["one Bash call"] -->|"one registration (onFailure: block on Claude)"| E["harness-check-entry (bash)"]
    E -->|"binary absent"| FULL["today's full guard, same input"]
    E -->|"stdin via here-string"| HC["supervisor + worker"]
    HC -->|"answer + COMPLETE length"| E
    E -->|"complete, length ok"| OUT["print the answer"]
    E -->|"read -t timeout, short, missing line"| DENY["deny: exit 2, or combined JSON on agy/Grok signals"]
  end
  K["Kimi, Grok, agy"] -->|"today's wiring"| FULL2["today's full guard"]
  HC -.->|"later, only if A is not enough (7.2)"| PAIR["option B (7.7)"]
```

#### 7.2 Two options and the prototype that chooses

| | A: one-shot binary per entry | B: resident pair |
|---|---|---|
| Per entry | shell + supervisor + worker | shell + client; pure checks run in a runner |
| Daemons | none | two per user, each with a watchdog |
| Extra parts | none | socket, peer check, slot locks, heartbeat, restart, version handshake, poison latch |
| Fallback | isolate mode | option A in the client, then isolate |
| What B saves over A | — | the worker start (one process per entry) and the binary's start-up work |

A is always built: it is B's fallback. 7a and 7b build A only. B is built
only if the prototype shows A is not enough and then that B is clearly
better. Rule from #479: if A is close to B, choose A.

**Prototype (part of 7a).** The whole `bash_command_guard.sh` decision,
after the design passes review. Variants run alternately (1, 2, 1, 2, …, or
1, 2, 3 when variant 3 is built) in the same period on chichibu with the
stage 0 paired script, at least 30 rounds each, with the same inputs (the
baseline sample, a denied credential read, a heredoc, an 8 KiB command, a
`sops exec-env` call, a body file):

1. the current bash guard through today's wiring, prefix included;
2. the 7b entry: `harness-check-entry` and the binary (option A, worker
   included), run by hand with the same hook input, no live wiring;
3. only if variant 2 is not enough: the resident pair (option B) and its
   client in place of the one-shot binary.

Variant 2 is **enough** when, per Bash call against variant 1, it uses fewer
process IDs, its median wall time is not higher by more than the spread of
the paired runs, and its summed peak RSS is not higher. Otherwise variant 3
is built and measured, and the lead decides with both results. The same
measurements, in both Go and Rust builds of the guard, decide 7.3.

Measured per call: process IDs, wall time of the entry as the CLI sees it,
and peak RSS summed over every process of the call; for B also the resident
RSS of both runners. A is "close" when its median wall time minus B's is
smaller than the spread of the paired runs and it uses at most two more
process IDs per call. Then A is chosen and B is not built. The prototype is
built in the one language 7.3 picks. Its decisions must already pass the
equivalence gate G4 (7.11), or the timing compares different work.

#### 7.3 Decision point: Go or Rust

| Criterion | Go | Rust |
|---|---|---|
| Start time of a small static binary | about 1–2 ms (owner figure, not measured here) | about 0.5–1 ms (not measured here) |
| Memory per process | runtime and GC, a few MB RSS | no runtime, about 1–2 MB RSS |
| Regex | `regexp`: RE2, linear, no lookaround or match-side backreference; `CompilePOSIX` gives leftmost-longest matching like `grep -E` | `regex`: linear, no lookaround or match-side backreference, leftmost-first only; `fancy-regex` backtracks and is not allowed |
| Build for linux/amd64, linux/arm64, darwin/arm64 from yoichi | `CGO_ENABLED=0 GOOS=… GOARCH=…`, no extra toolchain | needs a Linux linker on macOS (`cargo-zigbuild` or a container) |
| Kernel-enforced deadline | the runtime catches `SIGALRM`, so `alarm(2)` does not kill the process (os/signal documentation; not verified here); a deadline is a goroutine | `alarm(2)` with the default action kills the process even if every thread is stuck |
| Error handling for fail-closed | `defer`/`recover` per goroutine; an unchecked error compiles | `Result` must be handled to compile; `catch_unwind` per thread |
| Fatal errors that cannot be caught | concurrent map write, stack exhaustion; exit status 2 | stack overflow abort; `panic = abort` builds |
| Writing (codex) and reading (reviewers) | short, familiar to both | longer; the borrow checker slows small changes |

Neither language's exit status can carry a deliberate deny, because both
use small statuses for crashes; 7.4 removes exit status from the answer
path.

Recommendation: **Go**, for one-command cross-builds, `CompilePOSIX` for the
`grep -E` catalogs, and lower review effort. Given up: Rust's compile-time
error handling and a kernel-enforced deadline. The first is replaced by the
single policy package and gate G6; the second by the CLI's own `onFailure:
block` where it exists and is recorded per CLI in 7.6. The prototype
measures memory; if Go's summed RSS per Bash call exceeds today's, the
choice is reopened.

#### 7.4 Registry, entries and the entry line

**Registry.** `plugins/harness-core/checks/registry.json` lists every check
the binary carries and every entry: entry ID, plugin, event, matcher,
timeout, `onFailure`, the CLIs that use it, and per check its kind (deny,
ask, act, advisory), purity (no side effect but logging), whether it needs
the caller's process tree, and its budget. It is the record #118 asks for.
The overlay in `cross_cli_hooks.json` names check IDs instead of script
paths; the binary embeds both.

**Entry IDs are stable.** An ID is never reused for other checks. A retired
ID stays in the registry as retired; the binary answers it as an error, so a
deny-capable entry denies. An unknown ID is an error, never an empty allow.
Old sessions keep calling the IDs they started with and get the current
checks of that ID, as the dispatcher gives old commands the current script
today.

**Generated wiring.** 7a writes no wiring. In 7b the generator writes only
the guard's one registration in `plugins/harness-core/hooks/hooks.json`,
and the checkers learn the entry ID for that one entry; the Kimi and Grok
renderers are not touched. For the whole stage: one generator writes, from the registry: each plugin's
`hooks.json` entries; the Kimi and Grok registrations
(`render_kimi_hooks.py`, `install-grok-hooks.sh`); and the expected wiring
that `check_hook_wiring_drift.py`, `check_cross_cli_hooks.sh`,
`test_agy_hooks.py` and `test_codex_plugin_manifests.py` compare against.
Those tools stop parsing script names out of command text and compare entry
IDs, with event, matcher, timeout and `onFailure`, as stage 1's triples
with counts. They change in the same pull request as the first entry.

**The entry line (7b).** The registration runs one small bash file,
`plugins/harness-core/bin/harness-check-entry`, as
`bash "${CLAUDE_PLUGIN_ROOT}/bin/harness-check-entry" core.pre.bash.guard <deadline>`;
the CLI's shell `exec`s it, so it is the hook process. Only bash builtins
besides the binary. Shape:

```bash
id=$1 deadline=$2                       # deadline = registered timeout - 2 s
IFS= read -r -d '' in                   # whole hook input; builtin, no process
agy=0
[ -n "${ANTIGRAVITY_CONVERSATION_ID:-}" ] && agy=1
case $in in *'"toolCall"'*|*'"hookEventName"'*) agy=1 ;; esac   # may be agy (lib.sh prefilter)
[ -n "${GROK_SESSION_ID:-}${GROK_HOOK_EVENT:-}" ] && agy=1       # JSON-deny chassis
deny() {
  if [ "$agy" = 1 ]; then printf '%s\n' "$COMBINED_DENY_JSON"; exit 0; fi
  echo "harness-check failed; refusing tool execution" >&2; exit 2
}
B="$HOME/.local/bin/harness-check"; [ -x "$B" ] || B="$HOME/.claude/hooks/harness-check"
[ -x "$B" ] || exec bash "${CLAUDE_PLUGIN_ROOT}/hooks/bash_command_guard.sh" <<<"$in"
exec 3< <(exec "$B" entry "$id" --caller-ppid "$PPID" <<<"$in" 2>>"$HOME/.claude/state/hook_logs/harness-check.err")
IFS= read -r -t "$deadline" -u 3 first || deny          # "PID <n>", written first
IFS= read -r -d '' -t "$deadline" -u 3 out; rc=$?
[ "$rc" -gt 128 ] && { kill -9 "${first#PID }" 2>/dev/null; deny; }   # timed out
body=${out%$'\n'HARNESS-CHECK-COMPLETE *}
[ "$body" != "$out" ] || deny                           # no completion line
n=${out##*HARNESS-CHECK-COMPLETE }; n=${n%$'\n'}
LC_ALL=C; [ "${#body}" = "$n" ] || deny                 # truncated or padded
printf '%s\n' "$body"; exit 0
```

- **Deadline owned by the shell.** The binary's own deadline still applies,
  but the deny no longer depends on it: whatever the binary does (hang,
  `SIGSTOP`, runtime wedge, Go's `SIGALRM` handling), `read -t` returns and
  the shell denies 2 s before the CLI's timeout. This is the deny path
  independent of the supervisor that 7b requires on Codex (round 2
  cause 3). Gate G12.
- **Binary absent.** The entry runs today's full guard on the same input:
  the one-process-per-hook fallback, which also covers a host whose
  checkout (Codex reads `hooks.json` from it) is ahead of its binary.
- **Completion line.** It carries the answer's byte length. The supervisor
  writes it only after it has parsed and re-serialized the worker's answer;
  the shell checks the length, so a truncated, padded or empty answer
  denies (round 2 x2-3).
- **Deny shape on failure.** Claude and Codex: stderr and exit 2. When the
  environment or the payload prefilter says agy, or the environment says
  Grok: `COMBINED_DENY_JSON`, one object that carries both
  `hookSpecificOutput.permissionDecision: "deny"` and `decision: "deny"`,
  with exit 0. The prefilter can be triggered by command text on Claude or
  Codex, so the combined object must also be a deny there; gate G12 proves
  it on each of Claude, Codex, agy and Grok before 7b, and 7b does not ship
  if any of them does not deny on it.
- The binary's deliberate deny is a JSON answer in the CLI's shape plus the
  completion line and exit 0, the contract `lib.sh` `emit_deny` uses today,
  with agy detected from environment and payload as `is_agy_hook` does.
- The binary's stderr goes to a log, never to the CLI: on exit 2 Claude
  would feed it to the model.
- On Claude the entry carries `onFailure: "block"`, as both
  `credential_file_read_guard.sh` registrations do today (#364). The test in
  `test_audit0803_guard_holes.py` that asserts this by script name is
  changed to assert it per entry ID.
- The entry ID is a fixed safe token, so no matcher text reaches the shell.
- If `harness-check-entry` itself is missing, the CLI's shell fails to start
  it; this is the exposure today's guard has when its script is missing.

**Binary locations.** Deploy installs one verified binary at
`~/.local/bin/harness-check` and `~/.claude/hooks/harness-check`, and for
agy into each installed plugin's `bin/`. With `~/.local/bin` missing (stage
6), the second copy still denies. agy keeps today's per-hook wiring until
gate G7 shows its converter installs and runs the binary. 7a installs
nothing into live paths (the shadow runs the binary from a scratch
directory). 7b installs only the two `~/` copies, on hosts that run Claude
or Codex.

**Stubs.** Each ported script keeps its path as a stub of a few lines: it
runs `harness-check run-one <check-id> "$@"` with the same capture and
failure tail, so `--classify-path` and its exit codes are served by the
library. Stubs are removed only in a later stage, after every CLI's wiring
is confirmed to hold no reference to them. 7a and 7b have no stub:
`bash_command_guard.sh` stays the full script, since three CLIs, old
sessions and the binary-absent path still run it.

**Per CLI.**

| CLI | Wiring |
|---|---|
| Claude | `sync_hooks_to_live.py` writes the generated entries; stage 1's record removes the per-hook registrations they replace |
| Codex | reads `hooks.json` natively and runs each line with `$SHELL -lc`; the login shell per entry is counted in the measurement |
| Kimi, Grok | 7a, 7b: unchanged (the overlay and installers keep naming `bash_command_guard.sh`, which runs in full). Grok, when it runs Claude-compatible settings, also meets the 7b entry, which answers in Grok's shape (G12). Later: the installers write the generated entries for the checks the overlay selects, stamped with the chassis; Kimi's expected-count check counts generated entries |
| agy | 7a: unchanged. 7b: the converted manifest runs the entry, which detects agy from environment and payload and answers in agy's shape, or runs today's full guard if the binary is absent (G7, G12). Later: per-hook wiring until agy is ported, then the converted entries |

#### 7.5 Inside the binary

- **Supervisor.** The process the entry line starts. It arms its deadline
  first, then reads stdin in a goroutine; the deadline is the entry's
  timeout minus 2 s, the margin the bash guard uses. It never parses the
  input. It starts one worker and merges what the worker reports.
- **Worker.** A second process of the same binary. It runs the checks of the
  entry in parallel, each in its own goroutine with `recover`, its own
  budget, and request-scoped input. It reports "started" and then the result
  of each check to the supervisor.
- **Isolate mode.** If the worker dies, the supervisor starts one process per
  check that had not started, with the time left. A check that started is
  never run twice (act checks have side effects); if it has no result it is
  a failure under 7.6. Isolate mode is never deleted, and is forced for all
  entries by `~/.claude/state/harness-check/mode` containing `isolate`.
- **Merge.** Per CLI shape, in registry order. PreToolUse: deny over ask
  over context; reasons joined. A check written as stdout reason with exit 2
  today (`check_zsh_reserved_vars.sh`, `check_psycopg_placeholders.sh`) or
  as stderr with exit 2 (`refuse_tool`) is a deny in its port. PostToolUse
  and PostToolUseFailure: contexts in order, and a check's exit-2 feedback
  (`vastai_create_followup_check.sh`) stays feedback. No check in an entry
  replaces the tool result (both scrubbers stay registered on their own).
- **Budgets.** Each check keeps its own limit; checks run in parallel as
  hooks do today, so the wait is still the slowest check of the entry.

#### 7.6 Failure outcomes

The policy is one package of the library; nothing else chooses an outcome.

| Failure | Deny or ask check | Act check | Advisory |
|---|---|---|---|
| check panics or returns an error | deny | logged; not retried | pass |
| check exceeds its budget | deny | logged; not retried | pass |
| worker dies | isolate for checks not started; started ones as "error" | same | same |
| supervisor fails or hangs, binary wrong architecture, partial, padded or unterminated answer, deadline of the entry line passed | entry line denies (7.4) | not run, logged by the entry line's error log | entry line passes |
| binary absent | today's script runs on the same input (7b: the guard) | same | same |
| CLI kills the entry at its timeout | Claude: `onFailure: block`; Codex, Kimi, Grok, agy: the tool runs, as today for any killed hook | not run | not run |

The last row is the residual that the entry line's own deadline (2 s
before the CLI's, enforced by `read -t` in the shell, not by the binary) is
there to prevent. Today's per-hook wiring has the same exposure on
those CLIs. Gate G8 records, per CLI, what a killed hook does.

An entry holds act checks only if they are ported and safe to skip on
failure: none of the act hooks the plan protects (Sanada, both scrubbers)
is in an entry.

#### 7.7 Option B: the resident pair

Built only if 7.2 chooses it.

- **What runs where.** Runners run only checks the registry marks pure. Act
  checks, and checks that prove identity through the caller's process tree
  (`pr_receipt`, `mailbox_unread_advisor` through `formation inbox`), run in
  the client by option A. So nothing a runner abandons can write later, and
  no identity proof leaves the caller's process tree.
- **Slots.** Exactly two, A and B. Each has its own socket and its own lock
  file in `~/.claude/state/harness-check/run/`. A runner takes its slot's
  `flock` without waiting at start; if it cannot, it exits at once. Locks
  are never handed over: a restarter first takes the peer slot's lock, which
  proves no live holder, releases it, and starts a new runner that takes it
  itself (if another starter won in between, the new one exits).
- **Socket.** Before sending anything the client checks: the directory is
  owned by its uid, mode 0700, not a symlink; the socket file is a socket,
  owned by its uid, mode 0600, not a symlink; after connecting, the peer uid
  is its own (`SO_PEERCRED` on Linux, `getpeereid` on macOS). The runner
  checks the client's uid the same way. The request carries the caller's
  environment and directory; checks read only those, and a lint gate (G6)
  rejects `os.Getenv`, `os.Getwd` and `os.Chdir` in check packages.
- **Selection.** Random first slot. The client waits at most 150 ms for the
  handshake. If a slot refuses, is stale, stays silent or drops the
  connection at any point, the client marks it suspect for 10 s and tries
  the other; checks still without a result then run by option A in the
  client, with their time reserved from the start (each check's budget is
  counted from the client's own start, and the client gives up on runners
  early enough to run them). Results already received are kept; a deny
  already received stands.
- **Version handshake.** Each request carries the client's build ID, the
  hash of every source file, the registry and the overlay. A runner with
  another ID answers "stale" without running anything and re-executes
  itself from the installed binary.
- **Liveness by response.** The request loop and the watchdog are separate;
  the watchdog runs on its own locked OS thread. Each writes its own
  timestamp to the slot's state file. Every second each watchdog sends its
  peer a real request through the socket and reads both peer timestamps.
  The peer is hung when the ping is unanswered for 3 s or either timestamp
  has not advanced for 3 s; a `SIGSTOP`ped runner is hung by this rule.
  Then: `SIGTERM`, 1 s grace, `SIGKILL` to the peer's process group, take
  the peer's lock, release, start a new peer.
- **One restart owner.** The peer watchdog restarts; the per-user launchd
  agent or systemd user unit only starts a slot that is not running at login
  or after both have exited. Both read the same restart history and latch
  in `~/.claude/state/harness-check/run/state.json` under its own `flock`,
  and both obey the backoff and the latch.
- **Restart delay.** `min(60 s, 0.5 s × 2^k)` times a random factor between
  0.5 and 1.5, k being the restarts of that slot in the last 10 minutes.
  Worst case from hang to a serving runner at k = 0: 1 s probe interval +
  3 s detection + 1 s grace + 0.75 s delay + start-up, under 7 s.
- **Poison latch.** Five restarts across both slots within two minutes, each
  following a request, set the latch (reason, time, build ID). Clients skip
  the runners and use option A; nothing restarts them. A new build ID or
  `harness-check runner reset` clears it. Creating the latch file is the
  manual switch.
- **Stray and old processes.** Each start records slot, process ID, build ID
  and generation. Every 30 s each watchdog stops any runner process of the
  user that holds no slot lock, and its peer if the peer's build ID differs
  from the installed binary. No client accepts an answer from another build
  meanwhile (handshake).
- **Both stopped.** If both runners are stopped, nothing restarts them until
  they continue or are killed; every call uses option A after two 150 ms
  attempts, then without attempts while both are suspect.

#### 7.8 Session state and environment

- **State files.** Ported checks read and write the same paths, names and
  contents. Locks use `flock`, which excludes between goroutines of one
  process; `fcntl` record locks do not and are not used.
- **Caller process.** Today a hook is `exec`ed by its shell, so `$PPID` in
  the hook is the CLI. The entry line passes its own `$PPID`, the same
  value, as `--caller-ppid`; ported checks use it for the `ppid-` session key
  of `fat_output_advisor.sh`, `negative_claim_advisor.sh` and
  `mailbox_unread_advisor.sh`. Checks that read `$PPID` are not admissible
  to an entry unported (they are not, by 7.1 rule 2).
- **Identity proof.** Under option A the worker is a descendant of the
  caller's shell, so `formation`'s process-ancestry proof walks up to the
  pane as it does today. Under option B such checks run in the client.

#### 7.9 Pattern rewrite

Rules, applied to every pattern of every ported check:

- `grep -E`, `sed -E` and other POSIX ERE patterns: Go `CompilePOSIX`
  (leftmost-longest). If Rust is chosen, each alternation whose match span
  could differ under leftmost-first is rewritten and listed.
- Python `re` patterns on `str`: `\w`, `\d`, `\s` mean their Unicode classes
  and are written as such; `\Z` becomes `\z`; `$` before a final newline is
  written out.
- Lookaround and match-side backreferences are rewritten as a match followed
  by a check in code.

The inventory is generated, not written here: gate G3 extracts every
pattern of a check (including the four embedded Python programs of
`bash_command_guard.sh` and `guard_heredocs.py`) and fails if any pattern
has no recorded translation. Round 1 found by hand
`bash_command_guard.sh:723, 774`, `guard_heredocs.py:13`,
`check_psycopg_placeholders.sh:85, 103`; that list is not authoritative. The two guard hits are inside the embedded Python of `classify_execution_output_risks`; 7a ports that scanner, so both are rewritten under the rules above. Perl (`SCRUBBED`), the `sed` fallback when perl is absent, and `grep -E`'s per-line matching are part of the guard's semantics and are reproduced as such; G4 runs on a GNU-grep host and on a BSD/ugrep host, and a decision that differs between the two hosts today is recorded as a host difference, not as a port mismatch.

#### 7.10 Build, distribution and update

- Binaries are not committed. A pinned toolchain builds the three targets on
  yoichi with `-trimpath`, so another host reproduces the hash. They are
  published as assets of a GitHub release named by build ID; their SHA-256
  values are committed in `plugins/harness-core/checks/dist.sha256`.
- Hosts and targets: chichibu linux/amd64, talisker linux/amd64, mars
  linux/amd64, laddie darwin/arm64, yoichi darwin/arm64, taketsuru
  darwin/arm64, supernova linux/arm64. Gate G9 re-reads each host's
  `uname` before its deploy.
- Every deploy path (Claude sync, Kimi and Grok installers, Codex refresh,
  agy install) first installs and verifies the binary (hash against
  `dist.sha256`, `--identity` build ID against the checkout's) and aborts
  before writing any entry if that fails. A host whose binary cannot be
  installed keeps its per-hook wiring.
- Option B: after the install, deploy runs `harness-check runner reload`;
  until both runners answer with the new build ID, clients get "stale" and
  use option A.

#### 7.11 Gates (executable, part of the build)

Enumerable detail lives in these checks, not in this document.

- **G1, admission.** A check may enter an entry only if: it is ported; its
  script path has a stub; every direct caller and importer found by a
  repository-wide search is served by the stub or migrated in the same pull
  request; it is not on the "stays" list of 7.1. 7b form: the only
  admissible check is the whole guard; every rule and fail-closed path of
  the script has a rule ID in the library (a generated list, compared both
  ways).
- **G2, wiring.** For each CLI, the generated registrations equal the
  expected ones by entry ID, event, matcher, timeout and `onFailure`, with
  counts; every deny-capable Claude entry has `onFailure: block`. 7b
  form: on Claude and Codex the guard's registration is replaced by one
  entry and nothing else changes; the Kimi and Grok renderings and the
  `cross_cli_hooks.json` overlay are byte-identical to before.
- **G3, patterns.** Every pattern of a ported check has a recorded
  translation (7.9).
- **G4, equivalence.** A differential runner executes the pinned old
  script and the port on the same inputs and compares the normalized
  decision, reason, per-CLI output, exit status and state change. Inputs:
  the guard tests (`test_cross_cli_guard.sh`,
  `test_guard_scanner_failclosed.py`, `test_audit0803_guard_holes.py`),
  `fp_corpus`, `pi_corpus` through an adapter that feeds its cases as
  commands, the hippocampus-mcp#297 reproduction sets fixed by source and
  revision, every path of `branch_policy_guard.sh` (commit and push, agy
  directory, `cd` in the command, `dev` present or absent, `main` ahead of
  `dev`), and generated inputs (non-ASCII, trailing newlines, long lines,
  nested heredocs). The guard is compared on `SCRUBBED`, `DEOBF` and the raw
  input scan. A corpus that has not been run is reported as not run, never
  as passed. 7a/7b form: the full script against the binary, on both a
  GNU-grep and a BSD/ugrep host; the `branch_policy_guard.sh` paths are
  left for its own stage.
- **G5, failure injection.** For each check in turn: panic, error, hang past
  its budget, malformed output, and exit status 2 from the binary. That
  check gives the 7.6 outcome, every other deny check in the same call still
  denies its own sample, and the next call is normal.
- **G6, policy.** Outcomes are chosen only by the policy package; check
  packages do not read process environment or directory.
- **G7, agy.** The converted manifest runs the binary from the installed
  plugin directory, and a guarded `run_command` is denied with the binary
  missing. 7b form: the converted manifest runs `harness-check-entry`; a
  guarded `run_command` is denied with the binary present, absent, killed
  and hung, and with `ANTIGRAVITY_CONVERSATION_ID` unset (payload-only
  agy).
- **G8, killed hook.** Per CLI, an entry killed at its timeout: Claude
  blocks; for the others the result is recorded, not assumed.
- **G9, deploy order.** A deploy whose binary is missing or fails
  verification writes no entry.
- **G10, two copies in step (7b until the last CLI moves).** Any pull
  request that changes `bash_command_guard.sh`, `lib.sh`,
  `credential_patterns.sh`, `credential_file_read_guard.sh` or the library's
  guard package runs G4; it fails if any decision differs.
- **G11, 7a changes nothing live.** Before and after a 7a deploy and a
  shadow run: the live settings of every CLI, every plugin's `hooks.json`,
  the installed hook scripts, `~/.local/bin` and `~/.claude/hooks` are
  byte-identical, and under `~/.claude/state/` only
  `harness-check/shadow.jsonl` changed; the shadow record holds no field
  other than those 7.0 lists.
- **G12, the entry line (before 7b).** On bash 3.2 (macOS) and bash 5:
  the binary hung, `SIGSTOP`ped, killed, absent, writing no PID line,
  truncated, padded or without the completion line all deny before the
  registered timeout; stdin reaches the binary and the fallback script
  intact; `COMBINED_DENY_JSON` is a deny on Claude, Codex, agy and Grok,
  each recorded from a real run.

#### 7.12 Acceptance tests

Run in scratch `HOME` and temporary directories, never against live
settings. G1–G12 pass, and (7a and 7b run T1, T2, T8, T19 and T20 for the
guard entry on Claude and Codex):

- **T1, the held condition.** G5 for every check of every entry, on Claude,
  Codex, Kimi, Grok and agy (7b: Claude and Codex).
- **T2.** Binary missing, wrong architecture, killed at start, partial
  answer, answer without the completion line: every deny-capable entry
  denies (JSON on agy and Grok), pass-only entries pass.
- **T3.** Old wiring, new tree: a per-hook command from before the stage,
  with the script now a stub, still denies its sample on every CLI.
- **T4.** Worker killed mid-call: checks not started run in isolate mode,
  started act checks are not repeated.
- **T5.** With `~/.local/bin` removed, a guarded command and a commit on
  main are denied, and the Sanada backup and both scrubbers act through
  their own registrations.
- **T6.** The registrations of Sanada, both scrubbers and the fabricated
  user turn guard (event, matcher, command, timeout, `onFailure`) are
  identical before and after, on every CLI.
- **T7.** Session state: replaying a recorded tool sequence of two sessions
  gives the same state transitions as the old hooks, comparing content with
  times and inode numbers normalized; the `ppid-` keys equal the CLI's
  process ID.
- **T8.** Measurement: process IDs, wall time and summed RSS per Bash call,
  old and new run alternately on chichibu (stage 0 procedure).

- **T19 (7a).** G11, and the shadow over at least 2,000 real chichibu
  calls reports zero decision mismatches before 7b starts.
- **T20 (7b).** With the binary missing, killed, hung or answering without
  the completion line, every deny sample of today's guard test set is
  denied on Claude and Codex, and `bash_command_guard.sh` itself is
  byte-identical to before.

Whether every CLI has the same protections today (the former T19–T21) is
tracked in #489, outside this stage's acceptance.

Option B adds:

- **T9.** Kill one runner, before and after the handshake: calls succeed;
  checks still open run by option A within the deadline.
- **T10.** `SIGSTOP` one runner: calls succeed within the deadline; the peer
  replaces it within 7 s.
- **T11.** Kill both at once: watchdogs, units and clients race; afterwards
  exactly one process holds each slot, and the lock of each slot can be
  taken by nobody else.
- **T12.** `SIGSTOP` both: every call uses option A and deny still works.
- **T13.** Only the watchdog thread hung (test hook): requests are answered;
  the peer replaces the runner.
- **T14.** One input that crashes the runner: both crash, the client
  finishes by option A, the fifth restart sets the latch, later calls skip
  the runners; a new build ID clears it.
- **T15.** A third runner started by hand exits at once and changes nothing.
- **T16.** An old-build runner left running is stopped within 35 s, and no
  client accepts its answer meanwhile.
- **T17.** A socket or directory owned by another uid, with group or other
  bits, of the wrong file type, or a symlink, is refused before any byte is
  sent, on both slots and on the runner side. Run as a real second user in a
  CI container; on hosts, by a test hook that fakes the peer uid.
- **T18.** Two concurrent requests with different environment and directory
  each see their own.

#### 7.13 Expected saving, rollback and open decisions

**Saving.** Only an estimate until stage 0 gives the per-hook split. Per
Bash call after the hot-path ports: 10 entry lines on the current split,
each a shell, a supervisor and a worker (about 30 process IDs; about 20
under option B), plus the unchanged registrations: Sanada, both scrubbers,
the fabricated user turn guard twice, each with its prefix and body, plus
the `git` calls the ported checks keep. The target set in section 1 is
written against measured figures once stage 0 has them.

7b's saving is the guard's chain (prefix, dispatcher, `lib.sh`, one `grep`
pipeline per `guard_match`, up to four `python3` starts) replaced by one
shell and the binary's two processes. 7a measures it; 7b does not start if
the "enough" rule of 7.2 fails.

**Rollback.**

- 7a: nothing live to roll back; stop the shadow runner.
- 7b: revert the pull request that changed `hooks.json` and redeploy
  Claude and Codex; the guard's registration returns to the full script,
  which never stopped carrying every rule. Kimi, Grok and agy need nothing.
- Runtime, no deploy: write `isolate` to the mode file (each check in its own
  process) or create the latch (option B off).
- One check: its pull request is reverted alone (one check per pull
  request); its registration returns, its stub becomes the script again.
- Whole stage: `git revert` of the stage's pull requests and redeploy every
  CLI with stage 1's saved state, comparing wiring as G2 does.

**Order.** Stage 1 first; then the registry, generator and checkers (G2)
with no check moved; then the prototype; then ports one per pull request,
the bash guard first. Stage 3 stays live until the guard's port deploys, and
its old-versus-new comparison is reused by G4.

**Stages after 7b** (each designed and reviewed before it is built; until
it ships, today's script keeps protecting what it covers):

| Stage | Content | Protected until then by |
|---|---|---|
| 7c | `branch_policy_guard.sh`, then the other PreToolUse/PostToolUse candidates, one per pull request | their own registrations, unchanged |
| 7d | Kimi and Grok wiring (generated entries, installers, overlay) | today's installers and scripts, unchanged |
| 7e | agy wiring (binary in the plugin `bin/`, converted entries) | the 7b entry's binary-absent fallback to today's guard |
| — | option B | built only if the measurement of 7.2 says so |

**Relation to stages 2, 6 and #118.** Stage 2's deletions stand; a ported
advisory costs about nothing per call, which removes the cost argument for
the "owner decides" group. Stage 6 still applies to everything that runs
through the dispatcher. The "Keeping it light" assertion counts entries per
event and matcher; a new check is a registry line. #118 asks, for each hook,
which bundle owns it, where its source of truth is, which adapter registers
it, when it is active, whether it fails open or closed, its timeout, and its
contract test. The registry records exactly that, and entries stay per
plugin so the bundle split #118 proposes can move checks between plugins
without changing the runner. This stage does not split `harness-core`; it
gives the split one place to read from.

**Not verified.**

- Go and Rust start time and memory on these hosts; neither toolchain is
  installed on yoichi.
- Go's handling of `SIGALRM` on these hosts.
- Whether agy's converter copies the binary into the plugin directory (G7).
- Whether chichibu (WSL2) runs a systemd user session.
- What a killed hook does on Codex, Kimi and Grok today (G8).
- The per-hook split of today's 588 process IDs.

**Owner decision.** Whether `fabricated_user_turn_guard.py` should become
fail-closed like the other deny checks. This stage leaves it as it is.

### Held, superseded — one process per event

Revision 5 held this because combined guards would share one timeout and a
slow Sanada backup would take every other deny with it. Stage 7 answers
both points: Sanada keeps its own registration and 12-second timeout, and
every check in an entry has its own budget, with the failure-injection test
(T1, gate G5) as the condition the hold named.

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
| #91 pressure-test craft skills | Fold into stage 5 | the test is the condition for keeping `harness-craft` |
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
| 5 LOW | `harness-craft` is in one marketplace file; `experiments/` is referenced | corrected; `experiments/` not counted |

Fourth review (`1d97cce`, REVISE).

| # | Finding | Change |
|---|---|---|
| 1 HIGH | event and command do not identify a registration | stage 1 matches event, matcher and command with counts, in the record, the migration, the drift check and the restore comparison; checks 5–7 and 9; external arguments masked |
| 2 MED | the deployment record must travel with the settings | record saved and restored with the settings, including the no-record state; check 8 |
| 3 MED | `grep` count of 4 is not reachable | breakdown 84 + 3 + 1 stated; target 5 for the baseline sample, measured with the pre-checks |
