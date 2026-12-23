# Antigravity CLI hooks

Tested on agy 1.6.0 with Bash, Python 3, `jq` and Git. Install both plugins
from the same checkout. Run these commands from the repository root.

```bash
agy plugin install "$PWD/plugins/harness-core"
agy plugin install "$PWD/plugins/harness-rails"
agy plugin list
```

Check that both plugins are enabled. Repeat both installs after updating the
checkout and start a new conversation. The Claude plugin converter copies
the hooks into agy's plugin directories. The hooks use those copies even
when a separate `harness-hook` dispatcher is installed for another CLI.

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
It skips `UserPromptSubmit`, `SubagentStop`, `PreCompact`, `PostToolUseFailure`
and unmatched tool patterns. The prompt-based delivery hook is therefore
unavailable. The [agy hook contract](https://antigravity.google/docs/hooks/)
supplies errors but omits the original tool result in `PostToolUse`. Scrubbers
can inspect those errors only. User hooks can fail open on runtime errors
and timeouts. Keep normal CLI permissions enabled for everyday use.

Under agy, `credential_value_scrub` answers with `overwriteResult`, so a false positive replaces the real tool result.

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
