# claude-harness

> 🇯🇵 [日本語版 README はこちら](./README_ja.md)

Hooks, checks and tools for coding agents: [Claude Code](https://claude.com/claude-code) first, with ports for Codex, Kimi, Grok and Antigravity (`agy`).

LLM agents fail in patterned ways: they leak credentials, loop on recovery, start expensive jobs too early. Rules in `CLAUDE.md` catch some of this, and the same incidents still repeat. This repository puts the rules into hooks, which run whether or not the agent remembers them. They catch mistakes. They are not a sandbox.

## Plugins

| Plugin | What it does |
|---|---|
| [**harness-core**](plugins/harness-core/README.md) | Refuses dangerous shell commands and reads of credential files, redacts credentials in the session log, checks branch and password-rotation rules, backs up files before destructive commands, adds session context. |
| [**harness-rails**](plugins/harness-rails/README.md) | For long-running jobs: a memory-fit check before the start, a heartbeat with a cron watcher, and hooks that ask for a small test before bulk or paid operations. It never kills a job by itself. |
| [**harness-formation**](plugins/harness-formation/README.md) | Starts other agents in tmux panes, on this host or another one, and coordinates them through a mailbox file. |
| [**harness-magi**](plugins/harness-magi/README.md) | Review skills for Claude Code: several independent reviewers plus one from another model family. The one-shot `magi` preflight stops with `ABORT` on Claude Code; it needs the Codex companion. |
| [**harness-magi-codex**](plugins/harness-magi-codex/README.md) | The same reviews run from Codex, with a mechanical gate and a budget. |
| [**harness-kimi**](plugins/harness-kimi/README.md) | Kimi Code CLI: hook installer, `AGENTS.md` rules, session-log scrubber, review skills. |

harness-formation needs harness-core.

## What each CLI gets

| CLI | Hooks come from | Covered | Not covered |
|---|---|---|---|
| Claude Code | plugins | everything above except harness-magi-codex and harness-kimi | |
| Codex | plugins | the same hook files as Claude Code | hosted tools such as web search. **Hooks run only after you approve them in `/hooks`** |
| Kimi ≥ 0.28 | `install-kimi-hooks.sh` | shell and file-read guards, one file-write check, both credential scrubbers | checks at the end of a turn |
| Grok | `install-grok-hooks.sh` | shell guards, the pattern scrubber | file reads and writes, checks at the end of a turn |
| agy (tested on 1.6.2) | plugins | shell, file-read and file-write guards, checks at the end of a turn | redaction of normal tool results: agy does not pass them to hooks |
| Qwen | none | only as a Formation worker, through a separate `formation-qwen` adapter | all hooks |

A hook that crashes or times out usually lets the tool run. Keep the normal permission prompts for risky work.

## Before you install

- `git commit` on `main` is refused in every repository, unless the command contains `HARNESS_ACK_MAIN_COMMIT=1` or `--no-verify`. A push of `main` while it is ahead of `dev` needs `HARNESS_ACK_MAIN_PUSH=1`.
- Claude Code's PowerShell tool is refused. On Windows use WSL2.
- Two hooks are off until you enable them: [Japanese-only replies](plugins/harness-core/README.md#opt-in-japanese-reply-gate) and, on Codex, [automatic tags and releases](plugins/harness-rails/README.md#other-registered-hooks) after a push to `main`.

The hooks need `bash` 3.2+, `jq`, `rg` and `python3` 3.10+ **with PyYAML**. macOS ships neither PyYAML nor a new enough `python3`; without PyYAML the guard denies every `sops exec-env`. See [Dependencies](plugins/harness-core/README.md#dependencies).

## Install

**Claude Code**

```text
/plugin marketplace add hrmtz/claude-harness
/plugin install harness-core@claude-harness
/plugin install harness-rails@claude-harness
/plugin install harness-formation@claude-harness
/plugin install harness-magi@claude-harness
```

Install only what you want. The hooks register themselves. If `~/.claude/settings.json` already names the same scripts, remove those entries, or each hook runs twice. Installing without the marketplace is described in the [harness-core README](plugins/harness-core/README.md#manual-config-without-plugin-install).

The other CLIs use a clone that stays in place:

```bash
git clone https://github.com/hrmtz/claude-harness
cd claude-harness
```

| CLI | Steps |
|---|---|
| Codex | Follow [`docs/codex_plugins.md`](docs/codex_plugins.md): plugins, launcher, approval in `/hooks`. Updates of a shared host follow the [deploy runbook](docs/runbooks/codex-deploy.md) |
| Kimi | `bash install-kimi-hooks.sh`, then start a new session. Rules and scrubber: [harness-kimi README](plugins/harness-kimi/README.md) |
| Grok | `bash install-grok-hooks.sh`, and set `hooks = false` under `[compat.claude]` in `~/.grok/config.toml`, or each hook runs twice. Details: [`docs/grok_hooks.md`](docs/grok_hooks.md) |
| agy | `agy plugin install "$PWD/plugins/harness-core"`, then the same for `harness-rails`. Details: [`docs/agy_hooks.md`](docs/agy_hooks.md) |

### Check that it works

Ask the agent to run this command; the file does not have to exist:

```bash
sops -d secrets.enc.yaml
```

The guard must refuse it and give a reason. An error from `sops` itself means the hooks are not active.

## Optional: faster command guard

A Go version of the shell command guard can answer first, with the shell guard as fallback. It is off by default and one file turns it on or off: [setup](plugins/harness-core/README.md#go-version-of-the-guard-optional).

## Planned

A `CLAUDE.md` skeleton to copy.

Open work is in the [issues](https://github.com/hrmtz/claude-harness/issues).

## Documents

- [`docs/INDEX.md`](docs/INDEX.md) lists all documents.
- [`docs/CLAUDE_HARNESS_DISTILLED.md`](docs/CLAUDE_HARNESS_DISTILLED.md) (Japanese) explains why the hooks exist. Read it before you install them.
- [`docs/releases/v2.0.0.md`](docs/releases/v2.0.0.md): what changed in v2.0.0.
- [`docs/ROADMAP.md`](docs/ROADMAP.md) has the architecture and the decisions.

## License

MIT — see [`LICENSE`](LICENSE).
