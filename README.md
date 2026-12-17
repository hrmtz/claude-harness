# claude-harness

> 🇯🇵 [日本語版 README はこちら](./README_ja.md)

Operational harness for [Claude Code](https://claude.com/claude-code), distilled from self-hosted production use.

> **Why a "harness"?** LLM agents fail in patterned ways — credential leaks, recovery loops, premature script generation. Behavioral rules in `CLAUDE.md` catch some of these, but the same incidents repeat. This marketplace ships **structural** fixes (hooks, guards, reflexive context injection) that don't rely on the agent remembering.

## Plugins

| Plugin | What it does | Trigger |
|---|---|---|
| **harness-core** | Defense-in-depth hook set (`hooks/hooks.json` is authoritative). Flagship trio: credential value scrub (PostToolUse) + dangerous bash guard (PreToolUse) + admission-keyword workflow reminder (UserPromptSubmit); plus branch-policy / rotation-propagation / 真田 auto-backup guards, session-context rails, and a Stop/SubagentStop security-review depth gate. | Every Bash call, user prompt, and session stop |
| **harness-magi** | Claude-side contract mirror for multi-perspective preflight. It fails closed until a Claude-native structural runner ships; use the working `harness-magi-codex` companion for MELCHIOR/BALTHASAR/CASPAR fan-out and cross-family review. | Walltime ≥ 2h, ≥ 100M row DML, non-reversible cutover, new pipeline layer, ≥ $10 spend, or long-poll scripts |
| **harness-rails** | Operational safety rails for long-running ops: pre-flight algorithm fitness CLI (working set vs RAM), in-flight heartbeat + cron watcher (stale + ETA overrun), Discord notify, and opt-in gh issue emit. Human-in-loop only — no auto-kill. | Long-running operations (> 1h walltime); watcher runs via cron `*/1 * * * *` |
| **harness-formation** | Spawn and coordinate Claude Code, Codex, Kimi or Grok workers in tmux panes. Append-only jsonl mailbox with session-scoped identity, auto-relay daemon, credential-safe body guard. | Tasks that justify hours of wall time and need live observability or mid-flight redirection |
| **harness-craft** | Behavioral craft skills distilled from [obra/superpowers](https://github.com/obra/superpowers) (MIT): `skill-tdd` (author skills via RED-GREEN-REFACTOR pressure testing, structural-first entry gate), `atomized-briefing` (context-free 2-5 min task plans for formation workers / subagent dispatch), `root-cause-debugging` (Iron Law + 3-failed-fixes escalation to dual-magi-review), plus the harness-original `calibrated-verification` (every checker ships a known positive + negative control and prints its denominator; [#281](https://github.com/hrmtz/claude-harness/issues/281)). Superpowers teaches, harness enforces — this is the explicitly-behavioral annex, wired into the enforcing half. | Authoring a SKILL.md, briefing a formation worker / subagent plan, any debugging session, or writing/trusting a verification script |
| **harness-kimi** | Port of harness-core to Kimi Code CLI via its **native** hook API (Kimi >= 0.28). `install-kimi-hooks.sh` writes `[[hooks]]` entries into `~/.kimi-code/config.toml` from the shared overlay; Kimi's payload is Claude-shaped snake_case and honors the hookSpecificOutput JSON contract, so the same guards fire unmodified and `lib.sh` absorbs the remaining deltas (`.tool_output`, wire.jsonl resolution) ([#54](https://github.com/hrmtz/claude-harness/issues/54), [docs/kimi_hooks.md](./docs/kimi_hooks.md)). Plus project-level `AGENTS.md` (behavioral) and a periodic session-log scrubber. Supersedes the BASH_ENV interception layer (#52, deprecated). | Every Kimi session; `bash install-kimi-hooks.sh` + cron scrubber every minute |
| **harness-grok** | Port of harness-core/rails to the Grok CLI via its **native** hook API. `install-grok-hooks.sh` writes `~/.grok/hooks/harness.json` from the shared overlay; `lib.sh` absorbs Grok's camelCase payload (`toolInput`/`toolName`/`sessionId`) and `{"decision":"deny"}` output shape so the same guards fire ([docs/grok_hooks.md](./docs/grok_hooks.md)). Closes a fail-open where a Grok payload silently passed the guard. | Every Grok session; `bash install-grok-hooks.sh` + `[compat.claude] hooks = false` to avoid double-fire |

More plugins are planned (CLAUDE.md persona templates, repo-init skeleton). See [GitHub issues](https://github.com/hrmtz/claude-harness/issues) for status.

## Install

```bash
# in Claude Code
/plugin marketplace add github:hrmtz/claude-harness
/plugin install harness-core@claude-harness
```

After install, Claude Code auto-wires the hooks via `${CLAUDE_PLUGIN_ROOT}/hooks/hooks.json`. No manual `~/.claude/settings.json` edit needed.

The hooks need `bash` 3.2+, `jq`, `rg` and `python3` 3.10+ **with PyYAML**.
macOS ships neither PyYAML nor a new enough `python3`; without PyYAML the
guard denies every `sops exec-env`. See
[harness-core Dependencies](./plugins/harness-core/README.md#dependencies).

Codex uses the native repository marketplace in `.agents/plugins/`. See
[`docs/codex_plugins.md`](./docs/codex_plugins.md) for install, trust, legacy
hook migration, update, enable/disable, and uninstall instructions.

### Verify install

```bash
# credential scrub regression tests use synthetic secret-shaped fixtures
python3 plugins/harness-core/tests/test_value_scrub_jwt.py

# trigger bash guard: try a forbidden pattern
sops -d secrets.enc.yaml
# expected: PreToolUse blocks with explanation
```

## Manual install (without plugin marketplace)

If you'd rather copy the files directly:

```bash
git clone https://github.com/hrmtz/claude-harness
mkdir -p ~/.claude/hooks
cp -r claude-harness/plugins/harness-core/hooks/* ~/.claude/hooks/
cp claude-harness/plugins/harness-core/lib/portable.sh ~/.claude/hooks/portable.sh
# then add to ~/.claude/settings.json — see plugins/harness-core/README.md
```

## Philosophy

This marketplace is one half of a larger system. The other half is the philosophy + memory + persona doc:

- **`docs/CLAUDE_HARNESS_DISTILLED.md`** — full design rationale (3-tier memory, 真田/松岡/仗助 persona stack, SOPS 2-command rule, 8 incident timeline → structural fix)
- **`docs/credential_eradication.md`** — redact-over-delete incident procedure and value-safe zero-copy verification

Read the distilled design first if you want to understand *why* these hooks
exist before installing them.

## Status

- ✅ `harness-core` — production-tested locally
- ⚠️ `harness-magi` — Claude contract mirror; fail-closed until a Claude-native structural runner ships. Use `harness-magi-codex` for the working protocol.
- ✅ `harness-rails` — production-tested locally on 165M-row HNSW build (see [docs/INCIDENT_23H_HNSW.md](./docs/INCIDENT_23H_HNSW.md))
- ✅ `harness-formation` — `formation` skill + CLI for Claude Code, Codex, Kimi and Grok workers, session-scoped mailbox identity
- ✅ `harness-kimi` — native-hook port for Kimi Code CLI >= 0.28 (BASH_ENV layer deprecated); see [plugins/harness-kimi/README.md](./plugins/harness-kimi/README.md)
- ✅ `harness-grok` — native-hook port for Grok CLI; Phase 1 signed off by Grok Verifier 2026-07-03 ([docs/grok_hooks.md](./docs/grok_hooks.md) Verification record)
- ✅ `harness-craft` — 3 behavioral skills distilled from obra/superpowers v6.x ([#90](https://github.com/hrmtz/claude-harness/issues/90))
- ⏳ `harness-claude-md-template` — paste-able CLAUDE.md skeleton

## License

MIT — see `LICENSE`.
