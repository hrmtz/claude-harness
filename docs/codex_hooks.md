# Codex Hooks — Discovery Notes and Setup

## Background

This document records the investigation that established Codex hooks work,
and the setup procedure for wiring harness hooks into Codex.

---

## How current Codex hooks work

### Stable lifecycle feature

The canonical feature is `hooks`, currently reported as stable. The former
`plugin_hooks` feature has been removed and must not be enabled or documented
as a prerequisite. Matching hooks from all active config and plugin sources are
merged, and matching command hooks for an event run concurrently.

Codex discovers inline hook tables in `config.toml`, adjacent `hooks.json`
files, and enabled plugins. User hooks load independently of project trust;
project-local hooks require the project config layer to be trusted.

### Why this was confusing

Binary strings analysis showed `"No plugin hooks."` and `"[TODO: ./hooks.json]"`.
The TODO is in a help-text template, not in the execution path. The blocking
code (`"$Command blocked by PreToolUse hook:"`, `HookStartedEvent`,
`HookCompletedEvent`) IS present and functional.

---

## Hook config format

Hooks can live inline in `~/.codex/config.toml`, in an adjacent
`~/.codex/hooks.json`, or in an enabled plugin. This installer owns a marked
inline TOML block:

```toml
[[hooks.PreToolUse]]
matcher = "Bash"            # regex matched against tool_name; omit to match all

[[hooks.PreToolUse.hooks]]
type    = "command"
command = "bash /path/to/hook.sh"
timeout = 5                 # seconds

[[hooks.PostToolUse]]
matcher = "Bash"

[[hooks.PostToolUse.hooks]]
type    = "command"
command = "bash /path/to/hook.sh"
timeout = 10

[[hooks.UserPromptSubmit]]  # no matcher for prompt hooks

[[hooks.UserPromptSubmit.hooks]]
type    = "command"
command = "bash /path/to/hook.sh"
timeout = 5

```

Supported command-hook events: `PreToolUse`, `PostToolUse`, `UserPromptSubmit`,
`PermissionRequest`, `PreCompact`, `PostCompact`, `SessionStart`,
`SessionEnd`, `SubagentStart`, `SubagentStop`, and `Stop`.

Tool matchers cover shell launches and `exec_command` as `Bash`, `apply_patch`
(also aliased as `Edit` and `Write`), MCP tool names, and most local function tools.
`spawn_agent` also matches `Agent`. Hosted tools such as `WebSearch` do not
currently traverse the local tool-hook path.

### Unified exec and stdin (#541)

In non-interactive `codex --no-daemon exec` on macOS with codex-cli 0.179.0,
`--sandbox read-only` and approval policies `never` and `on-request`, only
the launch triggered `PreToolUse`. The TTY launch carried `tool_name: "Bash"`, a top-level
`turn_id` and only `command` in `tool_input`. Sending input with `write_stdin`
produced no further pre-hook event or visible approval request. The
[Codex tool coverage guide](https://learn.chatgpt.com/docs/hooks#tool-coverage)
also describes polling and delivery of the original command's `PostToolUse`.
The results apply to 0.179.0 only. The interactive TUI, daemon mode,
`workspace-write`, `--dangerously-bypass-approvals-and-sandbox`, and their
approval flows were not measured.

The launch event has no TTY flag, so the guard applies the same check with
or without a TTY. It recognizes `bash`, `sh`, `dash`, `zsh`, `ksh`, `fish`, `ash`,
`mksh`, `$SHELL` and `$0` in command position. If a shell would read commands
from session input, the guard refuses the launch. Pass a complete command with
`-c` or provide a script file. The guard also checks nested shell commands
and `eval` up to the scanner's depth limit.
Here-documents, literal script files and recognized producers such as
`printf` can supply a script. An unknown pipeline source may still be refused.

Long-running non-shell processes still use the usual checks. The launch
check cannot determine how arbitrary programs use later input. Additional
shells, implicit shell wrappers, REPLs, `script`, `tmux`, remote sessions
and container consoles have no general protection from this check. See
[#580](https://github.com/hrmtz/claude-harness/issues/580).

### Shell calls from code mode

In non-interactive `codex --no-daemon exec` on codex-cli 0.179.0, each
`tools.exec_command` inside a JavaScript `exec` triggered `PreToolUse` as
`Bash`. The only `tool_input` field was `command` (string). The existing
Bash matcher caught the marker command. Its denial rejected the inner
promise and the marker produced no output, consistent with
[Codex hooks](https://learn.chatgpt.com/docs/hooks).

The [#542](https://github.com/hrmtz/claude-harness/issues/542) probe used a
loopback Responses provider, fresh homes, `--sandbox read-only` and
`--strict-config --json --no-subagents --skip-git-repo-check --ephemeral`.
Only the isolated runs with reviewed fixture hooks used
`--dangerously-bypass-hook-trust`. Normal sessions require
[hook approval](#trust-step-one-time-per-machine). The interactive TUI,
shared daemon and other sandbox modes were not measured.

`codex features list` showed `code_mode_host` enabled and `code_mode`
disabled by default.
`--enable code_mode` exposed the custom `exec` tool. Counts below are
invocations per matcher in one run of each case.

| Model request | `Bash` | `exec` | `*` | Observed result |
| --- | ---: | ---: | ---: | --- |
| Plain `exec_command` with code mode disabled | 1 | 0 | 1 | Marker denied |
| `exec` calling only `text()` | 0 | 0 | 0 | Text returned |
| `exec` with one harmless command | 1 | 0 | 1 | Output returned |
| `exec` with one marker command | 1 | 0 | 1 | Promise rejected |
| `exec` starting a TTY reader and calling `tools.write_stdin` | 1 | 0 | 1 | Reader returned the synthetic line |
| `exec` with two commands | 2 | 0 | 2 | First allowed, second denied |
| Same pair with `--enable code_mode_only` as well | 2 | 0 | 2 | First allowed, second denied |
| `exec` with the repository's `bash_command_guard.sh` | 2 | 0 | 2 | `printf` allowed, synthetic `pgrep` probe denied |

The probe passed 8/8 cases. Neither the outer script nor the TTY input generated
a separate `PreToolUse` event. The `exec_command` and `write_stdin` matchers
had zero hits. Input to an existing session is tracked in
[#541](https://github.com/hrmtz/claude-harness/issues/541).

`python3 plugins/harness-core/tests/test_codex_hook_contract_smoke.py`
replays the last pair with synthetic Bash events and the null
`transcript_path` observed under `--ephemeral`. It checks guard decisions
offline. Repeat the CLI measurement to verify dispatch on a new version.

---

## Hook stdin payload

Codex passes a Claude-compatible JSON envelope on stdin with Codex extensions.
Event-specific fields and the rollout JSONL records are not identical:

**PreToolUse / PostToolUse**
```json
{
  "session_id": "...",
  "turn_id": "...",
  "transcript_path": "/home/user/.codex/sessions/2026/05/10/rollout-...jsonl",
  "cwd": "/home/user/project",
  "hook_event_name": "PreToolUse",
  "model": "gpt-5.5",
  "permission_mode": "bypassPermissions",
  "tool_name": "Bash",
  "tool_input": { "command": "echo hello" },
  "tool_use_id": "call_..."
}
```

`Stop` also includes `last_assistant_message`; use that stable field when only
the final response is needed. `SubagentStop` includes `agent_id`, `agent_type`,
and `agent_transcript_path`; its ordinary `transcript_path` points at the parent.
To request another turn, return `{"decision":"block","reason":"..."}`. Codex
turns `reason` into the continuation prompt. `continue:false` stops processing;
it is not the continuation form.

`transcript_path` gives the active session JSONL — use this instead of
scanning `~/.claude/projects/` when running inside Codex.

**Hook output** (same as Claude Code):
```json
{ "hookSpecificOutput": { "hookEventName": "PreToolUse",
                          "permissionDecision": "deny",
                          "permissionDecisionReason": "reason text" } }
```

**Codex does not support `ask` (#693).** Codex 0.179.0 treats a PreToolUse
`"permissionDecision": "ask"` as no decision and runs the tool: `codex exec`
4/4 (approval policy `never` and `on-request`), the interactive TUI 4/4 (it shows
"Hook failed: PreToolUse hook returned unsupported permissionDecision:ask"); no
approval prompt appears. Until a Codex release honours `ask`, an `ask` gives no
protection on Codex. Kimi 2.10.2 and agy 1.6.2 can also run the tool on `ask`.
Claude Code prompts for approval.

[Grok 1.0.116 handles `ask` by mode](https://github.com/hrmtz/claude-harness/issues/693#issuecomment-8005793135).
The interactive TUI shows the reason and asks for approval,
[even with `--always-approve`](https://github.com/hrmtz/claude-harness/issues/693#issuecomment-8006093673).
A non-interactive run cancels the call because it cannot obtain approval.
`deny` blocks the call in both modes.

Python guards use `hook_compat.permission` to turn `ask` into `deny` on Codex,
Kimi and agy. The reason tells the parent agent or owner how to proceed.
The selected host determines the output form (top-level `decision` for agy and
Grok, `hookSpecificOutput` otherwise). `hook_compat.host` checks these signals in order.

1. an explicit `HARNESS_CHASSIS` stamp (`install-kimi-hooks.sh`, `install-grok-hooks.sh`);
2. the payload: Kimi's `client_type: "kimi_code_cli"`, Codex's `turn_id`, agy's
   `toolCall` (or `hookEventName` with `conversationId`), Grok's camelCase
   `toolName`/`toolInput` (without a snake_case `tool_name`), then the snake_case
   shape that Claude Code and Codex share (with `PLUGIN_ROOT`, which only a plugin
   host sets: Codex);
3. only for a payload that matches no CLI: `GROK_SESSION_ID`/`GROK_HOOK_EVENT`,
   then `ANTIGRAVITY_CONVERSATION_ID` (every shell those CLIs start inherits them),
   then `PLUGIN_ROOT`.

Grok 1.0.116 sends both `toolName`/`toolInput` and `tool_name`/`hook_event_name`
on PreToolUse. With `HARNESS_CHASSIS=grok` the hook returns a top-level
`decision`. Without a stamp or `PLUGIN_ROOT`, that mixed payload selects
Claude Code and the hook returns `hookSpecificOutput`. Grok accepts both
forms and preserves `ask` in each.

The standard Kimi and Grok hook sets (`plugins/cross_cli_hooks.json`) do not
register the fabricated-user-turn guard, so there the conversion matters only for
a guard that answers `ask` and is registered for them.
A guard that prints its own `ask` JSON must do the same. Probes:
`experiments/codex-ask-693/`.

Smoke fixture: `plugins/harness-core/tests/test_codex_hook_contract_smoke.py`
feeds both envelopes above to `bash_command_guard.sh` (PreToolUse deny) and
`credential_value_scrub.sh` (PostToolUse rollout-JSONL redaction) and asserts
the documented output shapes end to end.

---

## lib.sh compatibility

`harness-core/hooks/lib.sh` is Codex-aware. Hooks that call multiple lib
functions must set `HOOK_INPUT` before the first call:

```bash
source "$(dirname "$0")/lib.sh"
HOOK_INPUT=$(cat)          # keep large payloads in the shell, out of the environment

OUTPUT=$(parse_tool_output)   # uses HOOK_INPUT
JSONL=$(active_jsonl)         # extracts transcript_path from HOOK_INPUT
```

The input parsers can read stdin directly. `active_jsonl` requires
`HOOK_INPUT` to locate a Codex rollout.

---

## Setup

Install the native Codex plugins documented in
[`codex_plugins.md`](codex_plugins.md). Each plugin's `hooks/hooks.json` is the
hook set: Codex loads it directly, and the same file drives Claude Code. To
add or remove a Codex hook, edit the owning plugin's `hooks/hooks.json` and
publish a new plugin generation (see `codex_plugins.md#update`).

The inline installer `install-codex-hooks.sh` is retired. A machine that ran it
still has its hooks in `~/.codex/config.toml` (a marker-bounded block, or
unmarked tables from older versions) that run every hook a second time next to
the plugins. After the migration steps in
[`codex_plugins.md`](codex_plugins.md#migrate-from-the-legacy-installers),
remove only those, keeping unrelated config and trust state:

```bash
bash ~/projects/claude-harness/uninstall-codex-hooks.sh
```

Run the uninstaller without arguments to edit `~/.codex/config.toml` or the
file named by `CODEX_CONFIG`. Pass `-h` or `--help` alone to print usage to
stdout and exit 0. Any other arguments print usage to stderr and exit 64.
Neither case writes files.

The live drift check reports a leftover block:

```bash
bash ~/projects/claude-harness/scripts/check_cross_cli_hooks.sh --live
```

### Trust step (one-time per machine)

Codex requires explicit trust before running any hook script:

1. Start any Codex session: `codex "hello"`
2. Run **`/hooks`** to open the hook browser.
3. Review each new or changed definition and trust it.
4. Repeat for event rows that still show pending review.

Trust state is stored in `~/.codex/config.toml` under `[hooks.state]` as a
SHA-256 hash of each hook definition. A plugin generation that changes a
definition makes its hash stale, and you must re-trust it.

---

## What each hook does in Codex

The authoritative hook set is the union of the enabled plugins'
`hooks/hooks.json`. It includes the portable Bash gates (sanada, bash_command_guard,
branch_policy, pg_rotation, pipeline_preflight, phase_review),
patch-aware Write/Edit rails (`check_zsh_reserved_vars`,
`negative_claim_advisor`, `ssh_fanout_canonical_check`), Stop hooks
(`stall_autocontinue`, `sr_depth_gate`), Bash PostToolUse hooks
(`credential_value_scrub`, `credential_scrub`, `self_check_reminder`,
`vastai_create_followup_check`, `versioning_autorun`), the UserPromptSubmit
hook `secret_delivery_prompt`, and SessionStart context
(`temporal_anchor`, hippocampus injector, codex tmux self-name). Hook behavior
uses the same scripts and pattern catalogs where the Codex payload shape is
compatible. Notable Codex-specific points:

| Hook | Event | Codex-specific note |
|---|---|---|
| `credential_value_scrub.sh` | PostToolUse / Bash, Grep, Task, Agent, WebFetch and MCP | Uses `transcript_path` from hook JSON to locate the Codex session file under `~/.codex/sessions/`. |
| `credential_scrub.sh` | PostToolUse / Bash and compatible tool events | Uses the rollout named by `transcript_path`. A missing file triggers a scan failure for nonempty output. |
| `versioning_autorun.py` | PostToolUse / Bash | After a main-branch `git push`, auto-detects semver bump, tags, and creates a GitHub Release. Docs-only pushes no-op. Codex only: it no-ops unless `HARNESS_CHASSIS=codex` or the Codex plugin host's `PLUGIN_ROOT` is set, so Claude Code never releases. Off by default: it acts only when `HARNESS_VERSIONING_AUTORUN=1`, or when that variable is unset and the regular file `~/.config/harness/enable/versioning_autorun` exists (`mkdir -p ~/.config/harness/enable && touch ~/.config/harness/enable/versioning_autorun`). `HARNESS_VERSIONING_AUTORUN=0` forces it off even with the file; any other value counts as unset. |
| `sr_depth_gate.py` | Stop, SubagentStop | Normalizes Claude messages and Codex rollout records; SubagentStop reads `agent_transcript_path`. |
| `stall_autocontinue.sh` | Stop | Uses Codex's stable `last_assistant_message` field instead of parsing its unstable rollout format. |
| `check_zsh_reserved_vars.sh` | PreToolUse / `apply_patch` | Blocks only when the patch itself shows zsh context (`.zsh` path or zsh shebang), avoiding false positives on bash `.sh` hunks. |
| `ssh_fanout_canonical_check.sh` | PreToolUse / `apply_patch` | Checks added lines in the patch for SSH fan-out patterns and emits a warning. |
| `credential_file_read_guard.sh` | PreToolUse / MCP filesystem reads | Matches observable MCP `read_file`/`read_text_file`/`get_file` tools and extracts `file_path`, `path`, `file`, or local `file://` URI inputs. Shell reads remain covered by `bash_command_guard.sh`. |

---

## Differences vs Claude Code

| Aspect | Claude Code | Codex |
|---|---|---|
| Hook config location | `~/.claude/settings.json` | `~/.codex/config.toml` |
| Feature gate | none (always on) | canonical `hooks` feature (stable) |
| Trust step | none | review changed definitions in interactive `/hooks` |
| Session JSONL path | `~/.claude/projects/<hash>/*.jsonl` | `~/.codex/sessions/<date>/rollout-*.jsonl` (in `transcript_path`) |
| Plugin hook support | GA | stable; default `hooks/hooks.json` or manifest `hooks` entry |

Codex local hooks cannot observe hosted tools such as `WebSearch`. Credential
scrubbing therefore covers observable Bash, apply_patch, Agent, and MCP tool
paths only; this repository does not claim hosted-tool parity.

---

## Troubleshooting

**`⚠ 1 hook needs review before it can run`** on startup
→ Open `/hooks`, review the pending definition, and trust it.

**Hook fires but `active_jsonl` returns empty**

→ Set `HOOK_INPUT=$(cat)` before calling the helper. The event must name an
  existing file. A null path, as observed with `--ephemeral`, returns empty.

**Every harness hook runs twice**
→ A block from the retired inline installer is still in
  `~/.codex/config.toml`. Run `uninstall-codex-hooks.sh`.

**Codex reports canonical `hooks` as unknown or removed**
→ Upgrade Codex; plugin hooks need the stable `hooks` feature.
