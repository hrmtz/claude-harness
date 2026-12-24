# Stage 4 — trim always-injected text: ledger and measurement

Stage 4 of [`harness_lightening_plan.md`](../harness_lightening_plan.md)
("Trim always-injected text"). Date 2026-12-23, host yoichi, Claude Code
2.1.352, model `claude-opus-5-5`.

State of the three parts when this ledger was written:

| Part | Where it landed |
|---|---|
| 1. Global `CLAUDE.md` | Applied by the owner to the live file (file mtime 2026-12-23 09:14 JST). The live file is draft C5 of the A/B/C trim experiment, plus one change by the owner: an absolute home path written as `~`. |
| 2. `formation` SKILL.md split | Merged in 091b1db (+ 9feb1f7, codex review of #483). |
| 3. Repo `AGENTS.md` | Merged in 091b1db; the template was synced in the same commit. |

This repository is public. The global `CLAUDE.md` holds host addresses,
network ranges, the security-work scope and secret-file locations, so neither
the file nor its diff is committed. The full before, after and diff are kept
in a private owner-only backup directory on yoichi. Removed text below is
generalized: it names what kind of sentence went, never an address, path or
scope.

## 1. Bytes, before and after

"Before" for the repo files is `091b1db^`; "before" for `CLAUDE.md` is the
live file as copied on 2026-12-23 before the trim (draft A). Estimated tokens
use the plan's formula (section 2.1): ASCII characters ÷ 4, plus one per
non-ASCII character.

| File | When loaded | Bytes before → after | Est. tokens before → after | Lines before → after |
|---|---|---|---|---|
| Global `~/.claude/CLAUDE.md` | every Claude session | 30,837 → 19,989 (−35.2%) | 8,973 → 5,145 | 241 → 145 |
| Repo `AGENTS.md` | every session in this repo | 11,327 → 10,563 (−6.7%) | 3,352 → 3,134 | 155 → 145 |
| `formation` SKILL.md | each `formation` skill invocation | 81,951 → 21,753 (−73.5%) | 20,521 → 5,454 | 1,408 → 399 |
| `plugins/harness-kimi/AGENTS.md.template` | Kimi projects it is installed into | 10,582 → 10,563 | 3,120 → 3,134 | 148 → 145 |

The four moved formation sections are read only when the skill names them:
`cli.md` 293 lines at `112c5e9` (291 at `9feb1f7`), `remote.md` 358, `recovery.md` 372, `patterns.md` 169.

SHA-256:

| File | Before | After |
|---|---|---|
| `CLAUDE.md` | `fad813e2c5c044f7860b523e9505a67d20960f936d7c78fe9e80b8ed9841d4cd` | `ea389c5c56147ebf702dce93ddffa0c3d6dba6782614cb7e655712ea942c0418` |
| `AGENTS.md` | `0807c3fc7a0f08b89dc5677ffc3c4de6ff15cc38b9fa038293f7b422caecb62b` | `907ad6bbbc3dffb6a18dbd22df4aee9e5ce230ddc1d1555179bd65db98275a6b` |
| `formation` SKILL.md | `058b7cfcaa1ba9bee546ece3f4828e13c6f9d9d5883bc59faf6e6974f2583c0f` | `ee81da6e2bffd3f44e32da46c791b4d1cc79831ec892d2128958cd37c9795315` |
| `AGENTS.md.template` | `3610cb84ae4a1351c09eb58d9ab52472fd8b9eb8818d9060cbb2b457b36cb2f9` | `907ad6bbbc3dffb6a18dbd22df4aee9e5ce230ddc1d1555179bd65db98275a6b` |

`AGENTS.md` and the template are now byte-identical.

## 2. Measurement

### 2.1 Injected bytes, from session transcripts

The plan's Stage 0 method reads first-response data from the transcripts on
yoichi. Each transcript records the always-loaded files in one `instructions`
attachment, with each file's content. Same prompt in this repo
("CLI status line check. Reply only YOICHI_METER_OK. …"), the baseline runs of
the plan and three runs after the trim:

| File in the `instructions` attachment | 2026-12-22, 3 sessions | 2026-12-23, 3 sessions |
|---|---|---|
| Global `CLAUDE.md` | 30,836 B | 19,988 B |
| Repo `AGENTS.md` | 11,266 B | 10,498 B |
| Auto-memory `MEMORY.md` (not part of this stage) | — | 174 B |
| Whole attachment, JSON-encoded | 64,125–64,136 B | 39,046 B |

The recorded content is one byte shorter than each file (no trailing newline);
`AGENTS.md` differs from `wc -c` by the template stamp comment.

### 2.2 First-response prompt tokens

- **Isolated, paired (the clean figure).** Same method as the trim experiment:
  `claude -p`, an isolated config directory holding only the variant
  `CLAUDE.md`, tools, hooks, MCP servers and settings off, prompt "おす", runs
  interleaved, 3 each: A 15,836 / 15,836 / 15,836; C5 11,345 × 3. The global
  `CLAUDE.md` trim saves **4,491 tokens per session prefix** (−28.4% of that
  prompt). The live file is C5 with 11 fewer bytes.
- **Fresh session in this repo: not comparable to the baseline.** The plan's
  baseline (23,986–24,076 tokens, interactive, 2026-12-22) was recorded before
  the session environment grew: the 2026-12-23 sessions carry a skill listing
  (≈ 34.8 KB), deferred-tool and agent listings, and MCP instructions that the
  baseline sessions did not have. Measured today with the baseline prompt:
  interactive 53,072–55,314; `claude -p` 44,612–48,150; `claude -p` with slash
  commands and MCP off 37,977–37,981. The rise comes from those additions, not
  from this stage, so the before/after delta of the whole prompt cannot be
  attributed. The per-file bytes in 2.1 and the isolated pair above are the
  figures for this stage.
- AGENTS.md: −768 B injected, ≈ −220 estimated tokens per session in this repo
  (not run in isolation).
- `formation` SKILL.md: ≈ −15,000 estimated tokens per invocation (not run).

## 3. Checks

| Check | Exit | Notes |
|---|---|---|
| `magi_protocol.py sha` / `manifest` | 0 / 0 | Protocol sha `7fef6d84…` is identical at `091b1db^` and at this branch's base: the magi skill bodies did not change. (Called without a subcommand the script prints usage and exits 64.) |
| `check_agents_md_drift.py` | 1 with default roots; repo in sync | This repo's `AGENTS.md` is section-identical to the template (exit 1 at `091b1db^` on §7, exit 0 now when only this repo is checked). The default-run exit 1 comes from another repository's installed copy (`hippocampus-mcp/AGENTS.md`, last changed 2026-07-29): 4 entries, all `DIVERGED` (the heading exists, the body is older) — preamble, §7, §8, §9. That copy matches an older template exactly, so it is distribution lag, not local edits (#572). Reinstalling the template there makes the default run exit 0; that is a change in another repository, outside this PR. |
| `tests/test_docs_match_dispatch.py` | 0 | 27 dispatched verbs documented, 14 spawn options. |
| `tests/test_remote_spawn.sh` | 0 on Linux; 1 on macOS | Linux: Ubuntu 24.04 aarch64 container (colima on yoichi): exit 0, every section that runs on that architecture PASS (section 2 is x86_64-only, `test_remote_spawn.sh:157`), including the `spawn --host` grep (line 701 at `112c5e9`; 699 at `091b1db^`). The SSH side is the test's local stand-in. macOS: the fixture calls `getent` (`remote_fixture.sh:204`), which macOS lacks; it fails the same way at `091b1db^`, so it predates this stage (#571). |

## 4. Removed-sentence ledger: global `CLAUDE.md`, A → live

The trim went through five drafts with a cross-family (codex) review after
each; the round ledgers are in the private backup. Codex's main finding in
round 1 set the rule used here: **memory files are per host**, so a memory
pointer does not by itself carry a rule into a session. Every rule therefore
stays inline in the live file; what was removed is history, evidence, rationale
and duplicates.

The table keeps two kinds of carrier apart:

- **Verified carrier**: a file read for this ledger, cited as file:line. Paths
  are in this repo at `112c5e9` unless they name `hippocampus-mcp` (checked at
  its `ac154d4`).
- **Unverified pointer**: a memory slug named beside the rule in the live file.
  None was checked. On yoichi, `~/.claude/projects/*/memory/<slug>.md` was
  looked up in all 6 memory directories for all 29 slugs named below: 0 found.
  The files are expected on the owner's main host, which this worker does not
  access. A row whose only carrier is such a pointer rests on its reason
  ("dropped: evidence / rationale") and on the rule being kept inline, not on
  the pointer.

Rewording from Japanese into terse English, and merging sub-headings into
bullets, is not listed as removal when every rule survives.

| # | A section | Removed (generalized) | Verified carrier | Unverified pointer | Reason / what is kept |
|---|---|---|---|---|---|
| 1 | Corpus-size correction | Clause on how the 10M figure was reached | — | — | Dropped: history. Figure, date, measured value and the banned numbers kept. |
| 2 | Security context | Sub-headings (environment / in scope / out of scope / operating instructions) | — | — | Merged into bullets; every range, box, use, in/out-of-scope item and the "ask target and authorization first" rule kept. |
| 3 | Self-owned hardware | Legal-analogy sentence wording | — | `project_anagram_plugin_devmode_blocker` | Shortened to one analogy; the decision test kept. |
| 4 | Sanada core | Long motive passage: trapping analogy, one of the two owner quotes verbatim, the "triangle" summary, why "do not report" means "do not give away the punchline" | — | `feedback_sanada_backup_absolute`, `feedback_sanada_backup_persistent`, `user_constraint_bounded_play_is_the_fun` | Dropped: rationale. One sentence keeps every behaviour: enjoy it, cover everything without triage, 999 misses are normal, do not report or boast. |
| 5 | Sanada objective trigger | — | `plugins/harness-core/hooks/sanada_autobackup.sh:19-20` (scope) | — | Kept. The hook covers destructive file commands only; the live file keeps the cases it cannot see. |
| 6 | Bleeding-tolerant ops, rule 1 | "Take a Sanada backup before a bold change" with the backup location repeated | — | — | Duplicate: points to the Sanada section (the plan: state Sanada once). |
| 7 | Bleeding-tolerant ops | Persona glosses beyond their names; rule 4's "success saves a life, no trigger is proof of peace" | — | `feedback_early_detect_bleeding`, `feedback_persona_stack` | Dropped: flavour. The actions stay. |
| 8 | Bleeding-tolerant ops, rule 2 | — | `plugins/harness-core/hooks/check_early_check_timer.sh:8` (warn-only) | — | Kept. |
| 9 | Discord | Server identifier and name, consolidation date, which secret file holds the token, the compat shim and its caller count, the autonomous fallback when a channel is missing, required bot permissions, rollback path of the old webhook, optional roadmap line | `plugins/harness-core/skills/discord-notify/SKILL.md:17-81` (byte-identical to the installed copy the live file cites) | — | Moved. Recommended triggers, format and deployed hosts kept. |
| 10 | Temporal hallucination | Incident history ("corrections consumed"), "structural rail" wording | `plugins/harness-core/hooks/temporal_anchor.sh:13` (date), `:72-92` (text and injection) | `feedback_temporal_claims_require_grounding` | Dropped: history. Rule kept. |
| 11 | Path discipline | Measured counts per pattern and their source analysis; list of example sibling repos; Edit-failure and `cd`-share counts | — | — | Dropped: evidence. All three patterns and both habits (re-read before Edit; absolute paths / `git -C`) kept. |
| 12 | Working hours | Description of how the owner connects and from where; "reply ETA" label | — | — | Shortened; every scheduling rule kept. |
| 13 | Topology | Table columns merged (four → three); the "since the other host retired" clause on the production row; "old docs use the former name" condensed to the alias in parentheses; the "do not confuse" emphasis condensed to "Not [other host]" | — | `project_zetith_clinic_backend_on_caolila`; the main project's host-access runbook (not opened) | Dropped: redundant with the row text. One row per host; every address, port, role, date, restore pointer and the GPU-lock steps (including "record stopped services in the lock") kept. Checked against the private before/after copies only. |
| 14 | Topology rules | Reasons in parentheses ("no round-trip needed", "bandwidth + no persistence", "currently a single host") | — | `feedback_server_topology`, `feedback_zetithnas_mars_ip_aliasing`, `feedback_r2_not_for_transport` | Dropped: rationale. Rules kept (see the R2 open item). |
| 15 | Formation observer | "Reason: the log is permanent, one leak is visible forever"; "exit 3" | `plugins/harness-formation/lib/mailbox.sh:76-85` (shape check, refusal, return 3) | — | Dropped: rationale. A shape check only, as the live file says. |
| 16 | SOPS | "Positive rule" label, the 2026-07-27 five-denials incident, the cause clause of the nested-value error | `plugins/harness-core/hooks/bash_command_guard.sh:1360` (`sops -d` deny), `:999-1012` (non-flat `exec-env` refusal); repo `AGENTS.md:23-45` | `feedback_credential_leak_5_incidents` | Dropped: evidence and rationale. Every rule and trap kept; "read this section at the start of every session" kept. |
| 17 | AgentShield (2 places) | The design paragraph and the Provision bullet both claimed a five-host nightly scan with Discord + P3 issue escalation | #291 Phase 0 (issue comment 5524914790) | `feedback_agentshield_independent_scan` (stale) | **Corrected, not carried.** No nightly scan exists (one manual run, 2026-04-29, no cron, no source). Stated once; design facts (scan targets, own-yaml option, CRITICAL → Discord + P3, never `--fix`) kept with the status. |
| 18 | Branch policy | The 2026-05-11 direct-push incident | `plugins/harness-core/hooks/branch_policy_guard.sh:47-70` (commit on main; push while main is ahead of dev) | — | Dropped: evidence. The three enforcement layers, the dev → ff-merge → back-to-dev route and the invariant kept. |
| 19 | Semver | — | — | — | Kept in full (tiers, version shapes, cadence, trigger timing, tag + release). |
| 20 | Issues | "Do not hold it in your head" wording | — | `feedback_aggressive_issue_capture` | Kept as "not in your head". |
| 21 | Two-person cell | The three measured incidents behind the rule | — | `feedback-code-needs-two-man-cell` | Dropped: evidence. All scale tiers, "the cell covers everything below magi" and the lead's cross-family layer kept. |
| 22 | 3-step before building | The 2026-09-05 incident list; "write-speed bias" gloss; "this bullet is itself a scope extension" note | — | `feedback_script_saves_tokens`, `feedback_impulse_suppression_R5_R6_R7`, `feedback-check-perceived-channel-first` | Dropped: evidence and self-reference. Trigger, grind scope (incl. "does the rule already exist"), the step-1 auto-write ban and the requirements-first sentence kept. |
| 23 | Lead broadcast | "Silence is indistinguishable from death" rationale | — | `feedback_lead_status_broadcast_required` | Dropped: rationale. |
| 24 | Magi preflight | "Front-load post-hoc optimization" rationale | repo `AGENTS.md` §7 (multi-perspective review triggers) | `feedback_magi_preflight_for_major_updates` | Dropped: rationale. All triggers and the skip list kept. |
| 25 | Ghost dub | "Wall 1 / Wall 1c" labels, the 2026-07-27 example (30 files, none inserted) | hippocampus-mcp `scripts/dub_agent_memories.py:223,247-279`, `scripts/_ghost_common.py:57-60` | — | Dropped: evidence. Rule restated to match the code. |
| 26 | Frontmatter quoting | Per-character failure explanation | hippocampus-mcp `docs/designs/COORDINATOR_HANDOUT_LAYER.md:466-467` (incident) | — | Shortened to "YAML can truncate title/slug or cause dub parse_error". |
| 27 | Design | Example list in the self-test ("opclass listing"); "glance load = decision velocity"; "reversibility made physical"; "AI-era vibe-shipping trap" | — | `feedback_small_batch_smoke_before_bulk_migration`, `feedback_harness_structural_primary`, `feedback_mermaid_dual_audience_compression`, `feedback_canonical_artifact_preservation`, `feedback_proactive_security_audit_on_provision`, `feedback_hourly_billing_enables_pivot` | Dropped: rationale. Each rule kept. |
| 28 | Bash | "Confirmed systematic after three occurrences" | — | `feedback_orchestrator_wait_hang_pattern` | Dropped: evidence. |
| 29 | User identity | "Latent defensive expertise", "why one-person operation works" | — | `user_purple_team_concurrent_threat_modeling`, `user_ctf_security_intuition_transfer` | Dropped: rationale. The preference itself kept. |
| 30 | Section separators | `---` lines, blank lines after headings, padding in the code block | — | — | Formatting only. |

Added in the live file (not in A): one sentence at the top and one at the end
fixing the response language; the skill-name and template-line citations; the
hook file:line citations above. The experiment found that the language
sentences, not the language of the body, kept replies Japanese on English
input (A 55/63 vs trimmed drafts 63/63, pooled over three rounds, p = 0.006).

## 5. Removed text: repo `AGENTS.md` (091b1db)

| Removed | Carrier |
|---|---|
| Preamble: Kimi hook event list, config-file location and exit-code-2 detail | `README.md:17` (harness-kimi row); `docs/kimi_hooks.md:5-6,17-37` |
| Preamble: which config block the guard is wired into | `README.md:17`; `plugins/harness-kimi/README.md:9` |
| Preamble: the session-log scrubber, its log path and the per-minute cron scan | `plugins/harness-kimi/README.md:11` (path, cron scan); `plugins/harness-kimi/install-kimi-scrubber.sh:18-20` (every-minute cron line) |
| Preamble: "a SessionEnd hook (`session_end_scrub.sh`) also runs the scrubber at session end" | **Dropped: not part of the distributed install.** `plugins/cross_cli_hooks.json` rendered by `entries()` in `scripts/lib/render_kimi_hooks.py` gives 15 managed Kimi entries, 0 of them `SessionEnd` or `session_end_scrub.sh` (checked at `112c5e9`). The live wiring audit identifies that hook as a legacy registration outside the managed block: `docs/reports/ISSUE_206_LIVE_WIRING_AUDIT.md:259-263`. AGENTS.md should not promise an immediate scrub that a fresh install does not give; the per-minute scan is the guarantee. |

Section 7 is unchanged. The template gained the section-7 rules it lacked and
the new preamble, and is now byte-identical to `AGENTS.md`.

## 6. Open items

- `hippocampus-mcp/AGENTS.md` lags the template; reinstall it there to make the
  default drift check exit 0.
- `test_remote_spawn.sh` needs Linux procfs for its token-exposure checks;
  since #571 it reports SKIP (exit 0) only on macOS without procfs
  (`/usr/bin/uname -s` = Darwin) instead of failing on `getent`; any other
  host without procfs fails.
- The topology rule routes bulk transfers through R2, while a memory slug
  beside it is named `feedback_r2_not_for_transport`. The owner should check
  which is current (every draft's probe raised it).
- Memory `feedback_agentshield_independent_scan` still claims the nightly scan.
- Rollback: restore the previous files (owner's backup for `CLAUDE.md`;
  `git revert 091b1db 9feb1f7` for the repo files).
