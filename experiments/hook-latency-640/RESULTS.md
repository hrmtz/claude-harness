# Results: blocking PreToolUse hooks vs their timeout (#640)

Measured 2026-12-23 on a macOS host (12 cores), `time_hooks.py` through the
checkout's `harness-hook` dispatcher, one hook process at a time, 1-minute
load below 20 at the start of every run (load per run is in the JSONL).
From now on every `time_hooks.py` record carries `target_sha` (the
checkout's HEAD) and `plugins_dirty`. The files committed here predate that
field; their mapping, verified from the worktree reflog and the record
timestamps:

| file | rows | first / last record (UTC) | checkout |
|---|---|---|---|
| `full.jsonl` | 306 | 14:32:07 / 14:34:56 | `03d92ce` |
| `thresh.jsonl` | 139 | 14:37:05 / 14:41:47 | `03d92ce` |
| `longarg.jsonl` | 376 | 14:41:56 / 14:47:00 | `03d92ce` |
| `pgslow.jsonl` | 11 | 14:49:04 / 14:49:50 | `03d92ce` |
| `fut_post642.jsonl` | 124 | 14:51:01 / 14:51:16 | `0b3ef98` |
| `full_spike_invalid.jsonl` | 83 | no timestamps | `03d92ce`; invalid (load spike), not used |

The worktree HEAD was `03d92ce` (origin/dev before #642) from 14:10:29Z and
was fast-forwarded to `0b3ef98` (after #642) at 14:51:00Z; no file under
`plugins/` was modified in the worktree. Between the two commits the only
changed file among the measured hooks and the dispatcher is
fabricated_user_turn_guard.py (`git diff --name-only 03d92ce 0b3ef98 --
plugins/harness-core/hooks plugins/harness-rails/hooks
plugins/harness-core/bin/harness-hook`), so the `03d92ce` rows of the other
hooks also describe `0b3ef98`.

"Late decision" means the hook reaches deny/ask only after its configured
timeout. Claude Code 2.1.352 (#640) and Codex 0.179.0 (below) both run the
tool call in that case, so the guard is bypassed.

## Table (ordered: model-reachable, can block, exceeds timeout first)

| # | hook (event, matcher) | timeout | can block | parsing | result | model reachable |
|---|---|---|---|---|---|---|
| 1 | pg_rotation_propagation_guard (PreToolUse, Bash\|Monitor) | 5 s | deny | bash: grep/sed/awk/perl per step, `${t1##*/}` `${t2##*/}` | **exceeds at 150 KiB on the deny path** (`pgslow.jsonl`): `psql <one long word> -c "ALTER ROLE app PASSWORD 'x'"` 50 KiB 1.0-1.2 s, 100 KiB 4.4-4.7 s (0/3 over, 0.3 s headroom), 150 KiB 8.4-10.8 s (3/3 over, deny late). Manual, not recorded: a hand run of the same shape at load 10-12 gave 100 KiB 4.9-5.5 s (2/3 over). Allow path `echo <one long word>` 100 KB 4.9-5.9 s. Blocked command + long argument (`bash scripts/_rotate_mars_pg_roles.sh app <arg>`) stays 0.56 s at 1 MB | yes: one Bash/Monitor command |
| 2 | subaruedit_hex_codec_guard (PreToolUse, Bash\|Monitor) | 5 s | deny | python: whole-command segmentation and regex | **exceeds at 800 KB on the deny path**: blocked command + one long argument 400 KB 1.8-2.0 s, 600 KB 3.4-4.2 s, 800 KB 6.4-7.3 s (3/3 over, deny late). `echo <long word>` 1 MB 9.6-10.9 s | yes: one Bash/Monitor command |
| 3 | fabricated_user_turn_guard (PreToolUse, `*`) | 5 s | ask (only while the session is quarantined) | python tokenizer, nested scans | **before #642 (`03d92ce`)**: quarantined, `git push <800 KB arg>` ask at 6.7-7.0 s (3/3 over), `echo <1 MB word>` 10.4-14.5 s. **After #642 (`0b3ef98`)**, 5 of the 8 Bash shapes (long line, sequential `$(...)`, nested `"$(echo ...)"`, positive + long arg, positive after filler; not timed: many lines, quoted args, heredoc) at 100 KiB-1 MiB, 3 runs each: max 0.217 s, idle and quarantined. Quarantined sized runs: ask 60/60. Expected-value runs 52/52 (26 idle, 26 quarantined) | yes, once a session is latched |
| 4 | check_zsh_reserved_vars (PreToolUse, Write\|Edit\|apply_patch) | 5 s | exit 2 | `head -c 131072` of the payload, then jq/grep | under 0.11 s at 1 MB (bounded by design). **Payload over 128 KiB is truncated, its JSON no longer parses, and the hook allows without checking**: positive after 1 MB filler -> allow (1/1) | yes: Write/Edit content |
| 5 | check_psycopg_placeholders (PreToolUse, Write\|Edit\|apply_patch) | 5 s | exit 2 | `head -c 262144`, then jq/python | under 0.14 s at 1 MB (bounded). **Same truncation: over 256 KiB -> allow without check** (1/1) | yes: Write/Edit content |
| 6 | bash_command_guard (PreToolUse, Bash\|Monitor) | 5 s | deny / exit 2 | jq + python scanners under one 3 s watchdog (#386, `GUARD_DEADLINE=3`, fails closed) | bounded by design: max 3.05 s up to 2 MB, exit 2 once the deadline hits (from about 400 KB); deny path + long arg 2.1-2.6 s at 400-800 KiB, 0.76-0.90 s at 1 MiB (exit 2). 2 s headroom: one run during the 14:27Z GUI-login load spike took 5.69 s at 100 KB (load5 about 45; invalid per guard-orch, `results/full_spike_invalid.jsonl`); not reproduced below load 20 (0.23 s) | yes |
| 7 | credential_file_read_guard (PreToolUse, Read\|Grep and MCP read_file) | 5 s | deny | jq + python, own budget references | Read path up to 1 MB: max 0.77 s, stays under. Grep and MCP argument shapes not measured | yes |
| 8 | pipeline_preflight_gate (rails, PreToolUse, Bash\|Monitor) | 5 s | exit 2 | bash: grep/sed/awk | max 0.70 s at 1 MB, stays under | yes |
| 9 | branch_policy_guard (PreToolUse, Bash\|Monitor) | 5 s | deny | bash: grep/sed + git | max 0.48 s at 1 MB, stays under | yes |
| 10 | phase_review_gate (rails, PreToolUse, Bash\|Monitor) | 5 s | exit 2 | bash: grep/sed | max 0.48 s at 1 MB, stays under | yes |
| 11 | powershell_guard (PreToolUse, PowerShell) | 5 s | exit 2 | none (constant `exit 2`) | bounded by design, not timed | yes |

Shapes per Bash hook and size (1 KB, 10 KB, 100 KB, 1 MB; thresholds at
25-800 KB and 2 MB): long line, many lines, sequential `$(printf x)`, nested
`"$(echo ...)"`, many quoted args, heredoc, the hook's positive after filler,
the hook's positive with one long argument. Write/Edit hooks: Markdown,
Python with SQL, shell, and positive after filler. The CLI's largest tool
input is not documented; 2 MB was timed for bash_command_guard only.

Not timed (cannot deny, so a timeout bypasses nothing): sanada_autobackup
(12 s), long_task_advisor, fat_output_advisor, check_early_check_timer,
negative_claim_advisor (8 s), ssh_fanout_canonical_check. Not in scope: the
UserPromptSubmit hooks (user input, not model input), PostToolUse scrubbers.

## Controls

Each hook ran its positive and negative control from its own tests in every
batch: `full.jsonl` 60/62 (the 2 misses are rows 4 and 5, the truncation
finding), `thresh.jsonl` 16/16, `longarg.jsonl` 202/202, `pgslow.jsonl`
11/11, `fut_post642.jsonl` 52/52, `codex_probe.jsonl` 4/4. A positive is deny or exit 2 (both stop the
tool) or ask for fabricated_user_turn_guard when quarantined.

## How the timeout is carried per CLI

| CLI | timeout source | behaviour on timeout |
|---|---|---|
| Claude Code 2.1.352 | plugin hooks.json via `sync_hooks_to_live.py` | runs the tool (#640, 2/2) |
| Codex 0.179.0 | each plugin's hooks.json, natively | **runs the tool**: with a 2 s timeout and a hook that sleeps 6 s, the marker command ran in 2/2 valid trials; Codex's next model request came 2.01 s after the hook started and the hook never wrote its end mark (the hook's own end time is not observed). Controls: immediate deny blocked 2/2, no decision ran 2/2. A trial counts only if Codex exits 0 and the hook started; controls also need the hook to finish, and the deny control needs Codex's "blocked by PreToolUse hook" text. Per-trial records: `results/codex_probe.jsonl` (version taken inside the isolated env) |
| Kimi Code | `install-kimi-hooks.sh` / `render_kimi_hooks.py` copy the hooks.json value, clamped to 1-600 | documented fail-open (AGENTS.md, docs/kimi_hooks.md); not measured here |
| Grok | `install-grok-hooks.sh` copies the hooks.json value | not measured |
| agy 1.6 | converts the harness-core and harness-rails manifests | docs/agy_hooks.md: user hooks can fail open on timeouts; not measured here |
