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

So each host removes the entries itself, with `scripts/retire_live_hook.py`,
one CLI at a time. **Do not run sync, an installer or `render_kimi_hooks.py`
while following this runbook.**

What the script guarantees:

- It rebuilds the exact entry that sync (Claude) or the Kimi installer wrote
  from the manifests at a given revision, every attribute and the block's
  `matcher` key (present or absent) included. It changes the file only when
  exactly one registration is equal to that entry. A personal copy with
  another `timeout`, a `statusMessage`, `"matcher": ""` or a missing
  attribute is not equal, so it is kept.
- Before writing, it copies the file into a new directory
  `~/sanada_backup_persistent/hook_removal_<hook>_<cli>_XXXXXXXX/` and stops if
  the copy does not read back equal.
- It writes to a temporary file, re-checks the live file's hash right before
  the rename, and stops with nothing changed if anything wrote the file since
  it was read.
- It parses the result and requires that it equals the original with exactly
  that one registration gone: every other registration, in order, and every
  other key unchanged.
- `reinsert` puts the recorded entry back into the file as it is then, with
  the same checks, and changes nothing else.

The script prints counts and hook names only. Exit 0 means done or nothing to
do, 1 means refused with nothing changed, 2 a usage or input error.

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

If a removal below prints `equal to what ...: 0`, the live entry was written
from an older manifest. Find the revision that last changed the entry with
`git -C "$REPO" log --format='%h %ad' -- plugins/harness-core/hooks/hooks.json`,
try that as `REV` with `--dry-run`, or leave the entry.

## Where each hook is registered

| CLI | Wiring | `code_review_suggest.sh` | `formation_suggest.sh` | Step |
|---|---|---|---|---|
| Claude Code | `~/.claude/settings.json`, written by sync | yes | yes | script |
| Kimi | generated block of `${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml` | yes | no | script |
| Codex | cached generation of each enabled plugin | yes | yes | version bump in the PR, then the launcher |
| Grok | `~/.grok/hooks/harness.json` | no | no | check only |
| agy | its own copy of harness-core and harness-rails | never ran (agy skips UserPromptSubmit) | not installed | optional reinstall |

Grok also runs the entries of `~/.claude/settings.json` unless
`[compat.claude] hooks = false` is set ([`grok_hooks.md`](grok_hooks.md)); the
Claude step removes them there too.

## Claude Code

Do not change settings in any Claude session while this runs. Dry run first,
then remove each hook:

```bash
for HOOK in harness-core/hooks/code_review_suggest.sh harness-formation/hooks/formation_suggest.sh; do
  $T remove --cli claude --hook "$HOOK" --rev "$REV" --dry-run
done
$T remove --cli claude --hook harness-core/hooks/code_review_suggest.sh --rev "$REV"
$T remove --cli claude --hook harness-formation/hooks/formation_suggest.sh --rev "$REV"
```

Each run prints `equal to what sync wrote: 1`, `backup ok: <dir>`, and the
difference of the drift check (`scripts/check_hook_wiring_drift.py`) before
and after; the outputs are kept as `drift.before` and `drift.after` in the
backup directory. Both entries are dispatcher commands, which the drift check
counts under `UNRESOLVED (unparsed command)` once the manifest no longer
declares them. Expected, with nothing else drifting:

```text
# first removal
<   [UserPromptSubmit] 2
---
>   [UserPromptSubmit] 1
# second removal
< UNRESOLVED (unparsed command):
<   [UserPromptSubmit] 1
< exit 1
---
> IN SYNC ✓ (recognized live wiring == plugin union, modulo allowlisted live-only)
> exit 0
```

A count that was higher before stays higher by the same amount. The drift
check need not pass: a personal copy kept on purpose is still counted.
Any other difference means something else changed: roll back with
`reinsert` (below) and look.

Then compare the first backup with the live file:

```bash
$T compare <first backup dir>/original ~/.claude/settings.json \
  --expect-removed code_review_suggest.sh --expect-removed formation_suggest.sh
```

It must print `ok: only the expected registrations were removed`.

## Kimi (`code_review_suggest.sh` only)

Close every Kimi session on this host first. Then:

```bash
$T remove --cli kimi --hook harness-core/hooks/code_review_suggest.sh --rev "$REV" --dry-run
$T remove --cli kimi --hook harness-core/hooks/code_review_suggest.sh --rev "$REV"
$T compare <backup dir>/original "${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml" \
  --expect-removed code_review_suggest.sh
bash "$REPO/scripts/check_cross_cli_hooks.sh" --live
```

The script edits the text of the generated block only: it deletes the one
`[[hooks]]` table, from its header to the next table or the end marker. The
end marker is a TOML comment, so a key written below it belongs to the last
table of the block; if that table is the target, it is no longer equal to
what the installer wrote and the script refuses. The `compare` comparison is
done with `tomllib` on the whole file. Before the removal,
`check_cross_cli_hooks.sh --live` reports that the generated block differs
from the Stage 2 overlay; after it, that report is gone. A kept entry of
another clone is reported before and after alike.

## Codex

Nothing in `~/.codex` is edited by hand. The Stage 2 pull request bumps the
version of both plugins (`harness-core` to `0.1.0+codex.20261223120000`,
`harness-formation` to `0.2.0+codex.20261223120000`), so the launcher publishes
new generations beside the old ones, which stay in the cache:

```bash
CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe
C="${CODEX_HOME:-$HOME/.codex}/plugins/cache/claude-harness"
ls -1 "$C/harness-core" "$C/harness-formation"
$T compare "$C/harness-core/0.1.0+codex.20261215172927/hooks/hooks.json" \
  "$C/harness-core/0.1.0+codex.20261223120000/hooks/hooks.json" --expect-removed code_review_suggest.sh
$T compare "$C/harness-formation/0.2.0+codex.20261216043314/hooks/hooks.json" \
  "$C/harness-formation/0.2.0+codex.20261223120000/hooks/hooks.json" --expect-removed formation_suggest.sh
```

If the previous generation on this host has another name, compare with that
one. Then start a new Codex thread and check `/hooks`: neither hook is listed
under UserPromptSubmit. Threads started earlier keep their generation, and
the hooks in it, until they end.

## Grok

```bash
grep -c -e code_review_suggest -e formation_suggest ~/.grok/hooks/harness.json   # expect 0
```

## agy

agy never ran either hook. After the pull, `scripts/check_agy_plugin_drift.py`
reports `code_review_suggest.sh (removed from checkout)` for harness-core.
If that is the only line, `agy plugin install "$REPO/plugins/harness-core"`
clears it; if other lines appear, the copy differs in more than this file, so
leave it and handle that drift on its own. The stale copy is never run.

## Rollback: put back only the removed entries

A plain revert and redeploy is not enough: the Kimi installer acts on more
than the target entry, and a Codex launcher keeps selecting the newer cached
generation. Roll back in this order:

1. Revert the Stage 2 pull request on `dev` (and `main` if it reached it), and
   in the same commit bump both Codex plugin versions to a suffix later than
   `20261223120000`. Pull it into the canonical checkout. The dispatcher runs
   hooks from that checkout, so the files must be back before the entries.
2. Claude and Kimi: for each backup directory that `remove` printed, newest
   first:

   ```bash
   $T reinsert --backup <dir> --dry-run
   $T reinsert --backup <dir>
   ```

   It takes its own backup (`hook_reinsert_...`), adds the one entry back to
   its block (Claude: its old position when the block is still there; Kimi:
   the end of the generated block) and refuses if anything else would
   change. It prints `already present` and changes nothing if the entry is
   there. Check with `compare <dir>/original <live file>`: no registration
   removed or added, unless something else changed the file since, which
   then shows by name. Do not run sync or the Kimi installer for this.
3. Codex: `CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe`, then compare,
   for each plugin, the new reverted generation as `OLD` with the Stage 2
   generation as `NEW`: `--expect-removed code_review_suggest.sh` for
   harness-core and `--expect-removed formation_suggest.sh` for
   harness-formation must print `ok`.
4. agy: reinstall harness-core only if you reinstalled it above.

The hook files stay in `~/.claude/hooks/` throughout: sync never deletes them.

## Afterwards

A removed hook still runs in a session or Codex thread started before the
removal, until it restarts, and through any personal copy you kept; nowhere
else. Note the host, CLI and date of each removal on
[#497](https://github.com/hrmtz/claude-harness/issues/497), so that the
two-week observation of the plan starts from it.
