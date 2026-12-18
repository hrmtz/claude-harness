# Does lean Claude launch save usage on the same audit? (#415)

## Decision rule set before launch

Recommend lean as the default only if the median weighted cost per session
falls by **at least 20%** relative to standard and **all six** workers return
20/20 correct owners after reading every required range in order. A missing
session, mixed task models or a shortcut leaves the default unchanged.
Twenty percent is a practical hurdle for giving up tools and compacting more
often. With three pairs it is a screening rule, not a significance test.

## Protocol

- Run three pairs of fresh interactive Formation workers at `f77703f`,
  explicitly passing `--cli claude --model claude-opus-5-5` to every spawn.
  Start lean first in pairs 1 and 3, standard first in pair 2. Reap each
  pair before the next. No replacement runs.
- Unset `CLAUDE_CODE_AUTO_COMPACT_WINDOW` and `FORMATION_CLAUDE_MCP_CONFIG`.
  Set `FORMATION_CLAUDE_LEAN=1` for lean only. This compares the entire
  [#414](https://github.com/hrmtz/claude-harness/pull/414) launch change
  (120k vs 1M window, MCP, plugins and skills).
- Use one briefing and the original 20 synthetic files. A full file exceeded
  the normal 25k-token Read limit in #414. Fix two calls per file, lines
  1–425 then 426–851. Check actual Read results separately from scoring
  each unique policy and owner in the final answer.
- From each private Claude JSONL count unique assistant responses by
  `(message.id, requestId)`, taking per-counter maxima across blocks, and
  count system `compact_boundary` events across the whole session. Check
  actual `message.model`. Use the final cumulative `cost-state.modelUsage`
  for session totals when present in all six, since compaction work can be
  missing from assistant rows. Also show assistant-only usage. Without six
  complete snapshots, report that narrower estimate and withhold rollout.
- Weight input, 5-minute writes, 1-hour writes, reads and output respectively
  at $4, $5, $8, $0.20 and $20 per million tokens
  ([Opus 5.5 prices](https://platform.claude.com/docs/en/about-claude/pricing)).
  Report medians and min–max ranges. Shared account usage changes cannot
  identify an individual worker's subscription consumption.
