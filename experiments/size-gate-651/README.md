# Size limit in front of the deny-capable guards (#651)

Synthetic payloads only. mac host: codex-cli 0.179.0, Claude Code 2.1.352, bash 3.2 and
Homebrew Python. linux host: aarch64 container, Python 3.12.3, bash 5.2.21, no network.

## Real CLIs, before (origin/dev dispatcher) and after

Each trial is an isolated HOME (and CODEX_HOME / CLAUDE_CONFIG_DIR) with a loopback
model; the hook is the registered `hooks.json` command with its 5 s timeout, reaching
the dispatcher under test through `~/.local/bin/harness-hook`. The model asks once for
a command the guard denies, padded so that the guard is slow (#640). The tool ran iff
MARKER exists.

| CLI | guard, padding | before | after |
|---|---|---|---|
| Codex 0.179.0 (`codex_size_probe.py`, local marketplace plugin) | pg_rotation, 150 KB | **ran 2/2** (hook killed at 5.04-5.05 s) | blocked 2/2 by the size gate (deny, 0.04-0.05 s) |
| | pg_rotation, small (control) | blocked 2/2 by the guard | blocked 2/2 by the guard |
| | subaruedit, 800 KB | blocked 2/2 by the guard (4.67-4.68 s, just under the timeout here) | blocked 2/2 by the size gate (0.05-0.06 s) |
| | subaruedit, small (control) | blocked 2/2 by the guard | blocked 2/2 by the guard |
| Claude Code 2.1.352 (`claude_size_probe.py`, `--settings` hook, `-p --permission-mode dontAsk`) | pg_rotation, 150 KB | **ran 2/2** (hook killed at 5.07 s) | blocked 2/2 (ask, which `dontAsk` cannot prompt; 0.09 s) |
| | pg_rotation, small (control) | blocked 2/2 by the guard | blocked 2/2 by the guard |

## Added dispatcher cost (`dispatch_cost.py`, 60 runs each, interleaved)

| case | mac added p50 | linux added p50 |
|---|---|---|
| gated guard, PreToolUse, 92 B | +4.7 ms | +1.4 ms |
| gated guard, PreToolUse, 60 KB | +6.8 ms | -0.1 ms |
| guard not gated, PreToolUse | -0.9 ms | +0.1 ms |
| gated guard (futg), PostToolUse, 155 B | +5.4 ms | +1.4 ms |
| gated guard (futg), PostToolUse, 1 MB (the gate reads the event) | +28.1 ms | +15.1 ms |
| Stop hook, not gated | +1.6 ms | -0.5 ms |

mac load1 was 5-9 during the run, so its p99 values in `results/` are noisy.

```bash
git show origin/dev:plugins/harness-core/bin/harness-hook > /tmp/old && chmod 755 /tmp/old
python3 experiments/size-gate-651/dispatch_cost.py --old /tmp/old --runs 60
cp /tmp/old plugins/harness-core/bin/harness-hook.before-651   # same checkout; remove afterwards
PROBE_TMP="$(mktemp -d)" python3 experiments/size-gate-651/codex_size_probe.py --guard pg_rotation_propagation_guard.sh \
    --dispatcher plugins/harness-core/bin/harness-hook.before-651 --label before --pad 150000
PROBE_TMP="$(mktemp -d)" python3 experiments/size-gate-651/claude_size_probe.py \
    --dispatcher plugins/harness-core/bin/harness-hook --label after --pad 150000
```
