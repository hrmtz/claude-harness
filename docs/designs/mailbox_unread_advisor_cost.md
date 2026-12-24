# Cost of the Formation unread-mail advisor

The advisor now checks for the Formation CLI immediately after reading the
bounded input. It reads the event and session together with one `jq` call for
ordinary payloads. Escaped fields and unusual inputs retain the original
per-field parsing. Existing state directories need no `mkdir`, and Bash uses
its built-in clock when available.

`formation inbox --count` still checks identity and reads the entire log.
The same `jq` process now selects unread rows and returns the count, maximum
sequence and oldest timestamp. Message bodies stay out of shell variables
on this path. All three advisory events, the probe interval, cooldown and
independent Stop check are unchanged.

The measurements and options below describe the original implementation.

## What the 171 ms measured

**The 171 ms figure cannot be used as the production cost.**
[Stage 0](harness_lightening_stage0_results.md) (§§1–3) measured **171 / 176 ms**
(A/B medians) on **chichibu**, second to the Bash guard. That is wall time for
one PostToolUse hook in a parallel group. The 30-day figure of **9,610**
counts Claude context injections across 151 sessions. It pools all three
events and excludes silent calls, so it cannot tell us total time spent.
Stage 0 on **yoichi** reported 41 ms and 49 injections in about one day.

Stage 0 gave each trial a new home with the dispatcher and removed user
paths (`scripts/measure_hook_cost.py:387–404,441–471,511–528`). The reported
ten intercepted commands match the **missing CLI** path. Replaying the
`b9f1d98` dispatcher on yoichi with that setup gave `grep`, `readlink`, two
`dirname` calls, `bash`, `head`, two `jq` calls, `mkdir` and `date`. Even an
attempted probe would add `mv` and `timeout`. The trace points to dispatch,
payload parsing and state setup. Stage 0 has no per-command timings on
chichibu. Checking for the CLI just after `head` could cut the yoichi
replay from 60 to about 33 ms. That saving is specific to the harness's
missing CLI. Sessions that delivered reminders had the CLI.

## Estimated cost with Formation installed

Let `p` be the fraction of matching PostToolUse calls that run
`formation inbox --count`. Using the yoichi medians below for a throttled
call (54 ms) and a probe during cooldown (299 ms at 1,000 rows), the
amortized wall time per call is **54 ms + 245 ms × p**. This is a model
based on synthetic mail. The injection count cannot tell us `p`.

With one `jq` call, budget 47 ms for a throttled call and keep 299 ms
for a full probe. That gives `47 × (1 − p) + 299 × p` ms per call, saving
**7 ms × (1 − p)**. This conservative estimate credits no reduction on
probing calls until measured.

### Can yoichi's records give us `p`?

**`p` is unknown, including whether it exceeds 0.2.** In the 24 hours
ending 2026-12-23 10:30 UTC (exclusive), counting raw attachment rows under
`~/.claude/projects` with hook event PostToolUse and a command containing
`mailbox_unread_advisor.sh` gave 136 rows. All 133 successes had output.
The other three were nonblocking errors. Neither of the two logs under
`~/.claude/state/hook_logs` recorded an advisor invocation.

The denominator is **all PostToolUse advisor invocations**, including
silent exits. The numerator counts those that attempted `inbox --count`,
including refusals and timeouts. A throttled call exits silently. So does
a probe that finds no unread mail or suppresses a repeat ([advisor][advisor],
lines 41–46 and 64–85). Duration cannot identify the branch, so the 136
rows supply neither total. At 10:33 UTC all 259 files in
`/tmp/claude-mailbox-advisor` held just the latest
high-water mark and two timestamps shared across events (lines 24–34 and
48–55). Computing `p` would require two aggregate counts for the same
window, one at PostToolUse advisor entry and one at its probe attempt.
Neither requires message bodies or IDs.

## What a reminder prevents

- [#232](https://github.com/hrmtz/claude-harness/issues/232) records a parent
  missing two messages across sessions. A tmux badge never enters Claude's
  context. SessionStart supplies plain text. UserPromptSubmit and PostToolUse
  supply JSON `hookSpecificOutput.additionalContext`. Claude sees the count,
  the timestamp of the lowest unread sequence and a reminder to pull
  `formation inbox`. The advisor never consumes mail.
- [#273](https://github.com/hrmtz/claude-harness/issues/273) records a durable
  DONE missed by an idle Codex parent with a dead worker relay. In Claude,
  PostToolUse prompts action during a long turn. Stop can block
  once for a new unread maximum at turn end. Mail arriving **after** Stop
  needs a separate observer such as Claude Monitor running unfiltered
  `formation inbox --follow` (`skills/formation/SKILL.md:215–265`).
  The hooks cannot wake an idle agent or acknowledge a DONE
  ([#476](https://github.com/hrmtz/claude-harness/issues/476)).

## Cost by path on yoichi

File and line references use [origin/dev at 025188b](https://github.com/hrmtz/claude-harness/tree/025188b4fc819915ae29ccbe5676e46fa5198ab4/plugins/harness-formation)
under `plugins/harness-formation/` unless otherwise specified.
`hooks/hooks.json:3–23,36–55` gives the advisor 5 s and Stop 10 s. PostToolUse
matches `Bash|Read|Edit|Write|Task|Agent|WebFetch|mcp__.*`. The manifest
checks the dispatcher marker, falling back to direct Bash. With a symlink
to `plugins/harness-core/bin/harness-hook:22–65,79–87`, short plain paths
now avoid the two `dirname` calls in [the Stage 0 dispatcher](https://github.com/hrmtz/claude-harness/blob/b9f1d98b4ac7e0df7a65374b7ca7a8c9fae7c041/plugins/harness-core/bin/harness-hook#L38-L42).

### Every matching tool call

These are cumulative medians in ms through the indicated line of
[`hooks/mailbox_unread_advisor.sh`][advisor]. Each prefix ran in a fresh
home through the manifest and dispatcher, exiting after the named line.
Both full runs used the unmodified hook.

| Last step included | Wall (middle 50%) | CPU |
|---|---:|---:|
| Empty `/bin/sh -c` control | 7.0 (5.9–7.6) | 3.5 |
| Dispatcher and Bash startup, line 12 | 27.6 (25.0–29.7) | 13.1 |
| `head -c 65536`, line 14 | 32.4 (29.7–36.0) | 15.8 |
| Event via `jq`, line 17 | 39.0 (36.8–43.3) | 20.3 |
| Session via `jq`, fallback and sanitization, line 22 | 47.2 (43.4–51.6) | 25.0 |
| Private state directory, line 27 | 50.1 (47.0–52.8) | 27.2 |
| State check and `date +%s`, line 39 | 59.3 (54.2–62.0) | 31.0 |
| Full hook, CLI absent, exit at line 62 | 59.7 (54.1–63.5) | 31.2 |
| Full hook, same setup with Stage 0 dispatcher | 65.8 (61.4–72.4) | 31.4 |

All three events share `${XDG_RUNTIME_DIR:-/tmp}/claude-mailbox-advisor/<session>`
(maximum announced sequence, last announcement time, last probe time).
SessionStart and UserPromptSubmit probe every time. Only PostToolUse
checks `FORMATION_MAILBOX_ADVISOR_PROBE_INTERVAL` (lines 41–46). The first
matching tool at least 20 s after the last attempt probes by default.
There is no timer to deliver a reminder between calls.

### When a probe is due

1. Lines 48–72 resolve `formation` on PATH or in `$HOME/.local/bin` and
   record the attempt by temporary file and `mv` **before** running
   `timeout 3 formation inbox --count`. This throttles refusals and timeouts.
   Lines 74–110 rewrite the probe state for zero or suppressed PostToolUse
   results. A higher maximum bypasses the 1,800 s reminder cooldown once a
   probe runs. Output follows a successful state write.
2. `bin/formation:17–22,63–91,3700–3713` resolves its path, sources
   `lib/{mailbox,redact,mailbox_delivery,requests,reviews}.sh`, creates the
   registry directory and touches the registry. Portable, notification and
   wake helpers load here (`lib/mailbox.sh:5–15,60–66`,
   `lib/mailbox_delivery.sh:11–19`, `lib/mailbox_notify.sh:8–9`,
   `lib/requests.sh:9–15`, `lib/reviews.sh:4–10`). Darwin checks tmux and jq
   (`lib/darwin_tools.sh:3–12`). No relay or wake is sent.
3. [`cmd_inbox`][inbox] first calls [`mailbox_require_identity`][identity]
   (`bin/formation:3142–3150`, `lib/mailbox_delivery.sh:460–581`).
   The gate proves ancestry and process sessions, checks the canonical
   registry, pane lock and worker row, and checks operator claims
   (`lib/mailbox_delivery.sh:216–252,286–384,403–431`,
   `lib/portable.sh:16–24`). Darwin uses Python, tmux, `ps` and `getsid`
   (`lib/darwin_process.py:15–68,215–224`). Linux walks `ps` and matches
   pane PIDs. `self_id` and the pane alias reuse the proof in this process
   (`bin/formation:93–110,3327–3333`, `lib/mailbox_delivery.sh:26–69,143–147`).
4. [`mailbox_read`][read] creates directories, touches the log and reads
   `cursor/<self>.txt`. Even for a caught-up reader, `jq --rawfile` parses
   the entire log, selecting numeric sequences above the cursor addressed
   to self or `pane-N` (`lib/mailbox.sh:8–20,64–67,169–181`). The CLI
   captures those rows internally. A nonempty result needs another `jq -sr`
   for count, max and oldest timestamp (`bin/formation:3333–3351`).
   Some failures here collapse to the same `0 0 -` as an empty inbox.

| Timed operation, including startup | Wall ms (middle 50%) | CPU ms |
|---|---:|---:|
| Source the CLI under `timeout 3 /bin/bash` | 61.5 (58–73) | 36.3 |
| Same plus `mailbox_prove_caller_pane` | 133.6 (127–138) | 92.1 |
| `timeout 3 formation whoami` (full gate and self, `bin/formation:3486–3495`) | 193.9 (183–212) | 128.9 |
| `timeout 3 formation inbox --count`, empty | 228.3 (204–244) | 144.4 |
| Same, 1,000 rows, two unread | 228.3 (215–241) | 147.1 |
| Same, 10,000 rows, all read | 239.6 (229–257) | 165.5 |
| Same, 10,000 rows, two unread | 243.5 (235–258) | 167.2 |
| Whole PostToolUse, throttled, 1,000 rows | 54.0 (51–61) | 30.7 |
| Whole PostToolUse, empty | 295.2 (276–314) | 185.1 |
| Whole PostToolUse, cooldown, 1,000 rows | 299.4 (294–319) | 189.0 |
| Whole PostToolUse, emit, 1,000 rows | 316.0 (299–333) | 197.5 |
| Whole PostToolUse, emit, 10,000 rows | 334.2 (318–355) | 216.4 |
| Whole Stop, first block, 1,000 rows | 283.8 (273–326) | 188.6 |
| Standalone BSD `stat -f '%d:%i:%z:%m'` on log and cursor | 6.8 (6–8) | 3.6 |

The controls overlap. Adding their medians would count startup repeatedly.
With two unread, growing the log from 1,000 to 10,000 rows added a median
16.6 ms to `--count` in paired rounds (middle 50% 1.0–31.0). A cache hit
would still pay for the gate and hook startup.

### Reproducing the measurements

The 2026-12-23 run on yoichi used macOS 27.2.1 arm64, 12 cores, Bash 5.3
for the hook, system Bash 3.2 for the dispatcher and CLI, jq 1.7.1 and GNU
`timeout`. A Python loop timed one subprocess at a time with
`perf_counter_ns` and child user + system time. Each table used one warm-up
and 31 measured rounds, shuffled each round. One-minute load moved from
61 to 60 and 59 to 43 respectively. Treat the times as local estimates.

Use `scripts/measure_hook_cost.py:361–404` for the Bash PostToolUse payload,
scratch home, symlink, PATH and separate untimed command trace. For the
second table, link the checkout CLI in the scratch bin. Use a private
tmux server, one locked registered worker and `FORMATION_TEST_FIXTURE=1`
with scratch `FORMATION_HOME`, `FORMATION_MAILBOX` and runtime directory.
This redirects the registry and excludes canonical path lookup. The
operator override is unset. Require `whoami` to return worker context.
Generate 0, 1,000 or 10,000 JSONL rows (0, 120,894 or 1,218,895 bytes).
Address only the last two to the pane alias and worker. Set the cursor
two below the maximum or at it (zero for an empty log). Before each run
seed the advisor with `0 0 0`, `0 0 now` for throttle or `max now 0` for
cooldown, and Stop with `0`. Check count, output shape or silence, no body
marker or stderr, and unchanged cursor. All rows were synthetic.

## Options by cost at a tool boundary

1. **Fold reminders into Stop.** Zero per tool, about 284 ms at the
   measured Stop. Retains the last chance before idle. Loses reminders
   during work and when a session starts or a user returns. Sharing only
   the script while keeping all events saves no process launches.
2. **Run on fewer events.** Keep SessionStart and UserPromptSubmit. Dropping
   PostToolUse costs zero per tool. Narrowing its matcher costs zero on
   excluded tools and the current 54–316 ms on retained ones at 1,000 rows.
   A long excluded sequence can delay an ASK until Stop. Increasing the
   probe interval still costs 54 ms on skipped probes and delays new mail.
3. **Reduce work on every call (recommended).** Check both CLI locations
   after `head`. With the CLI present, use one `jq` to return a fixed
   two-field array (event, session) as a single `@tsv` record. Supply
   empty strings for missing fields and handle non-strings in their own
   slots. Sanitize the session before TSV escaping and keep the `ppid-`
   fallback when empty. Split at the literal tab in Bash. Whitespace
   splitting with `read` drops leading empty fields. The estimated drop
   from 54 to 47 ms assumes no extra process for splitting. Keep the
   pre-probe write and event coverage.

   Two additional savings are worth measuring separately. Check
   `[[ -d "$state_dir" ]]` before `mkdir -p` (line 27), retaining the
   private umask and error handling. On Bash 4.2 or newer, use
   `printf -v now '%(%s)T' -1` for epoch seconds (line 38). Keep
   `date +%s` on Bash 3.2 and validate the result on both paths. Each
   avoids one external command when applicable.
4. **Skip the scan for unchanged inputs.** An advisory cache hit would
   still cost around 260 ms here (54 ms hook work, 194 ms gated CLI,
   7 ms for a coarse two-file `stat`, plus state handling). A miss adds
   validation to the normal probe. A fresh digest still reads every byte.
   Reserve this for workloads dominated by scans.

There is no unread-count file. The global `log.jsonl.seq` high-water mark
can lag the append (`lib/mailbox.sh:126–151`). An unchanged cursor misses
new mail, an unchanged log misses a pull, and `mailbox_init` touches the log
even on reads. Retention can replace it (`bin/mailbox-retention:104–134`).
A future cache would need **both** files' device, inode, size and precise
modification times, bound to the proven identity, pane alias, session and
store. Check before touching the log and bracket any scan with stable
signatures after initialization. On coarse clocks, missing files, races or
uncertain results, rescan. Cache only a proven successful result inside
the CLI, before errors become `0 0 -`. Expire at the reminder deadline even
without writes. Keep Stop on a fresh count.

## Delivery, security and rollback

- **Separate decisions.** [Stop][stop] shares the gated count, log and cursor.
  It owns `claude-mailbox-stopgate/<session>`, records the maximum before
  blocking and allows `stop_hook_active` or
  `FORMATION_MAILBOX_STOP_GATE_DISABLE=1` (`hooks/mailbox_unread_stop_gate.sh:20–70`).
  Never let an advisory hit suppress Stop. The ordinary inbox advances the
  cursor and clears the badge (`bin/formation:3388–3408`,
  `lib/mailbox.sh:183–198`). Neither hook does so.
- **Metadata only.** Keep identity checks on every count. Never trust
  inherited worker or pane variables as proof, or skip leads without
  `FORMATION_SELF`. Never print or cache bodies, payloads or credentials
  on any channel. The current timestamp check accepts any non-whitespace
  token. Require decimal counts and sequences and allow only UTC
  `YYYY-MM-DDTHH:MM:SSZ` or `-` for display. Replace other timestamps with
  `-` before interpolation. Keep CLI refusal (exit 8), timeout and bad
  count responses silent and nonblocking.
- **Test on Linux and macOS** (including system Bash 3.2 and BSD tools).
  Extend `tests/test_mailbox_unread_advisor.sh` and
  `tests/test_mailbox_unread_stop_gate.sh`. Compare all event outputs,
  fallback CLI and missing tools, 64 KiB truncation, session isolation,
  new mail, interval 0 and 20 s, cooldown at 1,800 and 1,801 s, denied
  writes, timeouts and concurrent appends. Assert no body or invalid
  timestamp marker in stdout, stderr or state. Verify cursor and badge
  stay intact.
  Test Stop after an advisory, repeat Stop, loop guard and disable switch.
  Run `tests/test_codex_identity_leak.sh` for stale claims and throttled
  refusals and `tests/test_inbox_follow.sh` for independent observation.
- **Test field positions.** A single `jq` emitting two lines with
  `// empty` can shift the session ID into a missing event's slot. That
  writes the probe time under `ppid-`, bypassing the session's throttle.
  With unread mail, submit a session-only payload followed immediately by
  PostToolUse for that session. Assert the first uses the original session
  and UserPromptSubmit JSON, and the second makes no probe. Also test an
  absent session, non-string fields and tabs or newlines in session IDs.
  Check both field positions and the sanitized state filename.
- **Measure and revert.** Repeat Stage 0 A/A then paired A/B and the
  private-pane cases on each OS. Compare summed wall, parallel wait and
  CPU against A/A noise. Require unchanged delivery and a reproducible
  cost reduction. If either fails, revert the advisor change and restore
  the previous hook through the normal deployment path. No state format,
  cursor, registry, manifest or Stop change is needed.

[advisor]: https://github.com/hrmtz/claude-harness/blob/025188b4fc819915ae29ccbe5676e46fa5198ab4/plugins/harness-formation/hooks/mailbox_unread_advisor.sh#L12-L110
[inbox]: https://github.com/hrmtz/claude-harness/blob/025188b4fc819915ae29ccbe5676e46fa5198ab4/plugins/harness-formation/bin/formation#L3323-L3351
[identity]: https://github.com/hrmtz/claude-harness/blob/025188b4fc819915ae29ccbe5676e46fa5198ab4/plugins/harness-formation/lib/mailbox_delivery.sh#L460-L581
[read]: https://github.com/hrmtz/claude-harness/blob/025188b4fc819915ae29ccbe5676e46fa5198ab4/plugins/harness-formation/lib/mailbox.sh#L169-L181
[stop]: https://github.com/hrmtz/claude-harness/blob/025188b4fc819915ae29ccbe5676e46fa5198ab4/plugins/harness-formation/hooks/mailbox_unread_stop_gate.sh#L20-L70
