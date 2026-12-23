# Encrypted agent session backups

`scripts/agent-session-backup` leaves the owner's local files readable and encrypts each selected file with age before calling `rclone copyto`. It never deletes local originals or remote objects. Changed files replace the object at the same relative path.

## Run one source

Use Bash 3.2 or later, Python 3 with SQLite backup support, age and rclone. The state lock uses Perl on macOS and `flock` on Linux. Supply the following values through the environment.

- `HARNESS_JSONL_BACKUP_DEST` is the rclone **base** for the wrapper, for example `remote:bucket/agent-sessions-enc`.
- `HARNESS_JSONL_BACKUP_RECIPIENT` holds one or more public age recipients separated by spaces or newlines. Include a recovery recipient and keep its identity separately. Any one matching identity can decrypt the files.
- `HARNESS_JSONL_BACKUP_HOST` defaults to `hostname -s`. Use a unique, stable name for each sender.

The wrapper reads no secret files. The [cron template](../scripts/hippocampus_backup.crontab) uses `sops exec-env` with a flat scalar mapping for these values and the rclone environment. It appends the wrapper's stdout and stderr to each source's log. Use a separate configuration for each host.

```bash
scripts/agent-session-backup claude
scripts/agent-session-backup grok --full
```

| Source | Root under `$HOME` | Selected relative paths |
| --- | --- | --- |
| `claude` | `.claude/projects` | All `*.jsonl`, including subagents, plus `.claude/history.jsonl` |
| `codex` | `.codex/sessions` | All `*.jsonl`, plus `.codex/history.jsonl` and `.codex/session_index.jsonl` |
| `grok` | `.grok/sessions` | All regular files, including chat history, summaries and the search DB |
| `kimi` | `.kimi-code` | `sessions/*` recursively, including state and wires, plus `session_index.jsonl` |
| `agy` | `.gemini/antigravity-cli` | Conversations, settings, logs and other regular files except the rebuildable top-level `builtin/`, `cache/` and `updater/` trees |

The wrapper writes `<base>/<host>/<source>/<relative-path>.age`. Claude and Codex keep their existing session paths. If present, the sibling history and index files go under `_history/` in the source prefix. The scan never walks the rest of either CLI home.

**Prefixes alone do not isolate hosts.** A bucket-scoped R2 writer can overwrite another host's prefix. This setup has no object lock and uses a long-lived recovery recipient. Object names expose paths and session IDs, and age does not authenticate the sender. Keep restored files outside watched directories.

## Selection and incremental state

The scan counts symlinks without following them and skips other non-regular files. The log and the unencrypted, counts-only `_manifest.json` distinguish unchanged files (`skipped`), links (`symlinks`), regular files outside the selector (`unmatched`) and the following filename exclusions (`excluded`).

- Known credential names include `antigravity-oauth-token-*`, `auth.json`, `oauth_creds.json`, `credentials`, `credentials.*`, `.credentials.*`, `.env`, `.env.*`, `.netrc`, `rclone.conf`, `*.key`, `*.pem`, `*.p12` and `*.sops.*`. Copying credentials to R2 widens exposure. Sign in again to reissue login tokens. Filename checks cannot remove secrets embedded in sessions.
- `*.lock` files describe transient process state. SQLite `-wal`, `-shm` and `-journal` sidecars belong to the live database. Restore the snapshot alone.

If `find` cannot complete the scan, the script logs its diagnostics and adds one to `failed`. It still processes the files listed, uploads the counts and exits 1. The next run skips files that were backed up successfully.

For `.db`, `.sqlite` and `.sqlite3`, Python's SQLite online backup API opens the source read-only and copies committed pages, including WAL changes, into a private temporary directory. A snapshot failure leaves the file pending and returns a nonzero status. The script never falls back to uploading a raw live DB.

The wrapper uses `~/.local/state/agent-session-backup/<host>/<source>/manifest.tsv` and `~/.local/log/agent-session-backup-<source>.log`. Override these with `HARNESS_JSONL_BACKUP_STATE` (the exact directory) and `HARNESS_JSONL_BACKUP_LOG`. Give each source its own state directory. The lock there prevents overlapping runs.

The default TSV columns are relative path, whole-second mtime and size in bytes. SQLite checks include the latest WAL mtime and combined size. Only successful uploads advance a row. A same-size edit within one second can go undetected. Paths containing tabs or newlines fail explicitly. Incremental runs use local state without listing remote objects. Use `--full` after changing destinations or recipients, or to replace missing objects.

The Stage 1 Mac helper uses nanosecond mtime and adds a fourth column, the SHA-256 digest of host, source and relative path separated and terminated by NUL, followed by the exact bytes streamed into age. The initial manual run privately records successful transfers by hashed path binding and closes each source on success. Only the first successful copy of each eligible path can qualify, even after a partial failure. Once all five sources succeed the set is frozen. New paths in a completed source, changed retries and subsequent TSV updates cannot extend the owner's initial exception. A missing original needs a matching prior proof before the receiver can import the archived object. The legacy chichibu format stays unchanged.

### Existing installations and custom sources

The installed chichibu caller already supplies the final destination, source-specific state and log, and public recipients from `~/.config/agent-session-backup/recipients`. Its direct call continues to use the same TSV and object names without conversion.

For the repository wrapper on `chichibu`, set both `HARNESS_JSONL_BACKUP_HOST=chichibu` and `HARNESS_JSONL_BACKUP_LEGACY=1`. This works even when `hostname -s` returns a different name. Supply the same base and public recipients to preserve `<base>/<source>` and `~/.local/state/agent-session-backup/<source>/manifest.tsv`. Keep unrelated historical archives outside the destination base.

`bash scripts/backup_jsonl_to_r2.sh [--full]` still treats `HARNESS_JSONL_BACKUP_DEST` as the **final** destination. It defaults to Claude, `*.jsonl` and the original `~/.local/state/hippocampus_backup/manifest.tsv`. Only the wrapper uses `HARNESS_JSONL_BACKUP_LEGACY`. For a custom `HARNESS_JSONL_BACKUP_SRC`, set a dedicated `HARNESS_JSONL_BACKUP_STATE`. The optional `HARNESS_JSONL_BACKUP_GLOB` is a Bash extended glob over the full relative path. Quote `'*'` to select all regular files subject to the exclusions above.

## Recover on a separate host

Use read access to the object and one matching identity. Set `prefix` to the original sender's destination and `RECOVERY_IDENTITY` to the local identity path. Use a fresh private directory.

```bash
umask 077
work=$(mktemp -d)
prefix="${HARNESS_JSONL_BACKUP_DEST%/}/host-a/claude"
rel='-home-owner-projects-X/session-id.jsonl'
rclone copyto "$prefix/$rel.age" "$work/session.age"
age -d -i "$RECOVERY_IDENTITY" -o "$work/session.jsonl" "$work/session.age"
```

For a whole source, copy the prefix to a fresh directory with `rclone copy "$prefix/" "$work/tree/"` and decrypt each `.age` file separately. A token may support a known object path while denying bucket listing.

Run `/bin/bash scripts/test_backup_jsonl_config.sh` for offline verification. It uses synthetic files and a local rclone stub. With `age` and `age-keygen` on PATH it also verifies recovery with a disposable identity in a separate home directory.
