# Harness lightening, stage 0 results

Date: 2026-12-23 (JST). Base: dev `49460e2`. Worker: lt-s0 on yoichi.
Plan: `docs/designs/harness_lightening_plan.md`, revision 5, stage 0.
No hook, manifest or sync code is changed by this stage.

Cells marked **pending** need chichibu. yoichi has no ssh route to chichibu
(port 22 refused; only the forced-command ingest port is open) and no SOPS age
key, so the chichibu run and the #218 query are handed to a worker on chichibu
with the commands in section 5.

## 1. Measurement procedure

`scripts/measure_hook_cost.py` is the procedure later stages use.

- **Wiring.** `REPO` (the four plugin manifests of a checkout) or
  `REPO=SETTINGS.json` (the hooks of a Claude settings file, live shape). The
  scratch `HOME` gets `~/.local/bin/harness-hook` linked to `REPO`'s
  dispatcher, so two checkouts can be compared as old and new code.
- **One tool call.** A successful Bash call with `git status --short` as
  `tool_input.command` (change with `--command`). The matching PreToolUse hooks
  run, then the matching PostToolUse hooks: each through `/bin/sh -c` with the
  JSON payload on stdin, the hooks of one event in parallel, each with its own
  timeout (600 s if none is given). A matcher of none, `""` or `*` matches
  everything; names joined by `|` match exactly; anything else is an
  unanchored regular expression. Identical commands of one event run once.
- **Isolation.** A fresh scratch `HOME` per trial (also `TMPDIR`,
  `XDG_RUNTIME_DIR` and the working directory), an allowlisted environment, and every `PATH` entry under
  the real `HOME` removed. Nothing live is read except the settings file given
  as wiring. The test checks that a hook sees neither the real `HOME` nor a
  `PATH` entry under it.
- **Quantities per call.** Hooks started; summed wall time of the hooks;
  parallel wait (the wall time of each event, summed over the two events); CPU
  time of the hook processes; per-hook wall time.
- **Process IDs.** Linux only. Preferred: each trial runs as PID 1 of a new PID
  namespace and reads `ns_last_pid`, which is exact on a busy host; the
  runner's own threads (one per hook) are subtracted. Where
  unprivileged user namespaces are refused (Ubuntu's AppArmor setting, seen on
  supernova), the untimed count trial runs each hook under `strace -f` and
  counts process and thread exits. macOS has neither, so yoichi has no PID
  count, as in the plan.
- **Shim count.** In one untimed trial per wiring, 58 common commands resolve
  through logging shims, attributed per hook. It runs apart from the timed
  trials because the log write costs time.
- **Paired mode.** `--a OLD --b NEW --pairs N` runs A and B alternately and
  swaps the order every pair. It reports, per metric, the median of the paired
  differences B − A, their interquartile range and their range. A time metric
  improves when the median difference is below zero by more than the IQR
  (the plan's criterion), and clearly so when every paired difference is below
  zero; section 2 shows why the IQR test alone is not enough. One
  warm-up trial per wiring is discarded.

Check: `scripts/tests/test_measure_hook_cost.py` runs a fixture hook set (a
Bash hook, a Read-only hook that must not run, a `*` hook, two PostToolUse
hooks, one UserPromptSubmit hook) and asserts 4 hooks started, the exact shim
counts per hook and in total, zero exit codes, the isolation above, a paired
hook difference of −1 when one hook is removed, and exit 2 on a bad wiring.
It passes on yoichi (macOS) and on supernova (Linux, strace path).

## 2. Runtime cost of one Bash call

Wiring: dev `49460e2` dispatcher with the live `~/.claude/settings.json`.
Two yoichi runs of 9 A/A pairs each: the same wiring as A and B, which gives
the noise floor of the paired method. Run 1 at 01:40 JST used a draft of the
script; run 2 at 01:47 JST used the script as committed (the reviewer's fixes
of section 1 change no count for this wiring). The table shows run 2.

| Quantity | yoichi | chichibu |
|---|---|---|
| Load average (1/5/15 min), start → end | 41.3 / 40.0 / 36.0 → 44.7 / 40.9 / 36.4 on 12 cores | **pending** |
| Hooks started | 19 (10 PreToolUse, 9 PostToolUse), every trial | **pending** |
| Process IDs | not measurable (macOS) | **pending** |
| Shim-counted commands | 318–319; 299–300 without the command prefix | **pending** |
| `bash_command_guard.sh` shims / `grep` | 103–104 / 89; 102–103 / 88 without the prefix | **pending** |
| Summed wall time, median (range) | A 2,424 ms (2,262–2,679); B 2,557 ms (2,318–2,645) | **pending** |
| Parallel wait, median (range) | A 805 ms (782–866); B 830 ms (798–915) | **pending** |
| CPU time, median (range) | A 1,210 ms (1,193–1,241); B 1,216 ms (1,189–1,231) | **pending** |

The shim count moves by one between count trials: the guard calls `python3`
in one trial and not in the next (`python3` 9 against 8). Its `grep` count is
89 in every trial.

Paired A/A differences on yoichi, B − A over 9 pairs:

| Metric | Run 1 median (IQR; range) | Run 2 median (IQR; range) |
|---|---|---|
| Hooks | 0 (0..0; 0..0) | 0 (0..0; 0..0) |
| Summed wall time | +45 ms (−135..+124; −238..+233) | +142 ms (+111..+178; −265..+221) |
| Parallel wait | +18 ms (−44..+41; −115..+92) | +32 ms (+12..+49; −32..+83) |
| CPU time | +5 ms (−7..+21; −19..+42) | 0 ms (−9..+12; −20..+23) |

In run 2 the A/A summed wall time and wait move by more than their IQR,
although A and B are the same code. The plan's criterion (median difference
below zero by more than the spread) would have reported a difference there in
the other direction. Load rose from 41 to 45 during the run. So wall time on a
host with drifting load needs more than the IQR test. Recommendation for later
stages: judge on CPU time, which stayed within ±25 ms in both runs; use the
range of the differences, not the IQR, as the spread; and run an A/A pass
just before each A/B pass at the same load to show the noise floor.

Per hook on yoichi, run 2 (median of A and B wall time; shims from the count
trial, each including the one `grep` of the command prefix):

| Hook | Event | Wall ms | Shims | `grep` |
|---|---|---|---|---|
| `bash_command_guard.sh` | Pre | 644 | 103 | 89 |
| `credential_value_scrub.sh` | Post | 164 | 28 | 14 |
| `sanada_autobackup.sh` | Pre | 161 | 26 | 3 |
| `credential_scrub.sh` | Post | 149 | 13 | 1 |
| `pr_receipt.sh` | Post | 144 | 9 | 1 |
| `pg_rotation_propagation_guard.sh` | Pre | 118 | 19 | 5 |
| `fat_output_advisor.sh` | Pre | 94 | 15 | 5 |
| `versioning_autorun.py` | Post | 92 | 5 | 1 |
| `fabricated_user_turn_guard.py` | Pre | 88 | 5 | 1 |
| `fabricated_user_turn_guard.py` | Post | 86 | 5 | 1 |
| `phase_review_gate.sh` | Pre | 84 | 14 | 3 |
| `branch_policy_guard.sh` | Pre | 83 | 14 | 5 |
| `context_lifecycle.py` | Post | 82 | 5 | 1 |
| `pipeline_preflight_gate.sh` | Pre | 80 | 13 | 2 |
| `mailbox_unread_advisor.sh` | Post | 76 | 10 | 1 |
| `long_task_advisor.sh` | Pre | 75 | 12 | 3 |
| `vastai_create_followup_check.sh` | Post | 66 | 9 | 2 |
| `subaruedit_hex_codec_guard.py` | Pre | 66 | 5 | 1 |
| `self_check_reminder.sh` | Post | 64 | 8 | 1 |

Shims by command: `grep` 140, `dirname` 65 (38 of them the dispatcher's, two
per hook), `jq` 26, `readlink` 20, `bash` 14, `mkdir` 11, `python3` 8–9,
`cat` 8, `sed` 8, `head` 6, `awk` 4, others 9.

### 2.1 How close to the plan baseline

| Plan figure | Reproduced | Gap and reason |
|---|---|---|
| 19 hooks per Bash call (both hosts) | 19 on yoichi | none |
| Guard: 103 shims, 88 `grep` | 103–104 / 89 | the prefix `grep` is counted here and was excluded in the plan; without it 102–103 / 88. The `grep` count is identical; the shim count varies by one `python3` call between trials |
| 308 shim-counted commands on yoichi | 299–300 without the prefix | the plan's list of 50 commands is not recorded; this script uses 58. `sanada_autobackup.sh` shows 26 against the plan's 37, so the lists differ per hook. A working directory inside a git repository does not change the count (checked: 318 total, 26 for `sanada_autobackup.sh`) |
| 566 PIDs on chichibu | **pending** | — |
| 702 ms summed on yoichi | 2,424–2,557 ms | not comparable: the plan ran each hook alone (median of runs 2–7); here the hooks of an event run in parallel, as Claude Code runs them, and yoichi was at load 36–45 on 12 cores with other workers running |

Claude Code on yoichi is 2.1.352 (the plan's facts were taken on 2.1.355).

## 3. Advisory injections, last 30 days

`scripts/count_advisory_injections.py`. Method: every
`~/.claude/projects/**/*.jsonl` modified in the window, subagent transcripts
included, read-only. An injection is a transcript entry of attachment type
`hook_additional_context`; each content element is attributed to a hook by
the fixed text it starts with (for `admission_reminder.sh`, the first line of
each of its 11 reminders, parsed from the hook). Entries are de-duplicated by
`uuid` (a resumed or forked session copies earlier entries) and kept only if
their timestamp falls in the window. A text form ("`<Event>` hook additional
context: …" in a user or system message) is counted in its own column for
older builds; `api-request-blob` copies are ignored.

`check_early_check_timer.sh` writes plain stdout on PreToolUse. Claude Code
does not inject that into the model's context, so it can inject nothing; its
non-empty output is counted from `hook_success` attachments as "stdout only".

| Hook | yoichi injections (sessions) | chichibu injections (sessions) |
|---|---|---|
| `code_review_suggest.sh` | 0 (0) | **pending** |
| `formation_suggest.sh` | 1 (1) | **pending** |
| `admission_reminder.sh` | 2 (2) | **pending** |
| `long_task_advisor.sh` | 0 (0) | **pending** |
| `self_check_reminder.sh` | 0 (0) | **pending** |
| `check_early_check_timer.sh` | 0; stdout only 0 | **pending** |
| `negative_claim_advisor.sh` | 2 (1) | **pending** |
| `fat_output_advisor.sh` | 3 (3) | **pending** |
| `mailbox_unread_advisor.sh` | 16 (4) | **pending** |

yoichi coverage: 17 transcripts, 79 hook contexts, 55 of them not from an
advisory hook (identity anchors, checkpoints, credential notices). The window
asked for 30 days, but the oldest counted entry is 2026-12-22 19:16 JST: yoichi
has Claude transcripts for about one day. The yoichi column is not a 30-day
rate. Text form: 0 on yoichi.

Limits: an injection count says nothing about whether the hint was followed
(plan section 5). Codex, Kimi and Grok sessions are not counted.

## 4. #218 verdict

Rule: issue comment 5099374721 (v1.1), which keeps the rest of 5099118268
(v1.0). Metric: the median over days of `output_tokens / responses` in
`personal.token_levers_daily`, days with responses. Baseline 2026-07-14 to
07-27, no exclusions, fixed at 988.7. After window 2026-07-29 to 08-04. A at
≤ 741, C at ≥ 890, B between, and B extends the window by one week with the
same thresholds. A requires zero compression-caused corrections in the
window; one turns A into B.

| Input | Value |
|---|---|
| Windows elapsed | yes: 08-04, and 08-11 for the extension |
| Compression-caused corrections recorded in #218 | 0. The issue has no comment after the contract (last update 2026-07-28); the contract says each such event is recorded there |
| After-window median | **pending**: the table is in hippocampus PG, readable only through `sops exec-env`, and yoichi has no age key |
| Verdict | **not decidable yet**: the after-window median is missing |

`scripts/issue218_verdict.py` applies the rule and nothing else. It prints the
daily rows, the three medians with their day counts, a warning if the baseline
no longer computes to 988.7, and the verdict. It reports "not decidable" if a
window lacks days, and stops at B if the extended window is also B, since the
contract does not say what follows.

## 5. Commands for chichibu

To run once by a worker on chichibu, with no other load started. Light: about
20 hook trials of about 1 s each, one read-only scan of the last 30 days of
transcripts at idle priority, and one read-only SQL query.

```bash
set -eu
T=$(mktemp -d "$HOME/lt_s0_stage0.XXXX")
git -C "$HOME/projects/claude-harness" fetch -q origin lighten/stage0-measure
git -C "$HOME/projects/claude-harness" archive FETCH_HEAD scripts plugins/harness-core/hooks/admission_reminder.sh | tar x -C "$T"
cd "$T"
git -C "$HOME/projects/claude-harness" rev-parse --short HEAD
claude --version; nproc; uptime
python3 scripts/measure_hook_cost.py \
  --a "$HOME/projects/claude-harness=$HOME/.claude/settings.json" \
  --b "$HOME/projects/claude-harness=$HOME/.claude/settings.json" \
  --pairs 5 --json "$T/chichibu_aa.json"
uptime
nice -n 19 ionice -c3 python3 scripts/count_advisory_injections.py --days 30
sops exec-env "$HOME/projects/creds-migration/secrets-template/hippocampus.enc.yaml" \
  "python3 $T/scripts/issue218_verdict.py --correction-incidents 0"
```

Expected output shape:

1. `measure_hook_cost.py`: a `host=chichibu load_start=[…] load_end=[…]
   pid_count=…` line; `[a]` and `[b]` blocks with `hooks`, `pids` (if the PID
   namespace is allowed; else `shim-trial pids=N` from strace, or `-`),
   `sum_ms`, `wait_ms`, `cpu_ms` medians and ranges and a per-hook list with
   shims and `grep`; a `[b - a]` block with medians, IQR and ranges. Expected
   counts: hooks 19, PIDs near 566, guard `grep` 89 with the prefix.
2. `count_advisory_injections.py`: a header with `transcripts`,
   `hook_contexts` and `first_entry`, then one line per hook with injections,
   sessions, text form, and stdout only for `check_early_check_timer.sh`.
3. `issue218_verdict.py`: `day` rows from 07-14 to 08-11; `baseline`,
   `after` and `after+1w` lines with `median=` and `days_with_rows=`; a
   verdict line.

Send back the whole output and `$T/chichibu_aa.json`, then remove `$T`.

## 6. Limits

- Scratch `HOME` makes each hook take its "nothing to do" path; real sessions
  cost more. Claude Code's own work is outside the measurement.
- Wall times move with load. Only paired differences are compared; the A/A
  run in section 2 is the noise floor at that load.
- The shim count misses builtins, calls through absolute paths, and commands
  not in the list. The PID count is the complete one.
- The strace PID fallback counts threads too, as `ns_last_pid` does, but it
  runs once and untimed. A hook that detaches a background child keeps
  `strace -f` waiting for that child up to the hook's timeout, and a child
  still alive at the kill is not counted.
- Inside the PID namespace the hooks run as the mapped user; with util-linux
  older than 2.38 that is uid 0 (`--map-root-user`). A hook that branches on
  its uid would take another path there.
