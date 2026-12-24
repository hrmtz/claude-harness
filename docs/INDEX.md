# Documentation Index

Start with the [root README](../README.md): what the harness does on each CLI and how to install it.

## Plugins

| Doc | Topic |
|---|---|
| [`harness-core`](../plugins/harness-core/README.md) | Shell and file-read guards, credential scrubbers, other registered hooks |
| [`harness-rails`](../plugins/harness-rails/README.md) | Checks before and during long-running operations |
| [`harness-formation`](../plugins/harness-formation/README.md) ([日本語](../plugins/harness-formation/README_ja.md)) | Worker agents in tmux panes; the [skill](../plugins/harness-formation/skills/formation/SKILL.md) has the full command reference |
| [`harness-magi`](../plugins/harness-magi/README.md) | Review skills for Claude Code |
| [`harness-magi-codex`](../plugins/harness-magi-codex/README.md) | Review runner for Codex |
| [`harness-kimi`](../plugins/harness-kimi/README.md) | Kimi installers, rules and session-log scrubber |

## Hooks per CLI

| Doc | Topic |
|---|---|
| [`codex_plugins.md`](codex_plugins.md) | Codex: install, approve, update, uninstall |
| [`codex_hooks.md`](codex_hooks.md) | Codex: how its hooks behave |
| [`kimi_hooks.md`](kimi_hooks.md) | Kimi: native hooks, and the retired BASH_ENV layer |
| [`grok_hooks.md`](grok_hooks.md) | Grok: setup, coverage, limits |
| [`agy_hooks.md`](agy_hooks.md) | Antigravity: install, checks, coverage |

## Operation

| Doc | Topic |
|---|---|
| [`runbooks/codex-deploy.md`](runbooks/codex-deploy.md) | Update Codex hooks on a shared host |
| [`hook_wiring_drift.md`](hook_wiring_drift.md) | Nightly check of the registered hooks; how sync writes the live settings |
| [`hook_removal_stage2_runbook.md`](hook_removal_stage2_runbook.md) | Remove two retired hooks from each host |
| [`credential_eradication.md`](credential_eradication.md) | After a leak: redact and verify |
| [`claude_accounts.md`](claude_accounts.md) | Fixed Claude logins for Formation roles, MCP server sync |
| [`hippocampus_jsonl_backup.md`](hippocampus_jsonl_backup.md) | Session transcript backup |
| [`jev-verdict.md`](jev-verdict.md) | Calibration of the optional finding check |
| [`DOC_AUDIT_RUNBOOK.md`](DOC_AUDIT_RUNBOOK.md) | Check the documents against the code |

## Design

| Doc | Topic |
|---|---|
| [`CLAUDE_HARNESS_DISTILLED.md`](CLAUDE_HARNESS_DISTILLED.md) | Why the harness exists: memory tiers, personas, SOPS rules |
| [`PHILOSOPHY_RAIL_LEVELS.md`](PHILOSOPHY_RAIL_LEVELS.md) | The 4-level rail model |
| [`HOOK_OUTPUT_DESIGN.md`](HOOK_OUTPUT_DESIGN.md) | How hook messages should be worded |
| [`ROADMAP.md`](ROADMAP.md) | Architecture, open work, decisions |
| [`designs/`](designs/), [`design/`](design/) | Design documents. The status line at the top says whether one was built |

## Records

These describe the day they were written and are not updated.

- Incidents: [23-hour HNSW build](INCIDENT_23H_HNSW.md), [embedding run](INCIDENT_V3_EMBED_5_VIOLATIONS.md),
  [WSL host restart](INCIDENT_WSL_HOST_RESTART_ATTEMPT_2026-08-15.md),
  [false roundtrip](INCIDENT_EPIFAN_FALSE_ROUNDTRIP_2026-08-16.md)
- [`handouts/`](handouts/), [`reports/`](reports/), [`redteam/`](redteam/), [`magi/`](magi/), [`evidence/`](evidence/)
- Release notes: [v2.0.0](releases/v2.0.0.md) ([日本語](releases/v2.0.0_ja.md)), [GitHub releases](https://github.com/hrmtz/claude-harness/releases); [`releases/`](releases/) has two older ones
