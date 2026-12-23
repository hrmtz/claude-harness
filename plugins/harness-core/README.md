# harness-core

A defense-in-depth set of Claude Code hooks against credential leaks and workflow lapses. The full wired set is in `hooks/hooks.json` (authoritative — the count lives there, deliberately not copied into prose that would drift); this README documents the original core trio in detail, but the plugin has grown well beyond it (credential scrubbers, branch-policy / rotation-propagation / 真田 auto-backup guards, session-context rails, and a Stop/SubagentStop **security-review depth gate** — `sr_depth_gate.py`, which blocks a `/security-review` no-findings verdict when a changed file was never opened with Read — etc.).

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
then records the outcome in `incidents.log`.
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

The shared catalog in `credential_patterns.sh` covers provider tokens, bearer
headers, URL passwords, private key blocks and assignments. The assignment
rules require at least 16 characters and cover quoted values, spaces around
`=`, camelCase labels, `--password`, `--token`, `--api-key` and MySQL's `-p`.

Lock, shard and similar key constants holding an integer or a word identifier,
unquoted settings attributes, file options holding a path, and dates in name
fields are left alone. A literal in the same position is still redacted.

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

For PEM private keys, the scanner recognizes standalone quoted or bracketed
headers, quoted anchored patterns and empty blocks with a matching footer.
It checks actual and escaped line breaks. An unquoted header at end of file,
prose following a header and ambiguous fragments still trigger an alert.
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
nothing. Incomplete scans and `--all-hits` also ignore acknowledgements.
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

Use a separate `--state` file per `--root`. The default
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

### 2. `bash_command_guard.sh` — PreToolUse / Bash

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

Claude Code's [PowerShell tool](https://code.claude.com/docs/en/tools-reference#powershell-tool)
uses a different command language. `powershell_guard.sh` refuses every call to
that tool, including read-only commands. Use Bash for POSIX commands. On hosts
without Bash this can leave Claude Code without a shell tool.

According to the [Code Mode documentation](https://code.claude.com/docs/en/code-mode#permission-checks),
nested Bash calls reach the regular Bash hooks. Claude Code 2.1.352 could
not enable Code Mode through the test gateway, so the regression uses
synthetic Bash events. Dispatch from an enabled `REPL` session remains
unverified. The harness does not inspect the outer JavaScript.

### 3. `admission_reminder.sh` — UserPromptSubmit

When the **user prompt OR the last 3 assistant turns** contain certain admission keywords, injects a reflexive procedure into context as `additionalContext`.

**Pattern catalog** (excerpt):

| Trigger | Reminder |
|---|---|
| `リーク \| leak \| credential.*leak \| password.*expos \| api.*key.*出` | sanitize active jsonl + rotate + log to memory |
| `沈黙 \| silent \| broadcast.*忘 \| 沈黙.*\dh` | lead role status broadcast required (mailbox tail + 4-item broadcast set) |
| `todo \| あとで \| メモ \| 忘れ.*ない` | `gh issue create` externalize, don't keep in head |
| `壊れ \| broken \| 復元.*でき` | persistent backup path reminder |
| `(issue\|memory\|todo\|タスク).*(化\|登録).*(しとく\|する).*\?` | autonomy-scope tasks: just do it, don't ask permission |
| `ちょうど書いた直後.*違反 \| memory 化した瞬間` | recursive meta-violation → structural fix urgent |
| `連発 \| systematic.*failure \| N 回目` | recurrence detected → hook / wrapper required |
| `放置 \| やってない \| 抜けて \| 忘れて` | unfinished work admission → catch up before user calls it out |

Some patterns are project-specific (memory file names, mailbox path) — feel free to fork and adapt the `REMINDERS` dict for your own workflow.

## Manual config (without plugin install)

If you don't want to use the plugin marketplace, add to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "Bash",
      "hooks": [{ "type": "command", "command": "bash ~/.claude/hooks/bash_command_guard.sh", "timeout": 5 }]
    }, {
      "matcher": "PowerShell",
      "hooks": [{ "type": "command", "shell": "bash", "command": "bash ~/.claude/hooks/powershell_guard.sh", "onFailure": "block", "timeout": 5 }]
    }],
    "PostToolUse": [{
      "matcher": "Bash|Grep|Task|Agent|WebFetch|mcp__.*",
      "hooks": [{ "type": "command", "command": "bash ~/.claude/hooks/credential_value_scrub.sh", "timeout": 10 }]
    }],
    "UserPromptSubmit": [{
      "hooks": [{ "type": "command", "command": "bash ~/.claude/hooks/admission_reminder.sh", "timeout": 5 }]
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

## Customization

- **Add a credential pattern** by editing `PATTERNS` in `credential_patterns.sh`. The last `|` separates the POSIX ERE from the replacement. Reserve `~` for the sed delimiter.
- **Add a block rule**: edit `bash_command_guard.sh` `PATTERNS_REASONS` array, format `'<regex>:::<explanation>'`
- **Add an admission keyword**: edit `admission_reminder.sh` `REMINDERS` dict, format `['<regex>']='<reminder text>'`
- **Include memory mtimes in temporal grounding**: set `HARNESS_TEMPORAL_MEMORY_DIR=/path/to/memory`.

After editing, restart Claude Code (or just start a new session — hooks are loaded at session init).

## Why these three together?

They're **three layers of the same defense**:

1. **Pre-execution gate** (bash_command_guard) — blocks the obvious bad commands before they run
2. **Post-execution sanitize** (credential_value_scrub) — catches what slipped through, scrubs the transcript
3. **Reflexive reminder** (admission_reminder) — when the agent or user **notices something went wrong**, force the recovery procedure into context immediately, don't wait for memory recall

Each layer covers what the others miss. Removing any one creates a gap.
