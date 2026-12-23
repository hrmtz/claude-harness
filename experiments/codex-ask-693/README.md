# Codex and PreToolUse `ask` (#693)

All runs: codex-cli 0.179.0, mac host, the loopback fixture model of
`../compact-knobs-415/probe.py` (no login, key or real config is read), an
isolated HOME and CODEX_HOME per trial, and a model that asks once for
`exec_command touch MARKER`. The tool ran iff MARKER exists.

| probe | hook decision | result |
|---|---|---|
| `codex_ask_probe.py` (`codex exec`, toy hook in `config.toml`) | `ask` | **ran 4/4** (approval `never` 2/2, `on-request` 2/2), no warning |
| | `deny` (control) | blocked 4/4 |
| | none (control) | ran 4/4 |
| `codex_tui_ask_probe.py` (interactive TUI in a private tmux server; screen read only, no keystrokes after launch) | `ask` | **ran 4/4**, prompted 0/4; screen: "Hook failed: PreToolUse hook returned unsupported permissionDecision:ask" 4/4 |
| | `deny` (control) | blocked 4/4 |
| | none (control) | ran 4/4 |
| `codex_futg_probe.py` (`codex exec`, a local marketplace plugin, so the Codex plugin host sets the environment; the real `fabricated_user_turn_guard.py`) | quarantined, before (origin/dev ccdf09e) | **ran 2/2** |
| | quarantined, after (this change) | blocked 2/2, reason shown 2/2 |
| | not quarantined (control), before / after | ran 2/2 / ran 2/2 |

In the plugin runs the hook saw `PLUGIN_ROOT` and `CLAUDE_PLUGIN_ROOT`, and no
`HARNESS_CHASSIS` (8/8), which is the Codex signal `hook_compat.is_codex` uses.

Results: `results/` (one JSON line per trial; Codex output and screen text are
reduced to flags).

```bash
# from the repository root; CODEX_REAL_BIN when `codex` on PATH is a wrapper
PROBE_TMP="$(mktemp -d)" python3 experiments/codex-ask-693/codex_ask_probe.py --trials 2 --out ask.jsonl
PROBE_TMP="$(mktemp -d)" python3 experiments/codex-ask-693/codex_tui_ask_probe.py --trials 2 --out tui.jsonl
mkdir before && for f in fabricated_user_turn_guard.py hook_compat.py guard_heredocs.py; do
  git show origin/dev:plugins/harness-core/hooks/$f > before/$f; done
PROBE_TMP="$(mktemp -d)" python3 experiments/codex-ask-693/codex_futg_probe.py --hooks before --label before --out futg.jsonl
PROBE_TMP="$(mktemp -d)" python3 experiments/codex-ask-693/codex_futg_probe.py --hooks plugins/harness-core/hooks --label after --out futg.jsonl
```

The TUI probe needs a short `PROBE_TMP` path: the tmux socket lives under it
(Unix socket paths are limited to about 104 bytes).
