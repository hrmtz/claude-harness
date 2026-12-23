# Hook latency vs configured timeout (#640)

Claude Code 2.1.352 runs the tool call when a PreToolUse hook exceeds its
`timeout` (measured in #640). Any blocking guard that can be pushed past its
timeout by its input is therefore bypassable. These scripts measure which of
our blocking PreToolUse hooks can be, and at what input size.

## Scripts

- `time_hooks.py`: times each blocking PreToolUse hook (harness-core and
  harness-rails) through this checkout's `harness-hook` dispatcher, with a
  Claude-shaped payload on stdin, scratch HOME/cwd/state, one hook process at a
  time. Input sizes 1 KB, 10 KB, 100 KB, 1 MB; shapes are ordinary large tool
  inputs (long line, many lines, sequential `$(...)`, nested `"$(echo ...)"`,
  many quoted args, heredoc; Write/Edit content as Markdown, Python with SQL,
  shell; long Read paths). Each hook also gets a positive and a negative control
  from its own tests, a "filler + positive" input that puts the trigger
  after the filler (so the guard must reach the end of the input to decide),
  "positive + long_arg" (the blocked command with one long argument) and, where
  one was found by hand, a slow deny-path input (`SLOW_DENY`). `--shapes` and
  `--repeat` narrow a rerun. Results and the table: `RESULTS.md`, `results/`.
  Runs are killed at `--cap` (30 s); a shape stops at its first size past the
  timeout. It waits while the 1-minute load is above `--max-load` (20) and
  records the load of every run.

      python3 time_hooks.py --self-check
      python3 time_hooks.py --out results.jsonl          # full batch
      python3 time_hooks.py --sizes 1024 --only bash_command_guard --out x.jsonl

  Exit 3 if any control decision differs from the expected one.

- `codex_timeout_probe.py`: one `codex exec` per trial against the loopback
  model of `../compact-knobs-415/probe.py`, isolated HOME/CODEX_HOME, a toy
  PreToolUse hook (timeout 2 s) that sleeps 6 s and then denies, plus a deny
  control and a no-decision control. Reports whether the tool call ran.

Not covered: annotate-only PreToolUse hooks (they cannot deny, so their timeout
bypasses nothing), `powershell_guard.sh` (constant `exit 2`), non-PreToolUse
events.
