# Harness lightening plan

Date: 2026-12-22. Base: dev `93ad3e1`. Author: fable-lighten (planning worker on yoichi).
Status: plan only. Nothing here is implemented.

## 1. Summary

One Bash tool call starts 19 harness hooks. On yoichi they take about 700 ms of
process time and fork about 310 child processes. A single hook,
`bash_command_guard.sh`, accounts for 186 ms and 88 `grep` calls of that; on
chichibu the same hook takes 408–479 ms. Six of the 19 hooks serve one project
or give advice that no later step depends on.

The plan removes work in this order: unregister hooks that do not need to be
global, make the one expensive guard cheap, stop per-tool-call Python starts,
trim always-injected text, delete duplicated code, then thin the shared
preamble. Merging hooks into one process per event is held back as an optional
last stage, to be done only if the earlier stages miss the target.

Recommended execution: do stages 0, 1 and 2, then measure load on chichibu
again and decide the rest from that figure. Stage 3 follows if more is needed.
Stage 4 is independent of runtime and can be done at any time. Stages 6 and 7
are not expected to be needed.

Target after stages 1–4 and 6, measured on yoichi with the method in section 2:

| Metric | Now | Target |
|---|---|---|
| Hooks per Bash call | 19 | ≤ 10 |
| Summed hook time per Bash call | 702 ms | ≤ 300 ms |
| Forked processes per Bash call | 308 | ≤ 100 |
| Global `CLAUDE.md` | 30,837 bytes | ≤ 20,000 bytes |

## 2. Baseline

### 2.1 How it was measured

- **Hook inventory.** Parsed `~/.claude/settings.json` on yoichi and each
  `plugins/*/hooks/hooks.json`. The live file holds the union of the four plugin
  manifests plus two external hooks (`qwen4-auto --hook`, `session_end_ingest.sh`).
- **Hook time.** Each live hook was run 7 times through
  `plugins/harness-core/bin/harness-hook` with a sample payload for its event
  and matcher; the figure is the median of runs 2–7. `HOME` pointed at an empty
  scratch directory and `TMUX` was unset, so no live mailbox, memory or settings
  were touched. Sample Bash command: `git status --short && ls -la | head -20`.
- **Fork count.** One extra run per hook with a `PATH` directory of logging
  shims for 50 common commands (`jq`, `grep`, `sed`, `python3`, `git`, …).
  Shell builtins and absolute-path calls are not counted.
- **Wrapper cost.** The `test … && grep -Fqx …` prefix that every live hook
  command carries was timed alone: 3.3 ms and 2 processes (`sh`, `grep`) per hook.
- **chichibu figures.** Supplied by cinder-wren: `hooks.log` line counts per
  hook, and five timed runs of `bash_command_guard.sh` at load average 18 on 32
  cores. `hooks.log` records only hooks that write to it, so it is not a count
  of all hook starts.
- **Tokens.** First-response `usage` from the session transcripts on yoichi.
  Text sizes use bytes; token figures for text are estimates (ASCII characters
  ÷ 4 plus one token per non-ASCII character).

Limits of these numbers: the scratch `HOME` makes every hook take its "nothing
to do" path, so the times are lower bounds. Claude Code may run the hooks of
one event in parallel, so wall time per tool call is less than the summed time;
the summed time and fork count are what drive load. yoichi is an Apple-silicon
Mac; the one hook timed on both hosts was 2.3 times slower on chichibu.
`ghost_inject.sh`, `recent_topics_inject.sh`, `install-cache-safe-entrypoints`
and the two external hooks were not measured with live state. Codex, Kimi and
Grok sessions were not measured.

### 2.2 Runtime cost per event (yoichi, live wiring)

| Event | Hooks | Summed time | Forks |
|---|---|---|---|
| One Bash call (PreToolUse 10 + PostToolUse 9) | 19 | 702 ms | 308 |
| One Edit/Write call (6 + 4) | 10 | 268 ms | 91 |
| One Read call (2 + 4) | 6 | 188 ms | 46 |
| UserPromptSubmit (harness hooks only) | 5 | 119 ms | 57 |
| Stop | 7 | 174 ms | 42 |
| SessionStart (8 of 9 measured) | 8 | 153 ms | 65 |

Add 2 processes and 3.3 ms per hook for the wrapper prefix (38 processes per
Bash call). Total registered hook commands in the live file: 53.

Hooks that dominate a Bash call:

| Hook | Time | Forks | Note |
|---|---|---|---|
| `bash_command_guard.sh` | 186 ms (chichibu 408–479 ms) | 103 | 88 are `grep`: one `echo … \| grep -qE` per catalog pattern |
| `sanada_autobackup.sh` | 60 ms | 37 | 11 `sed`, 6 `awk` for a command that deletes nothing |
| `credential_scrub.sh` | 46 ms | 11 | PostToolUse, almost every tool |
| `pr_receipt.sh` | 40 ms | 8 | starts Python on every Bash call |
| `credential_value_scrub.sh` | 37 ms | 24 | second scrubber on the same output |
| `fabricated_user_turn_guard.py` | 30 ms × 2 | 4 × 2 | Python start before and after every tool call |
| `context_lifecycle.py` | 27 ms | 4 | Python start after every tool call |

A hook that does nothing still costs 9–25 ms: the dispatcher starts `bash`,
which starts `bash` or `python3`, and `lib.sh` runs `dirname` four times,
`mkdir`, and `jq` two to four times before the hook's own logic.

chichibu `hooks.log`, last 7 days (lines written, not starts):
`credential_scrub` 12,993; `bash_command_guard` 7,374; `credential_value_scrub`
2,160; `sanada_autobackup` 1,971; `credential_leak_followup` 1,526;
`admission_reminder` 559; `autorotate` 178; `pg_rotation_propagation_guard` 138;
`branch_policy_guard` 28. Over the whole log, `credential_scrub` wrote 323,653
of 370,761 lines (87%).

### 2.3 Context cost

| Item | Measured | Note |
|---|---|---|
| First-response prompt, plain session in this repo | 23,986–24,076 tokens | three transcripts on yoichi |
| First-response prompt, this planning session | 54,166 tokens | more MCP servers and skills listed |
| Global `~/.claude/CLAUDE.md` | 30,837 bytes, 240 lines, ≈ 9,000 tokens | was 22,327 bytes on 2026-07-27 after the #163 trim: +38% |
| Largest `CLAUDE.md` sections | distilled rules 9,532 B; topology 4,406 B; Sanada 2,926 B; SOPS 2,785 B; security context 2,605 B | |
| Repo `AGENTS.md` | 11,327 bytes, ≈ 3,400 tokens | read by Codex sessions in this repo |
| Skill descriptions listed each session (10 user skills) | ≈ 1,400 tokens | |
| `formation` SKILL.md body | 1,318 lines, ≈ 19,000 tokens | loaded on each invocation |
| `dual-magi-review` SKILL.md body | 1,132 lines, ≈ 17,800 tokens | loaded on each invocation |
| `ultramagi` SKILL.md body | 438 lines, ≈ 8,300 tokens | loaded on each invocation |
| SessionStart hook output (scratch `HOME`) | 1,707 bytes | `temporal_anchor` 1,014 B + `context_lifecycle` 693 B |

Issue #218 reports that tool results are 76.1% of inflow and reminders and task
notifications 16.5%. Those shares were not re-measured here.

### 2.4 Code and document surface

| Area | Files | Lines |
|---|---|---|
| Whole repo (tracked) | 567 | 127,768 |
| Tests (`plugins/*/tests`, `scripts/tests`) | 164 | ≈ 41,000 |
| `plugins/harness-magi-codex/scripts` | 29 | 15,945 |
| Hooks (all plugins) | 64 | 12,608 |
| `docs/` (of which `docs/designs` 11,053) | 78 | 18,230 |
| `plugins/harness-formation/bin` | 13 | 6,960 |
| `plugins/harness-kimi` | 37 | 5,848 |
| `experiments/` | 33 | 4,535 |

Duplication found:

- `lib/portable.sh` exists three times with identical content (core, formation, rails).
- `~/.claude/hooks/` holds 61 copied hook files; 60 are byte-identical to the
  repo. Every live hook command names both the copy (fallback) and the
  dispatcher path.
- The magi skills exist per CLI: `dual-magi-review` 1,132 / 362 / 160 lines,
  `ultramagi` 438 / 314 / 106, `magi` 180 / 68 / 84, `bug-hunt` 190 / 134
  (harness-magi / harness-magi-codex / harness-kimi).
- Four per-CLI hook documents (`agy_hooks.md`, `codex_hooks.md`,
  `grok_hooks.md`, `kimi_hooks.md`, 825 lines) plus `CLAUDE_HARNESS_DISTILLED.md`
  (496 lines), two READMEs and `AGENTS.md`. Overlap between them was not audited
  line by line.
- `CLAUDE.md` states the Sanada backup rule twice (its own section and
  invariant 1 of the bleeding protocol) and describes AgentShield twice (the
  "2nd wall" section and a distilled bullet). Issue #291 records that the
  AgentShield nightly scan does not exist.

## 3. Stages

Stages are ordered by expected gain per unit of risk. Each stage is one pull
request. The rollback for every hook change is the same: revert the commit and
run `scripts/sync_hooks_to_live.py` on each host; that script already saves the
previous `settings.json` and `~/.claude/hooks/` before it writes. The check for
every hook change is to re-run the section 2.1 measurement on yoichi and on
chichibu and compare with section 2.2.

Savings below are estimates derived from the baseline rows; only the baseline
itself is measured.

### Stage 0 — Record the baseline on chichibu (no change)

- Run the section 2.1 measurement on chichibu and post both tables to #218,
  which still lacks its promised measurement.
- Count how often each advisory hook injected text in the last 30 days, from
  existing transcripts (hook context records), not from a new log.
- Verify whether the installed Claude Code supports a condition on a hook entry
  that is evaluated without starting a process. If it does, stages 1 and 3 use
  it; if not, they use the fallbacks named there.
- Rollback: none needed. Check: tables posted.

### Stage 1 — Unregister hooks that need not be global

Delete from the global manifests, and keep in the repository only if a project
adopts them through its own `.claude/settings.json`:

| Hook | Event | Why it need not be global |
|---|---|---|
| `subaruedit_hex_codec_guard.py` | PreToolUse Bash | guards one project's file format |
| `check_psycopg_placeholders.sh` | PreToolUse Write/Edit | applies to psycopg code only |
| `vastai_create_followup_check.sh` | PostToolUse Bash | applies to vast.ai commands only |
| `ssh_fanout_canonical_check.sh` | PreToolUse Write/Edit | applies to fan-out scripts only |
| `pipeline_preflight_gate.sh`, `phase_review_gate.sh` | PreToolUse Bash | pipeline repositories only (#3 already asked for an audit) |

Advisory hooks, in three groups. Delete now: `code_review_suggest.sh` and
`formation_suggest.sh` (they name a skill that the skill listing already shows
every session). Delete unless stage 0 shows the advice was followed:
`admission_reminder.sh` and `long_task_advisor.sh`. Owner decides:
`self_check_reminder.sh`, `check_early_check_timer.sh` and
`negative_claim_advisor.sh`, each written after a specific incident.
`fat_output_advisor.sh` and `mailbox_unread_advisor.sh` stay.

| Hook | Event | Reason |
|---|---|---|
| `long_task_advisor.sh` | PreToolUse Bash | advisory; named in #3 as noise |
| `self_check_reminder.sh` | PostToolUse Bash | advisory reminder |
| `code_review_suggest.sh` | UserPromptSubmit | one-line suggestion on keywords |
| `formation_suggest.sh` | UserPromptSubmit | one-line suggestion on keywords |
| `check_early_check_timer.sh` | PreToolUse Write/Edit | warn-only |
| `negative_claim_advisor.sh` | PreToolUse Write/Edit | advisory |
| `admission_reminder.sh` | UserPromptSubmit | 559 lines in 7 days; during this planning session it fired on an automated task notification, not on a user prompt |

`pg_rotation_propagation_guard.sh` stays global: a rotation can be run from any
directory, and it wrote 138 log lines in 7 days.

- Expected saving per Bash call: 6 hooks, 117 ms, 55 forks (702 → 585 ms,
  308 → 253). Per Edit call: 4 hooks, 94 ms, 48 forks (268 → 174 ms). Per
  prompt: up to 3 hooks, 73 ms, 44 forks.
- Risk: a project loses a guard it relied on. Mitigation: before the pull
  request merges, add the project-scoped hooks to the settings of the
  repositories that use them, and list those repositories in the pull request.
- Check: hooks per Bash call ≤ 13; the drift check
  (`check_hook_wiring_drift.py`) passes; each moved hook still denies its sample
  input when run from the adopting repository.

### Stage 2 — One pattern pass in `bash_command_guard.sh`

The guard tests each catalog pattern with its own `echo … | grep -qE`
(`guard_match`, line 134). Replace the loop's first step with a single
`grep -E -f` over all patterns, the form the script already uses for value
patterns at line 1684. Only when that single call matches does the script walk
the catalog to find which pattern hit and which advice to print. Keep the
catalog, the order of precedence and every deny message unchanged.

- Expected saving: about 85 forks and 130 ms per Bash call on yoichi
  (585 → 455 ms, 253 → 168 forks); on chichibu about 300 ms of the measured
  408–479 ms.
- Risk: this is the main credential guard. A pattern that behaves differently
  inside a combined expression would weaken it.
- Check: the existing guard tests (`fp_corpus`, `pi_corpus`,
  `test_audit0803_guard_holes.py`, `test_cross_cli_guard.sh`) pass unchanged,
  and a differential run of the old and new script over both corpora gives the
  same decision and message for every line. Cross-family review before merge.
- Do the same single-pass change in `sanada_autobackup.sh` only if its 37 forks
  remain after this stage; it is a separate, smaller pull request.

### Stage 3 — Stop starting Python and duplicate scrubbers on every tool call

1. `fabricated_user_turn_guard.py` is registered on PreToolUse, PostToolUse and
   PostToolUseFailure for every tool, and exits at once unless the session is
   latched. Test for a latch file in the hook command before starting Python
   (the state directory is `~/.claude/state/fabricated_user_turn_guard`). Also
   confirm with #284 whether the PostToolUse and PostToolUseFailure
   registrations are needed at all, since quarantine acts before a tool runs.
2. `context_lifecycle.py` runs after every tool call and again on Stop. Drop
   the PostToolUse registration if the Stop run can keep the response counter
   and checkpoint correct; #306 owns that decision.
3. `mailbox_unread_advisor.sh` on PostToolUse: exit before the first `jq` when
   the session has no Formation identity.
4. `credential_scrub.sh` and `credential_value_scrub.sh` both read the same tool
   output. Run them as one process. Write a `hooks.log` line only when
   something was found; today the scrubber writes 87% of the log.
5. `pr_receipt.sh`: test the command text for `gh pr` in the shell before
   starting Python.

- Expected saving per Bash call: about 135 ms (455 → 320 ms) and 20 forks; about
  90 ms on every Edit and Read call.
- Risk: items 1 and 4 touch security hooks. Item 4 must keep both scrubbers'
  detection sets.
- Check: existing scrubber and fabricated-turn tests pass; a seeded credential
  in a sample tool output is still redacted by the merged scrubber; a latched
  session is still asked for acknowledgement.

### Stage 4 — Trim always-injected text

1. Global `CLAUDE.md` (owner's file; the pull request is a proposed diff the
   owner applies). Target ≤ 20,000 bytes:
   - Distilled rules (9,532 B): the section title promises one line and a
     memory pointer per rule; several bullets carry incident narratives. Cut
     each to one line and the pointer.
   - Topology table (4,406 B): keep host name, role and port in one line each;
     move history and restore paths to the memory entry the table already names.
   - Remove the second statement of the Sanada rule and the second AgentShield
     description; remove or correct the AgentShield nightly-scan claim (#291).
   - Apply the #163 method again: a rule that an active hook enforces keeps one
     line, not an enumeration.
2. Skill bodies. Keep `formation`, `dual-magi-review` and `ultramagi` SKILL.md
   to the steps needed on every invocation; move per-CLI, cross-host and
   recovery sections to files in the same skill directory that the skill names
   and the agent reads only when that case applies. Target: each body ≤ 400 lines.
3. Repo `AGENTS.md` (11,327 B): remove text that restates `README.md`.

- Expected saving: about 3,000 tokens from every session prefix; 10,000 or more
  tokens per formation or dual-magi invocation.
- Risk: a rule that was load-bearing is cut. Mitigation: the diff lists each
  removed sentence with the hook or memory entry that now carries it.
- Rollback: restore the previous file (the owner's backup or git).
- Check: byte counts; first-response prompt tokens of a fresh session in this
  repo fall from about 24,000 to about 21,000.

### Stage 5 — Delete duplicated and unowned code

Each line is a separate decision for the owner; the default is deletion.

| Item | Size | Default |
|---|---|---|
| `experiments/` | 33 files, 4,535 lines | delete from the tree; results that matter are already in issues |
| Design documents for closed issues under `docs/designs/` | part of 11,053 lines | delete; git history keeps them (#143 measured about 10,600 design lines against 4,800 runtime lines) |
| `deja_review_slice0.py` and its test (#106) | about 190 KB | delete unless slices 1–3 are scheduled |
| `plugins/harness-craft` (#91) | 4 skills, 376 lines, untouched since 2026-08-05, not installed on yoichi | delete unless the pressure test is run |
| `magi-battle` skill (#128) | 193 lines | run once or delete |
| Per-CLI magi skill copies | 1,228 lines in codex and kimi variants | keep one body per skill; per-CLI differences become a short section in it |
| `lib/portable.sh` × 3 | 164 lines × 3 | keep the core copy; the installer copies it where a plugin needs its own |
| CLI chassis nobody runs | harness-kimi 5,848 lines; harness-grok; agy branches in `lib.sh` | owner states which CLIs are in use; remove the rest with their tests and `docs/*_hooks.md` |

- Expected saving: 10,000–25,000 tracked lines, depending on the owner's choices.
- Risk: low; nothing here runs in a session. A deleted chassis that is in use
  on another host would break there.
- Rollback: `git revert`.
- Check: CI passes; `git ls-files | xargs cat | wc -l` falls; the hook drift
  check passes on every host.

### Stage 6 — Thin the shared preamble and the hook command prefix

1. `lib.sh`: replace `dirname` calls with parameter expansion, create the log
   directory only inside `hook_log`, and parse the payload with one `jq` call
   that returns the fields a hook asks for.
2. Hook commands: each of the 53 live commands re-checks the dispatcher's
   identity with `grep` and names a fallback copy under `~/.claude/hooks/`.
   Check the identity once, in `sync_hooks_to_live.py`, and stop copying the 61
   files.

- Expected saving: about 6 forks per shell hook and 1 per hook command; with
  about 10 hooks left on a Bash call, about 60 forks and 40 ms (320 → 280 ms,
  forks to about 90).
- Risk: item 2 removes the path that keeps guards working when the checkout is
  missing or moved. If the dispatcher is absent a deny guard would not run. Do item 2 only if the owner accepts that, or keep
  the fallback for deny guards alone.
- Check: fork count per Bash call ≤ 100; guards still deny with the checkout
  on a different path in a test `HOME`.

### Stage 7 (optional) — One process per event and matcher

Only if stage 6 leaves a Bash call above 300 ms on yoichi or above 700 ms on
chichibu. Combine the remaining PreToolUse Bash guards into one script that
reads the payload once and calls each guard as a function. This is a rewrite of
security hooks and removes per-hook timeouts and failure isolation, so it needs
its own design and review. It adds no dispatcher: `harness-hook` already exists.

### Keeping it light

Add one assertion to the existing hook drift check: the number of hooks
registered per event and matcher must not exceed the count after stage 3. A new
global hook then needs an explicit change to that number. No other new
mechanism is proposed.

## 4. Issue verdicts

| Issue | Verdict | Reason |
|---|---|---|
| #3 hook noise | Fold into stage 1 | its open items are the advisory hooks and the preflight-gate audit; close when stage 1 merges |
| #13 SNet court game | Close | adds a skill; no activity since 2026-06-04; `magi-battle` covers the adversarial format |
| #19 SAST and secret layer | Keep separate | CI security scanning, not session weight; templates already shipped |
| #25 agy port | Close | stale since 2026-06-17 on an unmerged branch; `cross_cli_hooks.json` says agy converts the manifests directly; the chassis question moves to stage 5 |
| #56 commit vocabulary lint | Close | adds a hook; the manual fix sufficed and nothing has followed since 2026-07-02 |
| #60 Claude × Qwen dev loop | Close | superseded by `formation --cli qwen` (#435) and #436 |
| #91 pressure-test craft skills | Fold into stage 5 | the test is the condition for keeping `harness-craft` |
| #103 shared timer | Close | idea only; names the retired mailbox path |
| #106 Deja Review | Fold into stage 5 | slice 0 is in the tree; slices 1–3 not started since July: schedule or delete |
| #118 split harness-core | Fold into stage 1, then close | stage 1 delivers "no always-on hooks that a session does not need"; the manifest, bundle and doctor half adds layers |
| #128 magi-battle validation | Fold into stage 5 | run once or delete the skill |
| #141 scope-budget rail | Close | adds a rail; its aim is covered by the single stopping rule in #143 |
| #143 bound review growth | Keep separate | about review campaigns, not session weight; absorbs #141 and #184; stage 5 applies its finding to `docs/designs` |
| #153 job owns its checkout | Keep separate | formation correctness |
| #173 coordinator pane per session | Close | idea only; its own comment narrows it to one coordinator |
| #184 slice-scoped review | Close into #143 | its trigger was refuted by the #143 measurement |
| #185 spread load across quotas | Close | guidance shipped in the formation skill; reopen with a measured imbalance |
| #218 token reduction | Fold into stages 0, 3 and 4 | stage 0 posts the missing measurement; then close |
| #233 review flow port | Close | grill, free-range and `babysit-pr` are shipped; the sedimentation cron is an addition and needs its own narrow issue if still wanted |
| #282 wake idle parent | Close | shipped; the remaining per-tool probe cost is stage 3 item 3 |
| #284 fabricated user turn | Keep separate | detector correctness (PR #315); stage 3 item 1 changes only how the guard is started and must be agreed there |
| #291 reality-check layer | Close | adds a layer; its premises were refuted in the issue; stage 4 removes the refuted claim from `CLAUDE.md` |
| #292 worktree per session | Keep separate | design decided; it adds entry and exit hooks, so it must fit the hook count limit above |
| #293 off-net reachability probe | Close here | infrastructure probe for another project; move to that repository if wanted |
| #306 token lifecycle epic | Fold into stage 3 | `context_lifecycle.py` is live; item 2 settles its PostToolUse registration; then close |
| #350 qclaim and Stop gate | Close | adds a plugin and an eighth Stop hook; its decision point passed without a result |
| #398 cross-host mailbox | Keep separate | active work |
| #436 Qwen as reviewer | Keep separate | small and active; depends on #435 |

Totals: fold 7, close 14, keep separate 7.

## 5. Not verified

- Hook times with live state on chichibu, apart from `bash_command_guard.sh`.
- Whether Claude Code runs an event's hooks in parallel, and so how much wall
  time per tool call the stages save.
- Whether a hook entry can carry a process-free condition (stage 0 checks).
- How often each advisory hook's text was followed (stage 0 counts injections;
  "followed" needs the owner's judgement).
- Which repositories use the project-scoped hooks in stage 1, and which CLIs
  are still in use (stage 5).
- Whether yoichi's `CLAUDE.md` equals chichibu's.
- Merge state of the pull requests the issues cite; the verdicts rest on issue
  text and comments.
