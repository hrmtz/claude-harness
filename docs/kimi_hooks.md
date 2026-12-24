# Kimi Hooks — Native Hook API (current) + BASH_ENV Interception (legacy)

## Native hooks (current, gh #54)

Kimi Code CLI >= 0.28 ships a native hook API: `[[hooks]]` entries in
`~/.kimi-code/config.toml` with `event` / `matcher` / `command` / `timeout`.
harness-kimi now uses it as the primary layer — the BASH_ENV interception
below is kept as a historical record only.

Empirically verified on 0.28.1 (2026-07-21):

- The payload is Claude-shaped snake_case: `hook_event_name`, `session_id`,
  `cwd`, `tool_name`, `tool_input` (e.g. `.tool_input.command`), plus
  `tool_call_id` on tool events. UserPromptSubmit carries `.prompt`.
- PostToolUse carries the result as a **plain string** under `.tool_output`
  (not `.tool_response`) — absorbed by `lib.sh parse_tool_output`.
- There is no `transcript_path`; the session log is
  `$KIMI_CODE_HOME/sessions/<wd>/<session_id>/agents/main/wire.jsonl` where the
  payload's `session_id` is the directory name. `lib.sh active_jsonl` requires
  exactly one matching file across workspaces and returns empty otherwise.
- Kimi honors the Claude JSON contract **including the extra `hookEventName`
  field**: `{"hookSpecificOutput":{"permissionDecision":"deny",...}}` blocks,
  and `{"hookSpecificOutput":{"additionalContext":...}}` injects context on
  UserPromptSubmit. Exit 2 + stderr also blocks (documented path).
- Blockable events: PreToolUse, Stop, UserPromptSubmit. PostToolUse,
  SessionStart, SubagentStop etc. are observe-only (fire-and-forget).
- Fail-open: hook error/timeout defaults to allow.

Wiring: `install-kimi-hooks.sh` reads the kimi section of
`plugins/cross_cli_hooks.json` (hook set) and each plugin's `hooks/hooks.json`
(event/matcher/timeout SSOT), generates `[[hooks]]` TOML, and merges it into
`config.toml` inside a marker block (idempotent, backup + tomllib validation
before install). Drift check: `scripts/check_cross_cli_hooks.sh --live`.

Run `install-kimi-hooks.sh` without arguments to install the block or
`uninstall-kimi-hooks.sh` without arguments to remove it. Both use
`$KIMI_CODE_HOME/config.toml` (default `~/.kimi-code/config.toml`).
Pass `-h` or `--help` alone to print usage to stdout and exit 0. Any other
arguments print usage to stderr and exit 64. Neither case writes files.

Rerun `install-kimi-hooks.sh` and start a new Kimi session to pick up #691.
The eight gated PreToolUse registrations use the checkout's absolute
`plugins/harness-core/bin/harness-hook` path. The dispatcher denies compact
tool input over 64 KiB, or over 128 KiB for Write, Edit, MultiEdit,
NotebookEdit and apply_patch. The installer migrates exact old direct commands,
including both file-read matchers. A personal variant survives the merge and
the drift check flags extra registrations of the same target script.

Kimi Code CLI 2.10.2 can expose `TowerExec` when
`KIMI_CODE_EXPERIMENTAL_TOWER` is set. The Kimi-only `external` entry in
`plugins/cross_cli_hooks.json` denies every `TowerExec` call at `PreToolUse`
([#545](https://github.com/hrmtz/claude-harness/issues/545)). Its JavaScript
payload falls outside the Bash guards and sandbox isolation remains unverified.
The hook discards the input and returns a fixed reason. Existing installations
need to rerun `install-kimi-hooks.sh` and start a new Kimi session.

Install, uninstall, and the Kimi drift check search only absolute directories
on `PATH`. They look for a `python3` or versioned Python 3 executable with
the standard library's `tomllib` (Python 3.11 or later). An older `python3`
can come first. If no interpreter qualifies or the configuration fails
validation, the command reports the error before creating a backup or
writing the configuration.

The overlay registers both credential scrubbers on `PostToolUse` and
`PostToolUseFailure`. On Kimi Code CLI 2.10.2, a successful shell command
provided a `tool_output` string before the result reached `wire.jsonl`. A
nonzero shell exit and a local MCP dispatch error both provided a multiline
`error.message` string after the result reached the file. See the
[isolated measurements](https://github.com/hrmtz/claude-harness/issues/581#issuecomment-8000447360)
and the [Kimi hook reference](https://moonshotai.github.io/kimi-code/en/customization/hooks).

For failures, both scrubbers match the session directory and
`event.toolCallId` against `session_id` and `tool_call_id`. They update
`event.result.output` in place and read it back. An incomplete or unrelated
row cannot confirm a redaction. If Kimi supplies both `tool_output` and
`error.message`, the scrubbers scan both. If the session cannot be located,
even an ordinary failure message can produce a scan failure warning.
Each scrubber removed the synthetic value
from both failure records and the success record, with no warnings on the
two ordinary failures.

**Redaction covers the file on disk.** In all three cases the next request
to the local model still included the test value. None of the three hook
warnings appeared in that request. Treat the value as exposed even if the
file is clean.

Not ported: the Stop/SubagentStop gates (`sr_depth_gate.py`,
`stall_autocontinue.sh`) parse Claude transcript structure and stay
Claude/Codex-only. The wire.jsonl cron scrubber remains as the detective layer
(PostToolUse cannot block).

---

## Legacy: BASH_ENV interception design (#52, deprecated)

> Deprecated in favor of the native hooks above. Kept as a design record;
> the scripts remain in the repo so existing installs can be uninstalled
> (see plugins/harness-kimi/README.md "Legacy" for the migration steps).

## Background

At the time of #52 (2026-07-02), Kimi Code CLI had no native hook API (no
PreToolUse/PostToolUse, unlike Claude Code and Codex stable `hooks`). This
document records how harness-kimi achieved PreToolUse-equivalent **preventive**
blocking anyway, and the setup. Superseded by the native hook API in
Kimi >= 0.28 (#54, see the first section of this doc).

Resolved in [#52](https://github.com/hrmtz/claude-harness/issues/52)
(2026-07-02, pair-worked with a Kimi formation peer). Companion doc:
[codex_hooks.md](./codex_hooks.md).

---

## The bypass problem

The first guard attempt placed a `bash` wrapper at the front of `PATH`
(`guarded-bash.sh`). It worked when invoked by name, but Kimi's Bash tool
executes `/bin/bash` by **absolute path**, so PATH resolution never happens
and the wrapper was bypassed.

## The mechanism: BASH_ENV + BASH_EXECUTION_STRING

Two bash facts make preventive guarding possible with zero C code and no
mount tricks:

1. When bash starts **non-interactively** — including `/bin/bash -c 'cmd'`
   invoked by absolute path — it sources the file named by the `BASH_ENV`
   environment variable *before* running the command.
2. Inside that sourced file, `$BASH_EXECUTION_STRING` holds the **full `-c`
   command string** — pipes, loops, redirections, everything the
   shell-construct-level guards need to see.

So `kimi-wrapper.sh` exports `BASH_ENV=guard-env.sh` into the Kimi process
tree. Every Bash tool call then runs the harness guards *before* the command
executes; a deny `exit 2`s the shell before any side effect.

Empirically verified inside a real Kimi session: each Bash tool call is a
fresh one-shot `bash -c` (no env inheritance between calls, new PID each
call), and `BASH_ENV` survives into the tool environment. If Kimi ever
switches to a persistent shell, the fallback design is `shopt -s extdebug` +
a DEBUG trap in the same file — still pure bash.

## Layers

| Layer | File | Role |
|---|---|---|
| 0th (model) | `AGENTS.md` | behavioral rules; Kimi often refuses dangerous patterns before even calling Bash |
| 1st (preventive) | `guard-env.sh` via `BASH_ENV` | runs guards before every `bash -c`, catches absolute-path invocations |
| fallback | `guarded-bash-dir/bash` PATH shim | catches PATH-resolved `bash` (kept for defense in depth) |
| shared core | `guard-check.sh` | runs backups and gates for both legacy layers |
| 2nd (detective) | `kimi_wire_watcher.py` — [#53](https://github.com/hrmtz/claude-harness/issues/53) | post-hoc cron watcher; re-runs the gate over executed commands, alerts on gaps |
| long term | native hooks request to MoonshotAI — [#54](https://github.com/hrmtz/claude-harness/issues/54) | feature parity without any of this |

The native installer reads `kimi.hooks` in `plugins/cross_cli_hooks.json`.
The legacy runner falls back to its built-in list when the older `kimi.gates`
key is absent. That list runs `sanada_autobackup`, then `bash_command_guard`,
`branch_policy_guard`, `pg_rotation_propagation_guard`, `pipeline_preflight_gate`
and `phase_review_gate`. It has no built-in hints.

## guard-env.sh constraints

The file is *sourced into the guarded shell*, so it must be side-effect-free:

- no `set -e/-u/-o`, no `shopt` changes, no stray variables or functions left
  behind — the command's shell must be indistinguishable from unguarded
- recursion sentinel `HARNESS_KIMI_GUARD_ACTIVE=1` so nested bash inside an
  allowed command is not re-guarded (the guard already saw the full string)
- heavy lifting happens in a `guard-check.sh` subprocess, keeping the parent
  shell environment clean
- **fail-open** with a loud stderr warning if `guard-check.sh` is missing:
  this is a rail against the agent's own mistakes, not a sandbox; bricking
  every Bash call is worse than running unguarded

## Setup

```bash
bash plugins/harness-kimi/install-kimi-bash-guard.sh   # installs to ~/.kimi-code/bin/guarded-bash-dir/
bash plugins/harness-kimi/install-kimi-wrapper.sh      # kimi wrapper (PATH before real kimi)
HARNESS_KIMI_BASH_GUARD=1 kimi                          # guard active
bash plugins/harness-kimi/install-kimi-watcher.sh      # detective 2nd wall (cron, every minute)
```

### Detective 2nd wall (`kimi_wire_watcher.py`, #53)

A per-minute cron re-runs `bash_command_guard` over every executed Bash command
in each wire.jsonl. A command that the gate would deny but whose result lacks the
guard's block marker means the 1st wall did not fire — a **gap** — and the
watcher alerts via `discord-bot post "$HARNESS_KIMI_DISCORD_CHANNEL"` when
that environment variable is set (falling back to
`~/.kimi-code/harness-guard/watcher.log` otherwise). It is reactive (a race
window exists), a detective net behind the preventive guard.

- **First run establishes a baseline**: pre-install history is recorded as
  settled without alerting, so installing on a machine with existing sessions
  does not flood the channel. Only gaps appearing *after* install alert, once.
- Kill switch: `touch ~/.kimi-code/harness-watch.disabled`.
- Uninstall: `bash plugins/harness-kimi/uninstall-kimi-watcher.sh`.

Check sync state (overlay vs SSOT vs installed copies):

```bash
bash scripts/check_cross_cli_hooks.sh --live
```

After changing the kimi section of `cross_cli_hooks.json`, re-run
`install-kimi-bash-guard.sh`. Guard *script* content changes need no
re-install for hooks (they run from the repo), but `guard-check.sh` /
`guard-env.sh` themselves are copied — re-run the installer.

## Threat model note

`unset BASH_ENV` removes the rail — same residual risk class as Claude Code's
own hooks (the model could bypass those too). The guard defends against the
agent's *mistakes*, not an adversarial agent. Detection of a dropped wall is
the 2nd-wall watcher's job (#53).

### Known bypasses of the BASH_ENV primary layer (verified)

bash only sources `BASH_ENV` for **non-interactive, non-POSIX** shell startup.
These invocations therefore skip it and are NOT caught by the BASH_ENV layer:

- `bash --posix -c '…'` — POSIX mode consults `$ENV` for *interactive* shells
  only; a non-interactive `--posix` shell sources nothing (setting `ENV` does
  not help — verified).
- `bash -i -c '…'` — interactive startup sources `.bashrc`, not `BASH_ENV`.
- `sh -c '…'` — not bash; never sources `BASH_ENV`.

The **PATH-shim layer does catch `--posix`/`-i` for PATH-resolved `bash`**
because it parses the command from argv itself and always guards inline
(it does not defer based on `BASH_ENV` being set — a deferral there was a
v0.10.1 regression closed in v0.10.2 after security review). But an
**absolute-path** `/bin/bash --posix -c '…'` (or `-i`, or `sh`) bypasses both
layers. There is no env-var mitigation for this; closing it requires either a
native Kimi hook (#54) or the post-hoc wire.jsonl watcher as a detective
control (#53). Documented rather than silently assumed-covered.

## Verification record (2026-07-02)

- Local simulation 8/8 PASS: absolute-path interception, decrypt-pipe deny
  rc=2, bulk-parallel-loop deny rc=2, nested-bash single-fire, clean stdout,
  disabled-guard pass-through, PATH-shim compat
- E2E in a fresh Kimi session 5/5 PASS (run by the Kimi formation peer):
  BASH_ENV survives env handling, benign pass, #52 repro blocked by
  pipeline_preflight_gate, decrypt-pipe blocked by bash_command_guard,
  normal git work unaffected
