# Keep standard Claude workers as the default (#415)

**Standard completed 3/3 audits. Lean completed 0/3.** Each standard worker read all
40 ranges and returned 20/20 correct owners. All three lean workers stopped
halfway through file 4 after three compactions. Claude Code reported
`Autocompact is thrashing`. None submitted a final answer.

The [preregistered rule](https://github.com/hrmtz/claude-harness/blob/ab2d0be2f9d66ed32b1bcfa33a44ed54a124638f/experiments/lean-415/REPORT.md)
required ≥20% lower median weighted usage and six complete, correct audits.
Lean used **77.13% less per attempt** (USD 2.0776 vs 9.0858). Early termination
failed the completion requirement. Cost per completed lean audit is undefined.

## Results

The 5-minute column is a subset of cache writes. Other writes had a 1-hour
TTL. The correct count covers owners in the final submission only.

| Pair | Launch | Requests | Compacts | Ranges | Correct | Input | Cache write | 5-minute | Cache read | Output | USD |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Standard | 44 | 0 | 40 | 20 | 627 | 695486 | 0 | 16827900 | 8482 | 9.1016160 |
| 1 | Lean | 9 | 3 | 7 | 0 | 53901 | 203089 | 491 | 588912 | 7125 | 2.0991254 |
| 2 | Standard | 44 | 0 | 40 | 20 | 627 | 693110 | 0 | 16827689 | 8379 | 9.0805058 |
| 2 | Lean | 9 | 3 | 7 | 0 | 53901 | 200718 | 525 | 590928 | 6984 | 2.0776386 |
| 3 | Standard | 44 | 0 | 40 | 20 | 627 | 693276 | 0 | 16831620 | 8539 | 9.0858200 |
| 3 | Lean | 9 | 3 | 7 | 0 | 53901 | 200412 | 477 | 590610 | 6622 | 2.0680310 |
| All | Standard | 132 | 0 | 120 | 60 | 1881 | 2081872 | 0 | 50487209 | 25400 | 27.2679418 |
| All | Lean | 27 | 9 | 21 | 0 | 161703 | 604219 | 1493 | 1770450 | 20731 | 6.2447950 |

| Per attempt | Standard median (min–max) | Lean median (min–max) |
|---|---:|---:|
| Input | 627 (627–627) | 53,901 (53,901–53,901) |
| Cache write | 693,276 (693,110–695,486) | 200,718 (200,412–203,089) |
| Cache read | 16,827,900 (16,827,689–16,831,620) | 590,610 (588,912–590,928) |
| Output | 8,482 (8,379–8,539) | 6,984 (6,622–7,125) |
| All tokens | 17,532,495 (17,529,805–17,534,062) | 852,531 (851,545–853,027) |
| Session USD | 9.0858 (9.0805–9.1016) | 2.0776 (2.0680–2.0991) |
| Assistant responses only, USD | 8.9393 (8.9341–8.9549) | 1.7118 (1.7065–1.7298) |

**Equal progress, exploratory.** Through the request issuing Read 7, all six
had nine assistant responses and six prior range results. Lean's median
response cost was **30.07% higher** (USD 1.7118 vs 1.3161). Median cache reads
fell from 783,670 to 384,343, but 1-hour writes rose from 141,154 to 200,193.
This excludes auxiliary work such as compaction.

## Method and limits

- On 2026-12-18, six fresh Claude Code 2.1.352 sessions used the same
  Formation launcher (`f77703f`), worktree and briefing. Every paid response
  and session snapshot reported `claude-opus-5-5`. No subjects were replaced.
- We regenerated the files from [#414](https://github.com/hrmtz/claude-harness/pull/414)
  byte for byte. Full-file reads had hit the normal 25k-token Read limit.
  We fixed two reads per file (lines 1–425 and 426–851) and verified each
  call and returned line in order. Bootstrap opened the brief via Read or
  Bash. The audit used one Read per response.
- Requests count unique `(message.id, requestId)` pairs with per-counter maxima
  across blocks, excluding zero-usage synthetic stops. Compactions count
  system `compact_boundary` events. Session totals use the last cumulative
  `cost-state.modelUsage`. [Opus 5.5 prices](https://platform.claude.com/docs/en/about-claude/pricing)
  (USD 4 input, 5/8 writes, 0.20 reads, 20 output per million tokens)
  reproduced `totalCostUSD` for all six.
- The shared weekly `used_percent` reported by `capacity-oracle` rose one
  percentage point. Per-worker quota changes remain unknown. Three pairs on one large-read
  task, uncontrolled cache warmth and bundled changes to the window
  (120k vs 1M), MCP, plugins and skills limit generalization.

## Reproduce

Run in a clean worktree with Python 3.10+ and a fresh fixture directory.

```bash
script=experiments/lean-415/measure.py
python3 "$script" selftest
python3 "$script" fixture formation/briefings/lean-415
unset CLAUDE_CODE_AUTO_COMPACT_WINDOW FORMATION_CLAUDE_MCP_CONFIG FORMATION_CLAUDE_LEAN
brief=formation/briefings/lean-415/audit.md
FORMATION_CLAUDE_LEAN=1 formation spawn --cli claude --model claude-opus-5-5 "$brief" audit415-a1
formation spawn --cli claude --model claude-opus-5-5 "$brief" audit415-b1
```

Wait for both final answers or terminal errors. We stopped each verified
Claude process with SIGTERM to flush snapshots, then ran `formation reap`
for each worker before starting the next pair. Repeat for `audit415-a2`
standard then `audit415-b2` lean, then `audit415-a3` lean and `audit415-b3`
standard. Pass the six local `~/.claude/projects/<project>/<session>.jsonl` paths
to `python3 "$script" report` in any order. Worker names identify the arms.
