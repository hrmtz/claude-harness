# harness-core

The [hook manifest](hooks/hooks.json) lists the active Claude Code hooks.
They guard shell commands and file reads, scrub credentials, enforce branch
and rotation policies, back up files and supply session context. The
Stop/SubagentStop security-review depth gate (`sr_depth_gate.py`) blocks a
`/security-review` no-findings verdict when a changed file was never opened
with Read.

Two registered hooks can surprise a new user:

- `branch_policy_guard.sh` denies `git commit` on `main` in every repository.
- `powershell_guard.sh` refuses every call to Claude Code's PowerShell tool.

## Hooks

### Clickable links inside tmux

Codex and other terminal UIs emit explicit links with OSC 8. tmux 3.4 and
later preserves them when its outer-terminal feature set includes
`hyperlinks`. The SessionStart `tmux_hyperlink_guard.sh` hook adds that feature
to the running tmux server idempotently.

For the feature to be present on the first client attached after a tmux server
restart, keep the same declaration in `~/.tmux.conf`:

```tmux
set -as terminal-features ",*:hyperlinks"
```

After adding it to an already running server, detach and reattach once if the
current client was created before the feature was declared. In WezTerm, the
configured mouse modifier may still be required when opening a link.

### 1. `credential_value_scrub.sh` — PostToolUse and PostToolUseFailure

Scans output from Bash, Monitor, Grep, Task, Agent, WebFetch and MCP tools. Direct Read,
Edit and Write stay outside this matcher because ordinary source and test
fixtures can resemble credentials. The separate manifest scrubber still checks
those events for known values.

On a match, the hook warns the user and applies the matching rules across the
active JSONL transcript, including earlier echoes. The writer preserves the
inode and row lengths and rechecks appended data. A CLI writes the tool result
row after its hooks return, so the hook also starts a background pass that waits
up to 10 minutes for that row, redacts it and logs the outcome in
`incidents.log`. A failed background pass is reported on the next matching tool
call. `credential_scrub.sh` works the same way. Only shell tools can supply
a trusted command for automatic rotation.

For a saved result, both hooks use only the path in that call's structured
output or `<persisted-output>` header. They rewrite a regular file directly
under the session's `tool-results/` directory in place. They never enumerate
saved files or follow links there. Changing a preview alone cannot confirm
redaction of the saved output.

If the result row is still missing after ten minutes, or the named file
does not yet exist, the first scrubber invocation on this host at least
five seconds later starts one background recheck. The private request
records the session, transcript path and file identity, call ID and optional
saved filename. It contains no tool output or matched values. The recheck
scans only the matching result and its referenced file for credentials,
then records the outcome in `incidents.log`. For an inline result, the
value scrubber can also confirm a previous redaction when the same call's
output contains a redaction marker and the rescan finds no matches. A clean
row alone or a marker in another call cannot confirm it.
The timeout entry is provisional. The recheck entry gives the final outcome.
Requests older than 24 hours fail once without opening the transcript.

If the value scan takes more than seven seconds, the hook warns that a value
may remain before the CLI's ten-second timeout. The scan continues in the
background for up to three minutes in total. The next call on that transcript
reports a confirmed in-place redaction, a failed rewrite or a timeout. If the
scan checked the full output and found no matches, the next call reports that
once. Check `~/.claude/state/hook_logs/hooks.log` for the in-place
rewrite outcome or `incidents.log` for a deferred result. Treat the transcript
as sensitive until redaction is confirmed.

In `hooks.log`, `reason=reply_deadline` means the supervisor had no complete
reply at the seven-second cutoff. The `phase=background` line records the
late result. `reason=scanner_exit` gives the scanner's exit code, even if
that code is 124. Other failures give a fixed reason or an exception class.
The supervisor logs `scan OK` only when the scan took 1 s or more.
This covers the scan only. A deferred rewrite can still be pending.
`elapsed_ms` runs from supervisor startup, including the wait for a late
result. `tool_output_bytes` counts UTF-8 result fields once each (compact
JSON for structured output). `transcript_bytes` is the size before scanning.
Startup failures use whole-second timing and mark unavailable sizes `unknown`.
The timing lines omit paths, output, matches and diagnostic text.

The shared catalog in `credential_patterns.sh` covers provider tokens, bearer
headers, URL passwords, private key blocks and assignments. The assignment
rules require at least 16 characters and cover quoted values, spaces around
`=`, camelCase labels, `--password`, `--token`, `--api-key` and MySQL's `-p`.

Lock, shard and similar key constants holding an integer or a word identifier,
unquoted settings attributes, file options holding a path, and dates in name
fields are left alone. The scrubber recognizes unquoted calls with up to
one nested level, including chained schema builders. It preserves multiword
PascalCase types after a colon unless the field names a credential.
The exemption for unquoted token counts and limits allows up to 12 digits
across the integer, fraction and exponent.
Longer values go through the usual assignment checks. Quoted and bare
credentials beside these expressions are still redacted.
The value scrubber also preserves two [Kimi wire fields](../../docs/kimi_hooks.md)
when their values match the protocol exactly.

Allowlist filters out placeholders (`<REDACTED>`, `placeholder`, `example`, `changeme`, `<your-key>`, `YOUR_*`).

> **Important**: This hook is **backward-only damage control**. It sanitizes the session jsonl after the leak. **You still need to rotate the credential** — the value may have already flowed into log shippers, prompt caches, or telemetry.

Incident issue filing is disabled by default for public installs. To opt in:

```bash
export HARNESS_CREDENTIAL_LEAK_ISSUES=1
export CREDENTIAL_LEAK_ISSUE_REPO=owner/repo
```

For a per-host opt-in that does not put the destination in a public repository,
write one `owner/repo` line to
`~/.claude/config/credential-leak-issue-repo`. Environment variables remain the
CI-friendly override. Every detected leak is recorded first in the local,
append-only `~/.claude/state/credential_scrub/incidents.log`, even when GitHub
filing is not configured or is unavailable. Neither record includes a credential
value.

### Delayed task output in Claude Code

`credential_notification_scrub.py` checks new transcript rows at `Stop` and
`SessionEnd`. It sends Monitor events to both existing scrubbers. A cursor
under `~/.claude/state/credential_scrub/notifications/` records the file
identity and byte offset. Complete rows are checked immediately while a
partial last row waits for the next pass. A missing registry warns once
per session and logs each skipped scan. A skip alone advances the cursor.
Matches and failed rewrites are checked again.

A `Read` of `<session_id>/tasks/<task_id>.output` also runs the pattern
scrubber with the original Read call ID. Other reads keep their existing
manifest checks.

Plaintext can remain on disk until the turn ends and the rewrite finishes.
The model can receive the original text. The task output file is unchanged.
An abrupt exit before either hook completes can leave transcript copies
unredacted.

### Periodic transcript scan

`bin/scan_session_creds.py` checks Claude session JSONL for credential shapes.
It leaves transcripts untouched. Each scan prints unresolved findings and exits
1 while any remain, even with `--quiet`. A clean scan exits 0. An incomplete
scan warns on stderr and exits 2 if it found no hits. Reports contain the first
16 hex digits of SHA-256 of the absolute file path, line number, pattern, first
8 hex digits of the matching value's SHA-256 and length. Use the file ID to match
local paths without publishing filenames. For an absolute path in `$candidate`,
compare the first 16 digits of `printf '%s' "$candidate" | sha256sum`.

For PEM private keys, a BEGIN header is a finding only when key material
follows it: a body line with a run of 40 or more base64 characters before the
END footer or the end of input (#727). A bare header, an empty block and a
39-character body line are not findings. The body run may carry a line prefix
such as Read, `cat -n`, `grep -n` or diff output, and may sit on the header's
own line. The scanner checks actual and escaped line breaks. A truncated paste
that kept one body line still triggers an alert. An open header inside a line
longer than 8,000,000 characters also triggers an alert, because only 512
characters after it are read there. The guard catalog in
`credential_patterns.sh` uses the same rule: the END footer is optional, and
later body lines of 40 or more characters are redacted with the first.
The fingerprint covers the header and the first evidence line when present.
A legacy header fingerprint can locate an older finding but cannot suppress
a new body alert.

Each finding includes an `ack=` digest. After confirming a false positive,
copy just its 64 lowercase hex digits to a separate human-maintained text
file, one digest per line. Pass `--ack-file PATH` or set
`SESSION_CRED_SCAN_ACK_FILE` to its absolute path. The scanner never edits
this file. Each digest binds the file ID, line, match position, pattern and
complete source line, including PEM continuations. Editing the record or
moving the match requires a fresh review. Removing an entry restores alerts.

When configured, each scan prints the number suppressed even with `--quiet`.
A missing, malformed or symlinked file triggers a warning and suppresses
nothing. Lines longer than 8,000,000 characters are read in bounded chunks
and scanned in overlapping windows. They are not skipped, and they do not by
themselves make the scan incomplete. An incomplete scan still applies
acknowledgements to files it read completely, but none in a file with a read
error, and it never retires reported findings. Its warning counts errors by
class, without paths. `--all-hits` ignores acknowledgements.
To review every finding locally without writing the cache or sending alerts,
use `--all-hits --no-gh --no-discord`.

External reporting is opt-in. Set `--gh-repo owner/repo` and/or
`--discord-channel channel`, or use the environment variables below. With no
destination, unresolved findings also trigger a warning on stderr. The scanner
posts a Discord reminder each run and files a GitHub issue only for findings
without a successful report (up to 100 new digests per run, with remaining
digests eligible on the next scan). `--no-gh` and `--no-discord` disable their
respective destinations, including those configured in the environment.

Example crontab for a standalone copy installed in `~/.claude/bin`. Substitute
the private incident repository and channel. Ensure `gh` and `discord-bot` are
available on the cron PATH.

```cron
SESSION_CRED_SCAN_GH_REPO=owner/private-incidents
SESSION_CRED_SCAN_DISCORD_CHANNEL=incident-triage
30 6 * * * "$HOME/.claude/bin/scan_session_creds.py" --days 1 --quiet
```

`--root` can be repeated. One run has one `--state` file. A macOS job is not
installed by this repo:

```cron
30 6 * * * "$HOME/.claude/bin/scan_session_creds.py" --days 1 --quiet --root "$HOME/.claude/projects" --root "$HOME/.claude-ams/projects" --state "$HOME/.claude/state/session_cred_scan/darwin.txt"
```

The same argv can be a LaunchAgent `ProgramArguments` array with
`StartCalendarInterval` at hour 6 minute 30.

The default
`~/.claude/state/session_cred_scan/seen.txt` tracks pending files even outside
the `--days` window. A legacy digest-only cache needs one wider scan to find
those files. A complete rescan retires absent hits so a recurrence opens a new
issue. `--seed` skips notifications for one baseline run and marks those hits
as already filed. They still appear in subsequent scans. `--all-hits` ignores
the cache and keeps it unchanged. For a local inspection, add
`--no-gh --no-discord`.

### Program/data stdin collision

Never prepend a secret to a program sent to an interpreter's stdin. Commands such
as `python3 -`, `bash -s`, `sh -s`, and `psql -f -` read stdin as program text; an
interpreter error can quote the secret back into tool output. An SSH heredoc and a
piped payload have the same collision because both need the one remote stdin.

Rule: before sending a secret through a channel, establish what the receiver reads
that channel as. Place the program first, then reserve its stdin for data:

```bash
ssh "$host" 'cat > <tmpfile> && chmod 600 <tmpfile>' < program.py
ssh "$host" 'python3 <tmpfile>' <<< "$secret"
ssh "$host" 'rm -f <tmpfile>' </dev/null
```

The sourceable helper generates and cleans up the remote temporary file while
keeping the two stdin streams separate:

```bash
source "<plugin-root>/lib/remote_secret.sh"
printf '%s\n' "$secret" | harness_remote_python_with_secret "$host" program.py
```

Autonomous credential rotation is also disabled unless `HARNESS_AUTOROTATE_SCRIPT`
points to an operator-owned runbook. Optional notification/comment destinations:
`HARNESS_AUTOROTATE_DISCORD_CHANNEL` and `HARNESS_AUTOROTATE_ISSUE_REPO`.

### 2. `bash_command_guard.sh` — PreToolUse / Bash and Monitor

Blocks dangerous Bash commands **before** they run, with a deny response and an explanation of the safer alternative.

**Block catalog**:

- `sops -d` / `sops --decrypt` → use `sops edit` or `sops exec-env <file> <cmd>`
- `docker inspect --format '{{.Config.Env}}'` → exposes all container env
- `env | grep KEY/TOKEN/PASSWORD/SECRET` → use `env | cut -d= -f1` for key names only
- `bash -x ... printf $VAR` → `bash -x` expands env vars into transcript
- `cat .env*` / `cat .aws/credentials` → plaintext exposure
- `head/tail *.enc.yaml` → reading sops-encrypted files as plain
- `curl -H "Authorization: Bearer <inline-token>"` → cmdline retention
- `rclone --s3-access-key-id <inline>` → cmdline retention
- `curl '...?api_key=...'` → URL query lands in server logs
- `tail rclone.conf / .netrc / .aws/credentials`

Returns `permissionDecision: deny` via `hookSpecificOutput`. The user / Claude sees the block reason and rewrites the command.

#### Go version of the guard (optional)

`harness-check` is a Go version of this guard. It is off by default. When it is
on, it answers first for Claude Code, Codex, Kimi and Grok. agy stays on the
shell guard. To turn it on:

1. Hooks must run through the dispatcher `bin/harness-hook`. Codex setup links it
   already, and Kimi and Grok call it from the checkout. **For Claude Code alone,
   create the link; without it the switch does nothing and logs nothing:**
   ```bash
   mkdir -p ~/.local/bin
   ln -s /path/to/claude-harness/plugins/harness-core/bin/harness-hook ~/.local/bin/harness-hook
   ```
2. From a clone, build and install. The build directory must not exist yet.
   Only a binary with the SHA-256 in `bin/harness-check.sha256` is accepted, and
   that needs Go 1.27.5:
   ```bash
   bash prototypes/hook_runner/build.sh /tmp/harness-check-build
   bash plugins/harness-core/bin/install-harness-check /tmp/harness-check-build
   ```
3. Create the switch file:
   ```bash
   mkdir -p ~/.config/harness/enable && touch ~/.config/harness/enable/go_guard
   ```

**To turn it off, delete the switch file.** The next command goes to the shell
guard.

The Go version has 0.5 s from the start of the dispatcher. If the binary is
missing or changed, the shell guard's own files were edited, or the answer is
late, incomplete or unknown, its answer is discarded and the shell guard checks
the same input. Each time, one `go_guard fallback <reason>` line goes to
`~/.claude/state/hook_logs/hooks.log`.

Claude Code's [PowerShell tool](https://code.claude.com/docs/en/tools-reference#powershell-tool)
uses a different command language. `powershell_guard.sh` refuses every call to
that tool, including read-only commands. Use Bash for POSIX commands. On hosts
without Bash this can leave Claude Code without a shell tool.

According to the [Code Mode documentation](https://code.claude.com/docs/en/code-mode#permission-checks),
nested Bash calls reach the regular Bash hooks. Claude Code 2.1.352 could
not enable Code Mode through the test gateway, so the regression uses
synthetic Bash events. Dispatch from an enabled `REPL` session remains
unverified. The harness does not inspect the outer JavaScript.

### 3. Other registered hooks

| Hook | Event | What it does |
|---|---|---|
| `credential_file_read_guard.sh` | PreToolUse: Read, Grep, MCP file reads | Denies reading credential files such as `.env`, `.netrc` and private keys |
| `credential_scrub.sh` | After a tool call | Redacts values whose hashes are in the local manifests. Without manifests it has nothing to match |
| `branch_policy_guard.sh` | PreToolUse: Bash, Monitor | Denies `git commit` on `main`, and a push of `main` while it is ahead of `dev`. `HARNESS_ACK_MAIN_COMMIT=1`, `--no-verify` or `-n` in the command lets the commit through, `HARNESS_ACK_MAIN_PUSH=1` the push |
| `pg_rotation_propagation_guard.sh` | PreToolUse: Bash, Monitor | Denies a PostgreSQL password change until `PG_ROTATION_PROPAGATION_ACK=1` confirms that every consumer gets the new value |
| `sanada_autobackup.sh` | PreToolUse: Bash, Monitor | Copies files to `~/sanada_backup_persistent/` before a destructive file command. Never blocks |
| `subaruedit_hex_codec_guard.py` | PreToolUse: Bash, Monitor | Denies one obsolete way to build subaruEdit `.hex` files |
| `check_zsh_reserved_vars.sh`, `check_psycopg_placeholders.sh` | PreToolUse: Write, Edit | Deny assignments to zsh read-only variables, and two kinds of psycopg call that always fail |
| `fat_output_advisor.sh`, `negative_claim_advisor.sh` | PreToolUse | Advice only: narrow a large output; say what was searched before writing that something does not exist |
| `secret_delivery_prompt.py` | UserPromptSubmit | Records a one-time permission when the user's prompt authorizes one `scp` delivery of a secret file |
| `mcp_failed_notice.py` | UserPromptSubmit, SessionStart | Reports recorded MCP connection failures on early prompts and after compaction or resume |
| `fabricated_user_turn_advisor.py`, `fabricated_user_turn_guard.py` | Stop; before and after tool calls | Detect a user message that the model wrote itself (at Stop, and on Claude also before each tool call), then hold back tool calls in that session until the operator acknowledges it |
| `stall_autocontinue.sh` | Stop | Continues a turn that ended on a malformed tool call, up to a limit |
| `context_lifecycle.py` | Several | Keeps a small checkpoint for continuing after a compaction |
| `temporal_anchor.sh`, `tmux_self_name.sh` | SessionStart | Add the date and recent repository activity; name the tmux window |
| `ghost_inject.sh`, `recent_topics_inject.sh`, `codex_hippocampus_session_start.sh` | SessionStart | Add context from the optional hippocampus-mcp companion. Without it they do nothing |

### MCP connection notices

Claude Code can write MCP connection results after startup and even after
the first prompt. Each prompt checks the latest recorded attempt for this
session and server until the first notice. If no notice appears, the first
prompt after ten minutes starts the final check. An incomplete check gets
up to two retries on subsequent prompts. Compaction and resume always check
again. There is no background polling.

A `dial_failed` event asks Claude to tell the owner once to check `/mcp`
at this pane and reconnect if needed. A later `dial_start` clears the warning
even without a success event. Server stderr and plain error messages do
not establish a connection failure. The log can lag behind a reconnect,
so check `/mcp` for live status.

The hook reads files in reverse timestamp order for each server from
`claude-cli-nodejs/<project>/mcp-logs-<server>/` under `~/Library/Caches` on
macOS or `~/.cache` on Linux. It stops at this session's latest dial attempt.
An unreadable, damaged or oversized log (over 1 MiB) leaves the check
incomplete and suppresses that server's notice. A 150 ms timeout leaves
the check incomplete and suppresses all output. The hook never copies error
text into context.

The modification time of `~/.claude/state/mcp-first-<session hash>` starts
the ten-minute window at the first check. The file starts empty. A notice
records `notified` and ends prompt checks. Without a notice, the file records
`1` or `2` for incomplete final checks. It records `closed` when a final
check completes without a failure or when three final checks are incomplete.
It persists across restarts without automatic cleanup.

Register CLI alternatives in [mcp_fallbacks.py](hooks/mcp_fallbacks.py).
For `capacity-oracle`, Claude can use `capacity-oracle headroom`. The hook only
displays the command. It never starts a server or runs the fallback.
Codex loads the same hook definitions and can require a one-time approval
in `/hooks` after update. The notice exits silently there.

### Starting without hippocampus memory

`HARNESS_HIPPOCAMPUS_INJECT_DISABLE=1` turns off both `ghost_inject.sh` and
`recent_topics_inject.sh`. To set it for one start only, add this alias to your
shell profile and type `claude-nomem` instead of `claude`:

```sh
alias claude-nomem='HARNESS_HIPPOCAMPUS_INJECT_DISABLE=1 claude'
```

The variable reaches only that `claude` process and its hooks. Plain `claude`
still receives memory. The conversation is still stored.

### Notice after a model switch

When the CLI switches the model because of the safeguards, it writes a system
row of subtype `model_refusal_fallback` to the transcript at the end of the
turn. `context_lifecycle.py` sees the row on the next Stop or PostToolUse and
shows one line saying whether hippocampus memory was injected at the start of
the session, and by which hook. It reads small per-session marker files that
the two injection hooks write to `~/.claude/state/hippocampus_inject/` when they
inject. The markers name the hook only, never content. The notice only informs:
it does not block, edit or resend anything, and it appears once per switch.

### Unregistered advisory hooks

Stage 2 removed `admission_reminder.sh`, `long_task_advisor.sh` and
`check_early_check_timer.sh` from the manifest. The scripts remain available
for older configurations and direct tests. `negative_claim_advisor.sh` and
the harness-rails `self_check_reminder.sh` remain registered.

### Opt-in: Japanese reply gate

`japanese_reply_gate.py` is registered as a Stop hook but is off by default
([#768](https://github.com/hrmtz/claude-harness/issues/768)). When on, it sends
back a final reply whose prose is less than 30% Japanese, once per stop. It acts
only when one of these holds:

- `HARNESS_JAPANESE_REPLY_GATE=1`;
- or the variable is unset and `~/.config/harness/enable/japanese_reply_gate`
  is a readable regular file (its content is ignored).

`HARNESS_JAPANESE_REPLY_GATE=0` forces it off even when the file exists. Any
other value counts as unset. A directory, a dangling symlink or an unreadable
file counts as no file. The file reaches every launcher (Claude, Codex,
Formation panes, remote spawn, cron), which a shell-rc variable does not. To
turn it on for a host:

```sh
mkdir -p ~/.config/harness/enable && touch ~/.config/harness/enable/japanese_reply_gate
```

## Manual config (without plugin install)

This example wires only the command, PowerShell and file-read guards and the
pattern scrubber. Take further entries from [`hooks/hooks.json`](hooks/hooks.json).
Add to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "Bash|Monitor",
      "hooks": [{ "type": "command", "command": "bash ~/.claude/hooks/bash_command_guard.sh", "timeout": 5 }]
    }, {
      "matcher": "Read|Grep",
      "hooks": [{ "type": "command", "command": "bash ~/.claude/hooks/credential_file_read_guard.sh", "timeout": 5 }]
    }, {
      "matcher": "PowerShell",
      "hooks": [{ "type": "command", "shell": "bash", "command": "bash ~/.claude/hooks/powershell_guard.sh", "onFailure": "block", "timeout": 5 }]
    }],
    "PostToolUse": [{
      "matcher": "Bash|Monitor|Grep|Task|Agent|WebFetch|mcp__.*",
      "hooks": [{ "type": "command", "command": "bash ~/.claude/hooks/credential_value_scrub.sh", "timeout": 10 }]
    }],
    "PostToolUseFailure": [{
      "matcher": "Bash|Monitor|Grep|Task|Agent|WebFetch|mcp__.*",
      "hooks": [{ "type": "command", "command": "bash ~/.claude/hooks/credential_value_scrub.sh", "timeout": 10 }]
    }]
  }
}
```

From the repository root, copy the hooks and their shared helper together.

```bash
mkdir -p ~/.claude/hooks
cp -r plugins/harness-core/hooks/* ~/.claude/hooks/
cp plugins/harness-core/lib/portable.sh ~/.claude/hooks/portable.sh
```

## Dependencies

- `bash` (3.2+; macOS `/bin/bash` 3.2 is supported)
- `jq` — for parsing hook stdin and emitting `hookSpecificOutput` JSON
- `sed` — for regular expression substitutions
- `python3` (**3.10+**) — for append-safe JSONL updates and detached follow-up
  processes. Several hooks use `X | None` annotations. macOS
  `/usr/bin/python3` is 3.9, so put a newer `python3` (e.g. Homebrew's) first
  on `PATH`
- `rg` (ripgrep) — the Grep tool guard runs it directly to list the files a
  search would touch (`brew install ripgrep` on macOS)
- **PyYAML** for that `python3` (`import yaml`) — required. The bash guard
  parses a SOPS file to confirm it is a flat mapping before it allows
  `sops exec-env`; without PyYAML it cannot check and denies **every**
  `sops exec-env`. The hash scrubber reads the builder's `*.scrub.json`
  manifests with the standard library. It imports PyYAML only when loading
  legacy `*.scrub.yaml` manifests. If a required module is unavailable, the
  scrubber warns the caller and records the failure in `hooks.log`.
- `grep` — POSIX ERE (`grep -E`)

Most Linux distributions package PyYAML (Debian/Ubuntu: `python3-yaml`); macOS does not ship it.
Check with the `python3` that is first on the hooks' `PATH`:

```bash
python3 -c 'import yaml' && echo ok
```

On macOS, install it for that interpreter. Homebrew has no PyYAML formula and
its `python3` refuses a plain `pip install` (PEP 668), so install it into your
user site:

```bash
python3 -m pip install --user --break-system-packages pyyaml
```

Windows users should use WSL2.

## State / logging

Hooks write logs to `~/.claude/state/hook_logs/hooks.log` and use `~/.claude/state/` for transient state. Existing logs are append-only.

The fabricated-turn Stop hook checks `last_assistant_message` first. A host can
send only the final text block. After a negative result, the hook checks earlier
blocks for transport envelopes only when the last 1 MiB of the Claude transcript
links the same session, prompt, message and final text through consecutive blocks.
An earlier role marker alone cannot trigger this check. Without a direct string,
the existing transcript reader handles the last assistant message.

When the direct string yields no match and the hook cannot verify that chain,
it appends `source=last_assistant_message coverage=unverified` to
`~/.claude/state/fabricated_user_turn_guard/guard.log` on a best-effort basis.
The entry includes the first 16 hex digits of the session ID's SHA-256 digest
or `unknown`. It contains no message text, prompt ID or transcript path.
This means earlier blocks may be missing. It does not arm quarantine.

On Claude, the guard also runs the same detector before each tool call, on the
last assistant message in the last 1 MiB of the transcript. A hit arms the same
quarantine, so the tool calls of the message that contains the fabricated turn
already ask. The guard skips the transcript when its size and modification time
match the last clean scan (`<session>.scan` in the guard's state directory).
Measured on a 1.7 MiB synthetic transcript, 300 calls: about 2.6 ms (p50) per
call for a new transcript tail, about 0.06 ms when it is unchanged.

If the guard itself fails before a tool call (for example a corrupt state file),
the call is allowed. On Claude the first such failure in a session shows one
warning that names the guard and the exception class, never its message. The
`<session>.warned` file keeps later calls of that session silent. Every failure
is logged to `guard.log`.

## Customization

- **Add a credential pattern** by editing `PATTERNS` in `credential_patterns.sh`. The last `|` separates the POSIX ERE from the replacement. Reserve `~` for the sed delimiter.
- **Add a block rule**: edit `bash_command_guard.sh` `PATTERNS_REASONS` array, format `'<regex>:::<explanation>'`. After an edit the Go version no longer matches and the shell guard answers
- **Include memory mtimes in temporal grounding**: set `HARNESS_TEMPORAL_MEMORY_DIR=/path/to/memory`.

After editing, restart Claude Code (or just start a new session — hooks are loaded at session init).

## How the guards and scrubbers work together

`bash_command_guard.sh` checks commands before execution.
`credential_value_scrub.sh` checks tool results and scrubs the transcript
when it detects an exposed value. Rotate exposed credentials even if
the transcript was scrubbed.
