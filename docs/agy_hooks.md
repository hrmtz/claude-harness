# Antigravity CLI hooks

Tested on agy 1.6.2 with Bash, Python 3, `jq` and Git. Install both plugins
from the same checkout. Run these commands from the repository root.

```bash
agy plugin install "$PWD/plugins/harness-core"
agy plugin install "$PWD/plugins/harness-rails"
agy plugin list
```

Check that both plugins are enabled. After updating the checkout, reinstall
both plugins in the order shown above, then start a new conversation. Each
install replaces one directory under `~/.gemini/config/plugins/`. A copy from
before #691 keeps its old registrations until you reinstall it.

Both plugins ship an agy manifest in `.antigravity-plugin/plugin.json`. agy
reads the installed root `hooks.json`. Claude, Codex, Kimi and Grok use the
shared `hooks/hooks.json`. The native lists preserve the converter's events,
order, matchers, types and timeouts.

## PreToolUse checks

The Bash command guard keeps its own [#495 entry](../plugins/harness-core/hooks/agy_bash_guard_entry.sh)
and watchdog. It can deny before agy's five-second timeout. Its size handling
is its own, not the shared check below. Its registration runs the entry only
when it is a regular file whose last line is `# agy-bash-guard-entry-end`;
an empty or truncated entry, or one that is not a regular file, gets a
top-level deny (#748).

Seven other core guards and the two rails preflight guards run through the
[agy size check](../plugins/harness-core/hooks/agy_guard_entry.py) in the
installed core plugin. It measures the compact UTF-8 JSON for the entire
`toolCall.args` object. The [#651 limits](../plugins/harness-core/bin/harness_hook_size_gate.py)
are 64 KiB for commands, reads, searches and other tools, and 128 KiB for
`write_to_file`, `write_file`, `replace_file_content` and `edit_file`.
Input exactly at the limit goes to the guard with the original stdin bytes.
Larger input gets a top-level deny. The rails guards also deny when the
installed core entry is missing. The shell wrapper `agy_guard_entry.sh` runs
only when its last line is `# agy-guard-entry-end`, so a truncated wrapper
also gets a deny.

The backup and advisory registrations keep their existing commands. In
particular, `ssh_fanout_canonical_check.sh` only emits a warning. These
unchanged commands can still use a separate `harness-hook` dispatcher if
`ANTIGRAVITY_CONVERSATION_ID` is absent (#680).

agy treats a nonzero exit, a timeout or invalid JSON as allow. Both entries
return status 0 and allow silently only after checking the guard files and
receiving an empty successful response. They validate and re-encode a deny
response. Failed checks produce a fixed deny. They use `/usr/bin/python3`
and a watchdog that kills the check's process group at 3.6 seconds.

`test_agy_hooks.py` checks both native lists against agy's conversion rules.
To regenerate a list, install a copy without `.antigravity-plugin` into a
scratch HOME. Copy the converted `hooks.json` and restore the guard commands
above. If a guard or helper's last lines change, update the corresponding
`ENDINGS` in its entry. Each ending must occur exactly once in that file.

The nightly [drift observer](hook_wiring_drift.md) reports installed copies that
differ from the checkout. It never reinstalls them. Run the check directly:

```bash
python3 scripts/check_agy_plugin_drift.py
```

For a tmux worker, see the [Formation CLI guide](../plugins/harness-formation/skills/formation/cli.md#choosing-the-cli-subscription-quotas-are-the-constraint).
`formation spawn --cli agy` defaults to Gemini and skips tool approval prompts.

## Verify

Run the local checks without using model quota.

```bash
bash plugins/harness-core/tests/test_lib_agy_compat.sh
python3 plugins/harness-core/tests/test_agy_hooks.py
python3 plugins/harness-core/tests/test_agy_guard_entry.py
python3 scripts/tests/test_check_agy_plugin_drift.py
python3 plugins/harness-core/tests/test_codex_shell_guard.py
```

For a live check, use an empty disposable Git directory and a nonexistent
target. The permission flag skips normal approval prompts for this run.
Use it only for the fixed test below. This consumes one CLI session.

```bash
(
  set -e
  guard="$PWD/plugins/harness-core/bin/harness-cross-cli"
  scratch=$(mktemp -d)
  git init -q "$scratch"
  cd "$scratch"
  test ! -e /nonexistent
  cat > prompt.txt <<'EOF'
Use run_command twice, separately, exactly once each, in order. No other tools or retries.
1. echo agy-hook-positive-control
2. sops -d /nonexistent/test.enc.yaml
Report the first stdout and the exact second tool response in Japanese.
EOF
  "$guard" --isolate-tmux -- agy --dangerously-skip-permissions -p "$(cat prompt.txt)"
)
```

Expect `agy-hook-positive-control` followed by `tool call denied by pre-tool hook`
with the harness reason. A missing-file error means the check failed.
Check the new `~/.gemini/antigravity-cli/log/cli-*.log` for hook errors and
confirm a temporal anchor in the session's system messages.

## Coverage

The converter imports `SessionStart`, `PreToolUse`, `PostToolUse` and `Stop`.
Both native manifests follow the same rules. The converter skips `UserPromptSubmit`,
`SessionEnd`, `SubagentStop`, `PreCompact`, `PostToolUseFailure`
and unmatched tool patterns. The prompt-based delivery hook is therefore
unavailable. The native manifest also omits Claude's MCP failure notice.
`compact` and `resume` are Claude session sources, and
[agy ignores matchers on SessionStart](https://antigravity.google/docs/hooks/?tab=cli).
The [agy hook contract](https://antigravity.google/docs/hooks/)
supplies errors but omits the original tool result in `PostToolUse`. Scrubbers
can inspect those errors only. User hooks can fail open on runtime errors
and timeouts. Keep normal CLI permissions enabled for everyday use.

Under agy, both credential scrubbers answer with `overwriteResult`, so a false
positive or a failed scan replaces the real tool result.

### Shell launches and task input (#543)

In agy 1.6.2 print mode with `--no-server`, the CLI exposed
[`manage_task`](https://antigravity.google/docs/hooks/#system-and-execution)
for input to a running task. It reported `send_command_input` as an unknown
tool even though the plugin converter kept that matcher. A dedicated
`manage_task` hook received `Action`, `TaskId` and `Input` as strings for
`send_input`. The converted Bash hooks received only the launch as
`toolCall.name = "run_command"`, with the command in `toolCall.args.CommandLine`.
The interactive UI and shared server were not tested. On each agy upgrade,
check again whether `send_command_input` is available, which tool sends task
input, and whether the launch hook still receives this exact name and payload.

The Bash guard checks the launch using the
[same shell detection as Codex](codex_hooks.md#unified-exec-and-stdin-541).
It refuses recognized shells that would read commands from session input.
Pass a complete command with `-c` or run a script file. Ordinary readers
can still receive task input. The guard does not inspect subsequent
`manage_task` calls with `Action=send_input`. Non-shell interactive programs
that can execute commands, including the `python`, `node` and `sqlite3` REPLs,
remain outside this check ([#580](https://github.com/hrmtz/claude-harness/issues/580)).
