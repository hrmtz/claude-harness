# Runbook: remove the Stage 2 advisory hooks from live wiring

Stage 2 of [`designs/harness_lightening_plan.md`](designs/harness_lightening_plan.md)
deletes `code_review_suggest.sh` (harness-core) and `formation_suggest.sh`
(harness-formation), their manifest entries and the Kimi overlay entry
([#497](https://github.com/hrmtz/claude-harness/issues/497)). Merging does not
change any live config:

- `scripts/sync_hooks_to_live.py` never removes an entry a manifest dropped
  ([#496](https://github.com/hrmtz/claude-harness/issues/496)).
- `install-kimi-hooks.sh` would remove the Kimi entry, but it also normalises
  commands and removes matching registrations outside its generated block,
  such as a hand-written entry for another clone's `branch_policy_guard.sh`.

So each host removes the entries itself, one CLI at a time, with
`scripts/retire_live_hook.py` for Claude and Kimi. **Do not run sync, an
installer or `render_kimi_hooks.py` while following this runbook.**

## What the script does and does not do

It rebuilds the entry that sync (Claude) or the Kimi installer wrote from the
manifests at `--rev`: the event, the block's attributes (the `matcher` key
present or absent) and every attribute of the entry. A personal copy with
another `timeout`, a `statusMessage`, `"matcher": ""` or a missing attribute is
not equal to it and is kept.

It stops with nothing changed (exit 1) when:

- the file is a symlink, not a regular file, or has more than one hard link;
- the JSON has a duplicate key or a non-finite number such as `1e400`;
- not exactly one registration equals the entry;
- the Kimi table is outside the generated block, or a key outside its section
  belongs to it (the end marker is a comment, so a key below it belongs to the
  last table);
- the parsed result would differ from the original in anything but that one
  registration;
- the Claude drift check (`scripts/check_hook_wiring_drift.py`) cannot read
  the file or the candidate (exit other than 0 or 1);
- the file changed between the first read and the final check.

Otherwise it removes that registration, and its block only if the block is
left empty. Other blocks, empty or not, stay. It prints the drift lines that
change (Claude), copies the original to
`~/sanada_backup_persistent/hook_removal_<cli>_<YYYYMMDD_HHMMSS>_<random>/original`,
renames the new file into place, and only then writes `removed.json` (the
entry, its position and the hashes) next to it, and for Kimi `section.toml`. Exit 2 is an input error with
nothing changed. Exit 3 means the removal is applied but the record could not
be written; the original is in the printed directory.

It cannot stop a write that lands between its final check and the rename.
Stop the other writers for each step, removal and rollback alike.

## Before you start

The Stage 2 pull request is merged and the canonical checkout is up to date.
`REV` is the commit before the deletion, whose manifests still register both
hooks:

```bash
REPO=~/projects/claude-harness
git -C "$REPO" pull --ff-only
REV=$(git -C "$REPO" log -1 --format=%H --diff-filter=D -- plugins/harness-core/hooks/code_review_suggest.sh)^
git -C "$REPO" show "$REV:plugins/cross_cli_hooks.json" | grep -c code_review_suggest   # expect 1
T="python3 -B $REPO/scripts/retire_live_hook.py"
```

If a removal prints `equal to what ...: 0`, the live entry was written from an
older manifest. Find the revision that last changed it with
`git -C "$REPO" log --format='%h %ad' -- plugins/harness-core/hooks/hooks.json`
and try that as `REV` with `--dry-run`, or leave the entry.

If the script refuses a symlink, look at where it points. Pass the target with
`--file <path>` only if that file is the one the CLI reads and nothing else
points to it.

## Where each hook is registered

| CLI | Wiring | `code_review_suggest.sh` | `formation_suggest.sh` | Step |
|---|---|---|---|---|
| Claude Code | `~/.claude/settings.json`, written by sync | yes | yes | script |
| Kimi | generated block of `${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml` | yes | no | script |
| Codex | cached generation of each enabled plugin | yes | yes | version bump in the PR, then the launcher |
| Grok | `~/.grok/hooks/harness.json` | no | no | check only |
| agy | its own copy of harness-core and harness-rails | never ran (agy skips UserPromptSubmit) | not installed | check only |

Grok also runs the entries of `~/.claude/settings.json` unless
`[compat.claude] hooks = false` is set ([`grok_hooks.md`](grok_hooks.md)); the
Claude step removes them there too.

## Claude Code

Close every Claude Code session on this host (a session can write its
settings) and run the steps from a plain terminal. `pgrep -fl claude` should
list no Claude Code process. Then:

```bash
$T --cli claude --hook harness-core/hooks/code_review_suggest.sh --rev "$REV" --dry-run
$T --cli claude --hook harness-core/hooks/code_review_suggest.sh --rev "$REV"
$T --cli claude --hook harness-formation/hooks/formation_suggest.sh --rev "$REV" --dry-run
$T --cli claude --hook harness-formation/hooks/formation_suggest.sh --rev "$REV"
```

Each run prints `entries equal to what sync wrote: 1` and the drift lines that
change. Both entries are dispatcher commands, which the drift check counts
under `UNRESOLVED (unparsed command)` once the manifest no longer declares
them. With nothing else drifting, the first removal shows
`[UserPromptSubmit] 2` → `1` and the second removes that section and turns
`exit 1` into `IN SYNC` and `exit 0`. A count that was higher stays higher by
the same amount; the check need not pass, a personal copy kept on purpose is
still counted. Any other changing line: stop before the real run.

Check each removal by eye; only the removed entry's lines may differ:

```bash
diff <(python3 -m json.tool <dir>/original) <(python3 -m json.tool ~/.claude/settings.json)
```

## Kimi (`code_review_suggest.sh` only)

Close every Kimi session on this host. Then:

```bash
$T --cli kimi --hook harness-core/hooks/code_review_suggest.sh --rev "$REV" --dry-run
$T --cli kimi --hook harness-core/hooks/code_review_suggest.sh --rev "$REV"
diff <dir>/original "${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml"
bash "$REPO/scripts/check_cross_cli_hooks.sh" --live
```

The `diff` must show only the deleted `[[hooks]]` table (its four lines and
the blank line after it). Before the removal, `check_cross_cli_hooks.sh
--live` reports that the generated block differs from the Stage 2 overlay;
after it, that report is gone. A kept entry of another clone is reported
before and after alike.

## Codex

Nothing in `~/.codex` is edited by hand. The Stage 2 pull request bumps the
version of both plugins (`harness-core` to `0.1.0+codex.20261223120000`,
`harness-formation` to `0.2.0+codex.20261223120000`). The launcher publishes
new generations from the checkout beside the old ones, which stay in the
cache.

Before the launcher runs, compare the generation Codex uses now with the
checkout. The cache may lag the checkout by more than Stage 2:

```bash
C="${CODEX_HOME:-$HOME/.codex}/plugins/cache/claude-harness"
ls -1 "$C/harness-core" "$C/harness-formation"     # the newest existing directory is the current one
diff "$C/harness-core/<current>/hooks/hooks.json" "$REPO/plugins/harness-core/hooks/hooks.json"
diff "$C/harness-formation/<current>/hooks/hooks.json" "$REPO/plugins/harness-formation/hooks/hooks.json"
```

Each `diff` must show only the removed entry. If it shows more, the new
generation would also deploy those changes: stop and settle them first.
Then:

```bash
CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe
diff "$C/harness-core/0.1.0+codex.20261223120000/hooks/hooks.json" "$REPO/plugins/harness-core/hooks/hooks.json"
diff "$C/harness-formation/0.2.0+codex.20261223120000/hooks/hooks.json" "$REPO/plugins/harness-formation/hooks/hooks.json"
```

Both `diff`s are empty. Start a new Codex thread and check `/hooks`: neither
hook is listed under UserPromptSubmit.

## Grok

```bash
grep -c -e code_review_suggest -e formation_suggest ~/.grok/hooks/harness.json   # expect 0
```

## agy

Nothing to do. agy never ran either hook. After the pull,
`scripts/check_agy_plugin_drift.py` reports
`code_review_suggest.sh (removed from checkout)` for harness-core; the copy is
never run. Do not reinstall the plugin for this: the check does not compare
agy's converted manifest, so it cannot show what else a reinstall would
replace.

## Rollback: put back only the removed entries

The removal record and the backup are enough; nothing depends on reverting
this pull request as a whole, which would also delete this runbook and the
script.

1. **Repository.** On a branch from `dev`, restore the two hook files, their
   manifest entries and the Kimi overlay entry, keep the script, its test and
   the docs, and bump both Codex plugin versions to a suffix later than
   `20261223120000`:

   ```bash
   git revert --no-commit -m 1 <merge commit of the Stage 2 pull request>   # no -m for a squash commit
   git restore --staged --worktree --source HEAD -- scripts/retire_live_hook.py \
     scripts/tests/test_retire_live_hook.py docs/hook_removal_stage2_runbook.md \
     docs/hook_wiring_drift.md docs/INDEX.md .github/workflows/harness-formation.yml
   # edit the two .codex-plugin/plugin.json versions, then commit and open a PR to dev
   ```

   After it merges, pull it into the canonical checkout. The dispatcher runs
   hooks from that checkout, so the files must be back before the entries.

2. **Claude.** Close every Claude Code session as for the removal. For each
   record, newest first (`ls -1d ~/sanada_backup_persistent/hook_removal_claude_*`;
   use only directories that contain `removed.json`):

   ```bash
   D=$(mktemp -d ~/sanada_backup_persistent/hook_rollback_claude_$(date +%Y%m%d_%H%M%S)_XXXXXX)
   cp -p ~/.claude/settings.json "$D/before"
   cat <dir>/removed.json
   ```

   In an editor, put the `hook` object back into
   `hooks.<event>[block_index].hooks` at position `hook_index` (counted from 0).
   If `block_removed` is true, put a new block back at `block_index` instead:
   the `block_attributes` with `"hooks": [<hook>]`. If the file changed since
   the removal and that block is no longer there, add the hook to a block of
   that event with exactly these attributes, or append the new block to the
   event. Then:

   ```bash
   python3 -m json.tool ~/.claude/settings.json >/dev/null && echo valid
   diff <(python3 -m json.tool "$D/before") <(python3 -m json.tool ~/.claude/settings.json)
   ```

   The `diff` must show only the inserted lines. Otherwise copy
   `"$D/before"` back.

3. **Kimi.** Close every Kimi session. Back up the file the same way
   (`hook_rollback_kimi_...`), then paste the contents of `<dir>/section.toml`
   (the table as it was, with the blank line after it) directly above the end
   marker `# <<< harness-kimi hooks <<<`. Then:

   ```bash
   python3 -B -c 'import sys, tomllib; tomllib.load(open(sys.argv[1], "rb")); print("valid")' \
     "${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml"
   diff "$D/before" "${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml"
   bash "$REPO/scripts/check_cross_cli_hooks.sh" --live
   ```

   The `diff` shows only the pasted table, and the live check reports the
   generated block as matching the restored overlay.

4. **Codex.** Run `CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe`. The new
   generation must `diff` empty against the checkout's manifests, and against
   the Stage 2 generation it must show only the restored entry.

agy and Grok need nothing. The hook files stay in `~/.claude/hooks/`
throughout: sync never deletes them.

## Afterwards

Where a removed hook can still start, and what happens:

- A Claude or Grok session started before the removal keeps the entries it
  loaded. Their dispatcher command runs the hook from the checkout, where the
  file no longer exists, so `harness-hook` exits 127 (`script not found`) and
  the hook does nothing. Only on a host without the dispatcher does the
  fallback run the old copy in `~/.claude/hooks/`.
- A Codex thread started before the new generation keeps its old generation.
  Its dispatcher commands exit 127 in the same way; without the dispatcher
  the old cached copy runs.
- A Kimi session started before the removal runs the command from the
  checkout directly and exits 127.
- A personal copy you kept runs whatever its command points to.

Note the host, CLI and date of each removal on
[#497](https://github.com/hrmtz/claude-harness/issues/497), so that the
two-week observation of the plan starts from it.
