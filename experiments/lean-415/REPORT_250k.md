# Lean Claude completed the audit at 250k and 400k (#415)

**Keep standard 1M as the default.** All six lean workers read every range
and submitted 20/20 correct owners. Median weighted session usage fell
**2.50% at 250k** and **1.35% at 400k**. Both missed the
[preregistered](https://github.com/hrmtz/claude-harness/blob/2c14dd7c7661fab10e77130a68905ed6d423f719/experiments/lean-415/REPORT_250k.md)
20% reduction, which required a median at or below USD 7.268656.

| Launch | Full audit and 20/20 | One Read per response | Compactions per run | Median session USD (min–max) | Change vs 1M |
|---|---:|---:|---:|---:|---:|
| Standard 1M | 3/3 | 3/3 | 0 | 9.0858 (9.0805–9.1016) | — |
| Lean 250k | 3/3 | 2/3 | 4 | 8.8583 (8.7038–8.9083) | −2.50% |
| Lean 400k | 3/3 | 3/3 | 2 | 8.9629 (8.9432–8.9992) | −1.35% |

For an opt-in lean worker on this task, **400k** was the only tested window
where all three workers followed the full protocol. At [120k](REPORT.md),
all three stopped after seven ranges. At 250k, run 2 requested both halves
of `part-09.txt` in response 19. The two results matched lines 1–425 and
426–851 in order. We retained that run in every usage comparison and
counted it as a protocol failure. Both compliant 250k runs also exceeded
the cost threshold.

## Equal progress and session usage

The exploratory comparison ends with the request issuing Read 40. Each
worker had received 39 results. This took 42 assistant responses, or 41
for `250k-2`. The final column includes auxiliary work such as compaction.
Amounts are median USD equivalents under the [task 1 weights](REPORT.md).

| Launch | Through Read 40 | Change vs 1M | All assistant responses | Full session |
|---|---:|---:|---:|---:|
| Standard 1M | 8.5194 | — | 8.9393 | 9.0858 |
| Lean 250k | 8.0907 | −5.03% | 8.2980 | 8.8583 |
| Lean 400k | 8.4250 | −1.11% | 8.6323 | 8.9629 |

Median raw token counts fell 60.59% at 250k and 42.67% at 400k. Lean
reduced cache reads but increased cache writes. Each 1-hour write token
carried 40 times the weight of a cache read. Moving from standard to 250k
reduced median cache reads from 16,827,900 to 5,937,643 while median writes
rose from 693,276 to 884,834. Uncached input and output also increased.

## Per-session measurements

Run IDs omit `audit415-`. Requests count unique assistant responses.
Read requests count responses that issued at least one policy Read.
Peak is the largest sum of uncached input, cache writes and cache reads
in a single observed assistant request. Margin is the configured window
minus that peak. It does not predict when automatic compaction will start.

| Run | Requests | Read requests | Peak | Margin | Input | Cache write | Cache read | Output | Session USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| b1 | 44 | 40 | 714,387 | 285,613 | 627 | 695,486 | 16,827,900 | 8,482 | 9.1016160 |
| a2 | 44 | 40 | 714,291 | 285,709 | 627 | 693,110 | 16,827,689 | 8,379 | 9.0805058 |
| b3 | 44 | 40 | 714,457 | 285,543 | 627 | 693,276 | 16,831,620 | 8,539 | 9.0858200 |
| 250k-1 | 44 | 40 | 205,328 | 44,672 | 71,808 | 884,834 | 5,937,643 | 15,243 | 8.8582926 |
| 250k-2 | 43 | 39 | 204,630 | 45,370 | 72,345 | 867,849 | 5,934,286 | 14,241 | 8.7038492 |
| 250k-3 | 44 | 40 | 204,847 | 45,153 | 72,347 | 885,299 | 6,128,799 | 15,536 | 8.9082598 |
| 400k-1 | 44 | 40 | 367,256 | 32,744 | 35,757 | 848,447 | 8,986,212 | 11,753 | 8.9629064 |
| 400k-2 | 44 | 40 | 367,607 | 32,393 | 36,296 | 848,168 | 9,174,252 | 11,692 | 8.9992184 |
| 400k-3 | 44 | 40 | 365,785 | 34,215 | 36,296 | 846,339 | 9,159,845 | 9,766 | 8.9431850 |

All writes had a 1-hour TTL. The final `cost-state.modelUsage` counters
reproduced `totalCostUSD` for all nine sessions at USD 4 per million input
tokens, 8 for writes, 0.20 for reads and 20 for output. The three sessions
per launch totaled USD 27.2679418 (1M), 26.4704016 (250k) and 26.9053098
(400k). The shared weekly `capacity-oracle` gauge rose two percentage points.
It cannot identify any worker's individual quota use.

## Method and limits

- On 2026-12-18 we ran three fresh 250k/400k pairs and reused the three
  standard 1M sessions from [#422](https://github.com/hrmtz/claude-harness/pull/422).
  Claude Code 2.1.352 reported `claude-opus-5-5` throughout. Formation's
  launcher at `093f096` matched task 1. No subjects were replaced.
- The briefing differed only in the worktree path. We checked all 360
  returned ranges against the original 20 files. Their concatenated SHA-256
  was `dbc1f53fb0671607af911c70d5127a845886d82a5936e2ad2bbfc7df9af1f0ac`.
  We scored only the final submission, counted system `compact_boundary`
  events and deduplicated responses by `(message.id, requestId)` using the
  maximum of each counter.
- The controls ran earlier. Cache warmth was uncontrolled, and lean also
  changes MCP, plugins and skills relative to standard. Three trials per
  setting on one large-read task give limited evidence about other workloads.

## Reproduce

Use a fresh fixture directory. Launch the first pair with these commands.

```bash
script=experiments/lean-415/measure.py
python3 "$script" selftest
python3 "$script" fixture formation/briefings/lean-415
unset CLAUDE_CODE_AUTO_COMPACT_WINDOW FORMATION_CLAUDE_MCP_CONFIG FORMATION_CLAUDE_LEAN
brief=formation/briefings/lean-415/audit.md
FORMATION_CLAUDE_LEAN=1 CLAUDE_CODE_AUTO_COMPACT_WINDOW=250000 \
  formation spawn --cli claude --model claude-opus-5-5 "$brief" audit415-250k-1
FORMATION_CLAUDE_LEAN=1 CLAUDE_CODE_AUTO_COMPACT_WINDOW=400000 \
  formation spawn --cli claude --model claude-opus-5-5 "$brief" audit415-400k-1
```

Wait for both final answers or terminal errors. As in [task 1](REPORT.md),
send SIGTERM to each verified Claude process to flush its snapshot, then
run `formation reap` for each ID. Repeat with suffix `-2` (400k first),
then `-3` (250k first). Run `python3 "$script" report` twice. Each invocation
takes the three standard JSONL files (`b1`, `a2`, `b3`) plus all three JSONL
files for one lean window in any order. Transcripts stay local.
