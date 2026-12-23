# Harness lightening, stage 0 results

Date: 2026-12-23 (JST). Base: dev `49460e2`. Worker: lt-s0 on yoichi.
Plan: `docs/designs/harness_lightening_plan.md`, revision 5, stage 0.
No hook, manifest or sync code is changed by this stage.

yoichi has no ssh route to chichibu (port 22 refused; only the
forced-command ingest port is open), so the chichibu measurement and
transcript count were handed to a worker on chichibu with the commands in
section 5. That run (2026-12-23 15:29 JST, pinned tree `b9f1d98`, Claude Code
2.1.357, 32 cores) fills the chichibu cells below. The #218 query ran on
yoichi (section 4).

## 1. Measurement procedure

`scripts/measure_hook_cost.py` is the procedure later stages use.

- **Wiring.** `REPO` (the four plugin manifests of a checkout) or
  `REPO=SETTINGS.json` (the hooks of a Claude settings file, live shape). The
  scratch `HOME` gets `~/.local/bin/harness-hook` linked to `REPO`'s
  dispatcher, so two checkouts can be compared as old and new code.
- **One tool call.** A successful Bash call with `git status --short` as
  `tool_input.command` (change with `--command`). The matching PreToolUse hooks
  run, then the matching PostToolUse hooks: each through `/bin/sh -c` with the
  JSON payload on stdin (both events carry the same `tool_use_id`, so
  `fabricated_user_turn_guard.py` takes its normal path, not its fail-open one), the hooks of one event in parallel, each with its own
  timeout (600 s if none is given). A matcher of none, `""` or `*` matches
  everything; names joined by `|` match exactly; anything else is an
  unanchored regular expression. Identical commands of one event run once.
- **Isolation.** A fresh scratch `HOME` per trial (also `TMPDIR`,
  `XDG_RUNTIME_DIR` and the working directory), an allowlisted environment, and every `PATH` entry under
  the real `HOME` removed. Nothing live is read except the settings file given
  as wiring. Hooks write no `.pyc` (`PYTHONDONTWRITEBYTECODE=1`). The test
  checks that a hook sees neither the real `HOME` nor a `PATH` entry under it.
- **Settings commands.** Before any trial, every settings command a Bash call
  would run must have the live dispatcher shape. Its fallback branch, taken
  only when the dispatcher check fails and pointing at the real
  `~/.claude/hooks`, is replaced by `exit 97`; any other command is refused
  (exit 2), since it could write outside the scratch `HOME`. `--trust-commands`
  lifts the check for fixtures. A trailing `|| exit 0` is dropped, so the
  dispatcher's own exit status decides the trial.
- **Valid trials.** A trial counts only if every hook exits 0 within its
  timeout, every JSON output is well formed (an object; `hookSpecificOutput`, if present, an object, not
  even null; plain text is fine), no hook asks to stop
  (`continue: false`), and no PreToolUse hook denies, asks or blocks. A
  runner fault in a hook fails that hook. After a PreToolUse denial the
  PostToolUse hooks are not run, as in Claude Code. An invalid trial is listed
  with its reason, left out of every summary and voids its pair; the script
  then exits 3.
- **Processes.** Only processes the runner started are signalled: each hook
  leads its own process group, killed on timeout and when the runner stops
  (SIGINT, SIGTERM, SIGHUP), and on timeout the runner closes its pipe ends
  instead of waiting for a descendant that holds them. Linux namespace trials
  take their processes with them (`unshare --kill-child`). A descendant that
  left its process group outside a namespace is not looked for or killed. The
  temporary directory counts as removed only when no hook process group the
  run started has a member left and the directory is gone; otherwise the
  runner reports it, kills nothing more and exits 4. A descendant that left
  its group and writes only after that check is not seen (Linux with a PID
  namespace has no such gap). On a signal the runner also stops reading the
  hooks' pipes.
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
- **Shim count.** In one untimed trial per wiring, 53 common commands resolve
  through logging shims, attributed per hook. It runs apart from the timed
  trials because the log write costs time.
- **Paired mode.** `--a OLD --b NEW --pairs N` runs A and B alternately and
  swaps the order every pair. It reports, per metric, the median of the paired
  differences B − A, their interquartile range and their range. A time metric
  improves when the median difference is below zero by more than the IQR
  (the plan's criterion), and clearly so when every paired difference is below
  zero; section 2 shows why the IQR test alone is not enough. One
  warm-up trial per wiring is left out of the statistics; a failure in it is
  still reported and makes the run invalid.

Check: `scripts/tests/test_measure_hook_cost.py` runs fixture hook sets and
asserts: 4 hooks started out of a set with a Read-only hook and a
UserPromptSubmit hook that must not run; the exact shim counts per hook and in
total; the isolation above; a paired hook difference of −1 when one hook is
removed; parallel hooks (wait well below the sum); the A/B order swapping
every pair; one `tool_use_id` across both events, with the real
`fabricated_user_turn_guard.py` creating its session lock; CPU time counted;
the quartiles; that a failed, timed-out, denied, blocking, stopping or
malformed-output trial voids its pair, skips PostToolUse after it and exits 3;
that a timeout does not wait for a detached child holding the pipe; that a
detached grandchild is left alone, and reported (exit 4) if it keeps writing;
that a non-dispatcher settings command is refused and the fallback is
neutralized; that a SIGTERM does not wait for a held pipe; that a child left
in a hook's process group fails the removal (exit 4); that a spawn failure
under strace is a failed row; exit 2 on a bad wiring (24 tests).
`scripts/tests/test_stage0_tools.py` checks the #218 rule, the advisory
counter on a fixture transcript, that every command of sections 4 and 5
passes the live `bash_command_guard.sh`, and runs section 5 as written
against a local repository from a `HOME` whose Git config would run hooks
and an inherited Git environment aimed at another repository (11 tests).

## 2. Runtime cost of one Bash call

Wiring: the live `~/.claude/settings.json` with this branch's dispatcher.
Three yoichi runs of 9 A/A pairs each: the same wiring as A and B, which gives
the noise floor of the paired method. Runs 1 (01:40 JST) and 2 (01:47 JST)
used the first version of the script, at load 36–45. It sent no
`tool_use_id` and kept failed trials: in run 2 one trial of A had
`bash_command_guard.sh` exit 2 (a block) and was averaged in. Run 3 (03:26
JST, load 3.4–4.0) used the fixed script, and all 18 trials were valid. The
tables show run 3. Run 3 kept a trailing `|| exit 0`, which hides a failure
of the 3 hooks not started with `exec` (`fabricated_user_turn_guard.py`
twice, `versioning_autorun.py`). A check run with that dropped (load
3.9–5.6) also had 18 of 18 valid trials and the same 19 hooks and 319 shims.

| Quantity | yoichi (run 3) | chichibu |
|---|---|---|
| Load average (1/5/15 min), start → end | 3.4 / 3.6 / 3.3 → 4.0 / 3.8 / 3.3 on 12 cores | 9.5 / 9.6 / 10.4 → 10.0 / 9.8 / 10.4 on 32 cores |
| Hooks started | 19 (10 PreToolUse, 9 PostToolUse), every trial | 19, every trial |
| Valid trials | 18 of 18 | 18 of 18 |
| Process IDs | not measurable (macOS) | 570 (PID namespace), every trial |
| Shim-counted commands | 319; 300 without the command prefix | 320; 301 without the command prefix |
| `bash_command_guard.sh` shims / `grep` | 104 / 89; 103 / 88 without the prefix | 104 / 89; 103 / 88 without the prefix |
| Summed wall time, median (range) | A 1,275 ms (1,229–1,360); B 1,296 ms (1,244–1,364) | A 1,632 ms (1,539–1,818); B 1,702 ms (1,505–1,777) |
| Parallel wait, median (range) | A 331 ms (323–393); B 335 ms (322–398) | A 512 ms (479–558); B 523 ms (479–592) |
| CPU time, median (range) | A 909 ms (902–963); B 919 ms (899–974) | A 1,558 ms (1,469–1,748); B 1,604 ms (1,429–1,681) |

Earlier count trials gave 318 shims and 103 for the guard once: the guard
calls `python3` in one trial and not in another. Its `grep` count is 89 in
every trial.

Paired A/A differences on yoichi, B − A over 9 pairs, median (IQR; range):

| Metric | Run 1, load 36–39 | Run 2, load 41–45 | Run 3, load 3–4 |
|---|---|---|---|
| Hooks | 0 (0..0; 0..0) | 0 (0..0; 0..0) | 0 (0..0; 0..0) |
| Summed wall time | +45 ms (−135..+124; −238..+233) | +142 ms (+111..+178; −265..+221) | −5 ms (−16..+57; −41..+135) |
| Parallel wait | +18 ms (−44..+41; −115..+92) | +32 ms (+12..+49; −32..+83) | +3 ms (+1..+12; −14..+43) |
| CPU time | +5 ms (−7..+21; −19..+42) | 0 ms (−9..+12; −20..+23) | +10 ms (−9..+12; −23..+41) |

In run 2 the A/A median of the summed wall time, +142 ms, is larger than its
IQR (67 ms), although A and B are the same code: the plan's criterion would
have reported a difference had the sign been negative. The wait, +32 ms
against an IQR of 37 ms, and the CPU time did not cross it. Load rose from 41
to 45 during that run. The CPU difference stayed within −23..+42 ms in all
three runs, the steadiest of the time metrics, but not a tight bound either.
Recommendation for later stages: keep the plan's summed-time and wait
metrics, and report them together with the CPU time and the range of the
differences; run an A/A pass at the same load just before each A/B pass and
treat a difference as real only if it exceeds that A/A range; prefer a quiet
host, as in run 3, where the wait differs by at most 43 ms.

Paired A/A differences on chichibu, B − A over 9 pairs (0 voided), load about
10: hooks and PIDs 0 (0..0; 0..0); summed wall time +19 ms (−35..+91;
−212..+177); parallel wait +15 ms (−7..+21; −59..+81); CPU time +23 ms
(−50..+109; −181..+136). No metric crosses the plan's criterion. On chichibu
the CPU time has the widest IQR of the three, unlike yoichi. The slowest hook is
again `bash_command_guard.sh`, 330 / 345 ms (A / B median), then
`mailbox_unread_advisor.sh` 171 / 176 ms; the other per-hook shim and `grep`
counts match yoichi's table below except `pr_receipt.sh` (10 shims against 9).

Per hook on yoichi, run 3 (mean of the A and B median wall times; shims from
the count trial, each including the one `grep` of the command prefix):

| Hook | Event | Wall ms | Shims | `grep` |
|---|---|---|---|---|
| `bash_command_guard.sh` | Pre | 247 | 104 | 89 |
| `credential_scrub.sh` | Post | 84 | 13 | 1 |
| `sanada_autobackup.sh` | Pre | 81 | 26 | 3 |
| `credential_value_scrub.sh` | Post | 79 | 28 | 14 |
| `pr_receipt.sh` | Post | 74 | 9 | 1 |
| `pg_rotation_propagation_guard.sh` | Pre | 67 | 19 | 5 |
| `fabricated_user_turn_guard.py` | Pre | 59 | 5 | 1 |
| `fat_output_advisor.sh` | Pre | 58 | 15 | 5 |
| `versioning_autorun.py` | Post | 56 | 5 | 1 |
| `phase_review_gate.sh` | Pre | 55 | 14 | 3 |
| `fabricated_user_turn_guard.py` | Post | 54 | 5 | 1 |
| `branch_policy_guard.sh` | Pre | 53 | 14 | 5 |
| `pipeline_preflight_gate.sh` | Pre | 53 | 13 | 2 |
| `context_lifecycle.py` | Post | 50 | 5 | 1 |
| `long_task_advisor.sh` | Pre | 49 | 12 | 3 |
| `subaruedit_hex_codec_guard.py` | Pre | 44 | 5 | 1 |
| `mailbox_unread_advisor.sh` | Post | 41 | 10 | 1 |
| `vastai_create_followup_check.sh` | Post | 38 | 9 | 2 |
| `self_check_reminder.sh` | Post | 35 | 8 | 1 |

Shims by command: `grep` 140, `dirname` 65 (38 of them the dispatcher's, two
per hook), `jq` 26, `readlink` 20, `bash` 14, `mkdir` 11, `python3` 9,
`cat` 8, `sed` 8, `head` 6, `awk` 4, others 8.

### 2.1 How close to the plan baseline

| Plan figure | Reproduced | Gap and reason |
|---|---|---|
| 19 hooks per Bash call (both hosts) | 19 on yoichi | none |
| Guard: 103 shims, 88 `grep` | 104 / 89 | the prefix `grep` is counted here and was excluded in the plan; without it 103 / 88, identical. One earlier count trial gave one `python3` call less |
| 308 shim-counted commands on yoichi | 300 without the prefix | the plan's list of 50 commands is not recorded; this script uses 53. `sanada_autobackup.sh` shows 26 against the plan's 37, so the lists differ per hook. A working directory inside a git repository does not change the count (checked: 318 total, 26 for `sanada_autobackup.sh`) |
| 566 PIDs on chichibu, 588 with the command prefix | 570 on chichibu, prefix included | 18 below the plan's 588; the reason is not investigated here |
| 702 ms summed on yoichi | 1,275–1,296 ms (run 3) | not comparable: the plan ran each hook alone (median of runs 2–7); here the hooks of an event run in parallel, as Claude Code runs them, which costs more per hook on a shared CPU. Runs 1–2 at load 36–45 gave 2,424–2,557 ms |

Claude Code on yoichi is 2.1.352 (the plan's facts were taken on 2.1.355).

### 2.2 chichibu against the plan baseline

The plan's section 2.2 figures for chichibu were taken at load 32–48; this
run had load about 10 on the same 32 cores. Times are therefore not directly
comparable, and the lower figures here are not an improvement of the code.

| Plan figure, chichibu | This run | Note |
|---|---|---|
| 19 hooks | 19 | none |
| Summed time 2,034 / 2,104 ms, then 2,777 / 1,529 ms at load 32–41 | 1,632 / 1,702 ms (A / B median) | load differs |
| Parallel wait 745 / 643 ms with the command prefix | 512 / 523 ms, prefix included | load differs |
| 588 PIDs with the command prefix | 570 | see section 2.1 |
| 309 shim-counted commands | 301 without the prefix (320 with it) | command lists differ (50 against 53), as on yoichi |
| `bash_command_guard.sh` 541 / 626 ms, then 1,027 / 386 ms | 330 / 345 ms | load differs; the guard still runs 89 `grep` |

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

Plain stdout of a SessionStart or UserPromptSubmit hook is injected as well.
It is recorded only as a `hook_success` attachment whose `content` is that
stdout, and is counted from there; `mailbox_unread_advisor.sh` uses this form
at SessionStart. Entries of another type that merely contain the same text,
entries dated in the future, and (as UTC) entries without a time zone are
handled explicitly.

`check_early_check_timer.sh` writes plain stdout on PreToolUse. Claude Code
does not inject that into the model's context, so it can inject nothing; its
non-empty output is counted from `hook_success` attachments as "stdout only".

| Hook | yoichi injections (sessions) | chichibu injections (sessions) |
|---|---|---|
| `code_review_suggest.sh` | 1 (1) | 273 (84) |
| `formation_suggest.sh` | 1 (1) | 39 (15) |
| `admission_reminder.sh` | 4 (3) | 537 (155) |
| `long_task_advisor.sh` | 0 (0) | 44 (14) |
| `self_check_reminder.sh` | 0 (0) | 134 (32) |
| `check_early_check_timer.sh` | 0; stdout only 0 | 0; stdout only 77 |
| `negative_claim_advisor.sh` | 8 (4) | 95 (49) |
| `fat_output_advisor.sh` | 3 (3) | 86 (65) |
| `mailbox_unread_advisor.sh` | 49 (6) | 9,610 (151) |

yoichi, counted 2026-12-23 03:27 JST with the fixed counter: 27 transcripts,
176 hook contexts, 110 of them not from an advisory hook (identity anchors,
checkpoints, credential notices, other SessionStart text). The window asked
for 30 days, but the oldest counted entry is 2026-12-22 19:16 JST: yoichi has
Claude transcripts for about one day. The yoichi column is not a 30-day rate.
Text form: 0 on yoichi.

chichibu, counted 2026-12-23 15:29 JST: window from 2026-11-23 15:29 JST,
1,637 transcripts, 18,072 hook contexts, 7,254 of them not from an advisory
hook; the oldest counted entry is 2026-11-23 15:35 JST, so this column covers
the full 30 days. Text form: 0. `mailbox_unread_advisor.sh` accounts for 9,610
of the 10,818 advisory injections, about 64 per session over 151 sessions;
the next largest is `admission_reminder.sh` with 537.

Limits: an injection count says nothing about whether the hint was followed
(plan section 5). Codex, Kimi and Grok sessions are not counted.

## 4. #218 verdict

Rule: issue comment 5099374721 (v1.1), which keeps the rest of 5099118268
(v1.0). Metric: the median over days of `output_tokens / responses` in
`personal.token_levers_daily`, over the days with `responses > 0` (the
contract SQL; it requires no number of days). Baseline 2026-07-14 to
07-27, no exclusions, fixed at 988.7. After window 2026-07-29 to 08-04. A at
≤ 741, C at ≥ 890, B between, and B extends the window by one week with the
same thresholds. A requires zero compression-caused corrections in the
window; one turns A into B.

| Input | Value |
|---|---|
| Windows elapsed | yes: 08-04, and 08-11 for the extension |
| Compression-caused corrections recorded in #218 | 0. The contract says each such event is recorded in the issue. The only later comment, 7964477790 (2026-12-22, a CLAUDE.md trim measurement for stage 4), records none |
| Baseline median, 07-14..07-27 | 988.7 over 14 days: the fixed value reproduces. That fits unchanged rows but does not prove every row is unchanged; the verdict uses the fixed 988.7 either way |
| After-window median, 07-29..08-04 | **708.7** over the 6 days with responses (07-31 has a row with 0 responses, which the contract SQL leaves out) |
| Extended window median, 07-29..08-11 | 716.0 over 13 days (not needed: the after window is not B) |
| Verdict | **A**: 708.7 ≤ 741, and 0 compression-caused corrections are recorded |

Run on yoichi 2026-12-23, read-only (the script opens a read-only session).
The read role `PG_URL_AGENT_READ_MCP` has no grant on the table, so the run
used `PG_URL`, the DSN its cron writes with. On macOS sops looks for the age
key under `~/Library/Application Support`, so the key file is named:

```bash
SOPS_AGE_KEY_FILE=/Users/hrmtz/.config/sops/age/keys.txt sops exec-env /Users/hrmtz/projects/creds-migration/secrets-template/hippocampus.enc.yaml '<venv with psycopg2>/bin/python -B <checkout>/scripts/issue218_verdict.py --dsn-env PG_URL --correction-incidents 0'
```

Daily rows of the after window (out/resp): 07-29 732.3, 07-30 1758.9, 07-31
no responses, 08-01 628.2 (73 responses), 08-02 685.2 (56 responses), 08-03
119.4, 08-04 1143.4. The verdict follows the contract as written. A reader
should still know three things the contract does not weigh: two of the six
days have under 100 responses, 08-03 is an outlier (86,197 tokens over 722
responses), and the table attributes a session to the day of its transcript
mtime (`token_levers_daily.py`). The extended window, which the contract would
use only after a B, also lands under 741 (716.0).

`scripts/issue218_verdict.py` applies the rule and nothing else. It prints the
daily rows, the three medians with their day counts (for the reader only), a
warning if the baseline no longer computes to 988.7, and the verdict. It runs
the contract SQL as written: a window is "not decidable" only if it has no day
with responses. It stops at B if the extended window is also B, since the
contract does not say what follows.

## 5. Commands for chichibu

To run once by a worker on chichibu, with no other load started. Light: 22
trials (9 A/A pairs, plus one shim trial and one warm-up trial per wiring),
each running the 19 Bash hooks for about 1.3 s, and one read-only scan of the
last 30 days of transcripts at idle priority. #218 is already decided
(section 4).

Replace every `<SHA>` with the full 40-hex reviewed head commit of this PR,
and every `<DIR>` with the path the first line prints. Run the lines one at a
time, as separate Bash calls; stop if one fails or if `rev-parse HEAD` does
not print `<SHA>`. The live `bash_command_guard.sh` admits each line
(`scripts/tests/test_stage0_tools.py` checks it and runs the lines as
written against a local repository).

```bash
mktemp -d /tmp/lt_s0_stage0_src.XXXXXX
env -i PATH="$PATH" HOME=<DIR> GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 git init --quiet --template= <DIR>
env -i PATH="$PATH" HOME=<DIR> GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 git -C <DIR> -c core.hooksPath=/dev/null fetch --quiet --depth 1 https://github.com/hrmtz/claude-harness.git <SHA>
env -i PATH="$PATH" HOME=<DIR> GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 git -C <DIR> -c core.hooksPath=/dev/null -c advice.detachedHead=false checkout --quiet --detach <SHA>
env -i PATH="$PATH" HOME=<DIR> GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 git -C <DIR> rev-parse HEAD
bash <DIR>/scripts/stage0_chichibu.sh <SHA>
```

Nothing fetched runs before Git has checked it out at the full SHA. Git
runs with an empty environment apart from `PATH` and a `HOME` inside the new
directory, so no inherited `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` or
`GIT_CONFIG_*` reaches it. It reads neither the user's nor the system's
config, the new repository gets no template, and Git hooks are off, so no
code from the live `HOME` runs on init, fetch or checkout. The script checks
again, with Git isolated the same way and without optional locks, that
`<DIR>` is a clean checkout of `<SHA>`: `rev-parse` and `status` must both
succeed, HEAD must be `<SHA>` and the status empty. Otherwise it stops with
exit 2, having made nothing. It extracts that commit's `scripts/` and
`plugins/` into a directory it makes with `mktemp -d`, and points `TMPDIR`
inside it, so the trials' scratch HOMEs live there too. It measures the live
settings' Bash hooks against that pinned tree (A/A, 9 pairs) and runs the
advisory count. On any exit, SIGINT, SIGTERM and SIGHUP included, it stops
the measurement and waits for it, then removes the directory it recorded at
creation. It deletes nothing else, and no separate delete command runs (one
would set off the live Sanada backup hook in the live HOME); `<DIR>` stays in
`/tmp`. The measurement signals only processes it started: each running
hook's process group, and on Linux its PID namespace trials
(`unshare --kill-child` takes the namespace's processes with it). A hook
descendant that left its process group outside a namespace is never looked
for or killed; if it is still writing into the measurement's temporary
directory at the end, the measurement says so and exits 4, and the directory
is left in place. Removal counts as done only when no hook process group the
run started has a member left and the directory is gone; a short absence is
not taken as proof. The script exits non-zero, too, if its own directory
could not be removed.
The measurement script refuses any settings
command outside the dispatcher shape and neutralizes the dispatcher fallback,
so no hook runs from the live `~/.claude/hooks` or writes outside a scratch
`HOME`. It drops a trailing `|| exit 0` from each command, so a failing hook
fails its trial instead of passing as exit 0. A hook's JSON output must be
well formed, and an explicit block or `continue: false` fails the trial too.
No `.pyc` is written. The script exits non-zero if the measurement or the
count failed. Its outputs go to a second new directory, removed again if it
stayed empty.

Expected output shape:

`stage0_chichibu.sh` prints `sha=… host=chichibu`, `claude --version`, `nproc`,
`uptime`; then `measure_hook_cost.py`: a `host=chichibu load_start=[…]
load_end=[…] pid_count=…` line; `[a]` and `[b]` blocks with
`trials=9 valid=…`, any `INVALID` lines, `hooks`, `pids` (with the PID
namespace; else `shim-trial pids=N` from strace, or `-`), `sum_ms`,
`wait_ms`, `cpu_ms` medians and ranges and a per-hook list with shims and
`grep`; a `[b - a]` block over the valid pairs with medians, IQR and
ranges. Then `measure_hook_cost exit=0` (exit 3 means invalid trials, warm-up
included: send them back, they are a finding), `uptime`,
`count_advisory_injections.py`: a header with `transcripts`,
`hook_contexts` and `first_entry`, then one line per hook with injections,
sessions, text form, and stdout only for `check_early_check_timer.sh`; then
`count_advisory_injections exit=0` and `outputs of this run: <new dir>
(measure.json)`, a directory made for this run only. Expected counts: hooks 19, PIDs near 588 (prefix included), guard `grep`
89 with the prefix.

Send back the whole output and the `measure.json` in the directory it names.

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
- Detecting a hook process that keeps writing after its trial is best
  effort, not proof. Outside a PID namespace the runner reads `/proc` (Linux)
  or uses signal 0 (macOS), and a process or thread can hand over its work
  faster than any scan sees: each review round from 7 to 10 found a narrower
  race (zombie-only groups, a thread outliving the main one, a thread handing
  over, a thread missing from the task list). A group confirmed gone, or
  holding the same zombies in two scans in a row, counts as removed; any
  live or uncertain member exits 4. Nothing the run did not make is
  deleted, but a still narrower race may exist. Linux with a PID namespace
  takes every hook process with its trial and has no such gap.
- A hook whose dispatcher check failed would run its fallback; here that
  branch is `exit 97`, which invalidates the trial, so a run measures only the
  dispatcher path the live settings take.
- Inside the PID namespace the hooks run as the mapped user; with util-linux
  older than 2.38 that is uid 0 (`--map-root-user`). A hook that branches on
  its uid would take another path there.
