# Runbook: remove the two Stage 2 advisory hooks from live wiring

Stage 2 of [`designs/harness_lightening_plan.md`](designs/harness_lightening_plan.md)
unregisters `code_review_suggest.sh` (harness-core) and `formation_suggest.sh`
(harness-formation). The Stage 2 pull request removes them from the manifests
and from the Kimi overlay. `scripts/sync_hooks_to_live.py` then keeps their
old live entries, because it never removes a registration a manifest dropped.
This runbook removes those entries on each host, after the Stage 2 pull request
is merged and pulled into the canonical checkout. Run it on one host at a time.

`$REPO` below is the canonical checkout (the primary worktree, normally
`~/projects/claude-harness`).

## Where each hook is registered

- Claude Code: both, in `~/.claude/settings.json`. Remove by hand (below).
- Kimi: `code_review_suggest.sh` only, in the generated block of
  `~/.kimi-code/config.toml`. Regenerate the block; do not edit it.
- Codex: both, read from the plugin cache generation of `harness-core` and
  `harness-formation`. Publish a new generation; nothing to edit.
- Grok: neither (the Grok overlay does not list them).
- agy: neither (agy imports only SessionStart, PreToolUse, PostToolUse and
  Stop; both are UserPromptSubmit hooks).

## Claude Code

1. Deploy the new manifests, then confirm that the plan removes nothing and
   adds nothing for these hooks:

   ```bash
   python3 "$REPO/scripts/sync_hooks_to_live.py" --dry-run
   python3 "$REPO/scripts/sync_hooks_to_live.py"
   ```

2. Follow
   [`hook_wiring_drift.md#removing-a-hook-from-the-live-settings`](hook_wiring_drift.md#removing-a-hook-from-the-live-settings)
   once per hook, starting with its backup step. The triples are below.
   In each command, `<HOME>` is the absolute home directory that sync wrote
   (for example `/home/hrmtz`), and `${HOME}` is literal text. The script in
   that section takes the four values as arguments; set them like this:

   `code_review_suggest.sh`: event `UserPromptSubmit`, no matcher,
   `timeout` 5, command:

   ```text
   test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "<HOME>/.claude/hooks/code_review_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-core hooks/code_review_suggest.sh
   ```

   ```bash
   EVENT=UserPromptSubmit MATCHER= TIMEOUT=5
   COMMAND='test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '\''# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1'\'' "${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "'"$HOME"'/.claude/hooks/code_review_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-core hooks/code_review_suggest.sh'
   ```

   `formation_suggest.sh`: event `UserPromptSubmit`, no matcher, `timeout` 3,
   command:

   ```text
   test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "<HOME>/.claude/hooks/formation_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-formation hooks/formation_suggest.sh
   ```

   ```bash
   EVENT=UserPromptSubmit MATCHER= TIMEOUT=3
   COMMAND='test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '\''# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1'\'' "${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "'"$HOME"'/.claude/hooks/formation_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-formation hooks/formation_suggest.sh'
   ```

   The script must print `equal to what sync wrote: 1` for each. A personal
   entry with the same command but another `timeout` or a `statusMessage` is
   kept. If the count is 0 or more than 1, nothing is changed: inspect the
   entries by hand, or leave them.

3. Run the drift check after each removal. The `UNRESOLVED (unparsed command)`
   count for `UserPromptSubmit` drops by one each time. With no other
   leftover, it ends at `IN SYNC`. On any doubt, copy the backup back.

## Kimi (code_review_suggest.sh only)

The entry in the generated block is event `UserPromptSubmit`, no matcher,
`timeout` 5, command
`export HARNESS_CHASSIS=kimi; bash $REPO/plugins/harness-core/hooks/code_review_suggest.sh`
(with `$REPO` expanded). The Stage 2 pull request removes its overlay row from
`plugins/cross_cli_hooks.json`. The installer then rewrites only its own
block and keeps the rest of the file:

```bash
cp -p ~/.kimi-code/config.toml ~/sanada_backup_persistent/kimi_config_$(date +%Y%m%d_%H%M%S).toml
bash "$REPO/install-kimi-hooks.sh"
bash "$REPO/scripts/check_cross_cli_hooks.sh" --live
```

The block no longer contains `code_review_suggest.sh`, and the check exits 0.

## Codex

Codex runs the `hooks/hooks.json` of the cached generation of each enabled
plugin, so the entries leave with the generation built from the new manifests.
The launcher keeps the cached copy while a plugin's manifest version is
unchanged. The Stage 2 pull request must therefore bump the version in
`plugins/harness-core/.codex-plugin/plugin.json` and
`plugins/harness-formation/.codex-plugin/plugin.json`. Then, per
[`codex_plugins.md#update`](codex_plugins.md#update):

```bash
git -C "$REPO" pull --ff-only
CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe
```

Start a new Codex thread and check `/hooks`: neither hook is listed under
UserPromptSubmit. Do not edit the cache or `~/.codex/config.toml` by hand.

## Afterwards

The hook files stay in `~/.claude/hooks/` and in older Codex generations,
where nothing runs them. Note the host and date of each removal on the
Stage 2 issue, so that the two-week observation in the plan starts from it.
