# Runbook: remove the two Stage 2 advisory hooks from live wiring

Stage 2 of [`designs/harness_lightening_plan.md`](designs/harness_lightening_plan.md)
unregisters `code_review_suggest.sh` (harness-core) and `formation_suggest.sh`
(harness-formation). The Stage 2 pull request removes them from the manifests
and from the Kimi overlay. `scripts/sync_hooks_to_live.py` never removes the
Claude entries it wrote earlier ([#496](https://github.com/hrmtz/claude-harness/issues/496)).
The Kimi installer, run with the Stage 2 overlay, would remove the Kimi entry,
but it is not used here: it also normalises commands and removes matching
registrations outside its generated block, such as a hand-written entry for
another clone's `branch_policy_guard.sh`. This runbook removes the entries on
each host by hand,
after the Stage 2 pull request is merged and pulled into the canonical
checkout. Do one host and one CLI at a time.

**Never run sync, an installer or `render_kimi_hooks.py` while following this
runbook.** Every step edits one file by hand, after a backup, with the CLI's
other writers stopped.

`$REPO` is the canonical checkout (the primary worktree, normally
`~/projects/claude-harness`).

## Where each hook is registered

- Claude Code: both, in `~/.claude/settings.json`.
- Kimi: `code_review_suggest.sh` only, in the generated block of
  `${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml`.
- Codex: both, read from the cached generation of the `harness-core` and
  `harness-formation` plugins.
- Grok: neither (the Grok overlay does not list them).
- agy: neither (agy imports only SessionStart, PreToolUse, PostToolUse and
  Stop; both are UserPromptSubmit hooks).

After a removal, an entry you kept on purpose (a personal copy with other
attributes) still runs the hook. So does every session started before the
removal, until it is restarted.

## Claude Code

Follow
[`hook_wiring_drift.md#removing-a-hook-from-the-live-settings`](hook_wiring_drift.md#removing-a-hook-from-the-live-settings)
once per hook, from step 1, with `TARGET` unset. Set `EVENT`, `BLOCK`,
`COMMAND` and `TIMEOUT` as below before step 4. Both hooks sit in a block
without a `matcher` key (`BLOCK='{}'`); a personal entry in a block with
`"matcher": ""` is a different block and is kept.

`<HOME>` in a command is the absolute home directory that sync wrote (for
example `/home/hrmtz`), and `${HOME}` is literal text. The assignments expand
`<HOME>` from your `$HOME`; if sync ran with another HOME, write it out.

`code_review_suggest.sh`: event `UserPromptSubmit`, no `matcher` key, `timeout` 5,
command:

```text
test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "<HOME>/.claude/hooks/code_review_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-core hooks/code_review_suggest.sh
```

```bash
EVENT=UserPromptSubmit BLOCK='{}' TIMEOUT=5
COMMAND='test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '\''# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1'\'' "${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "'"$HOME"'/.claude/hooks/code_review_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-core hooks/code_review_suggest.sh'
```

`formation_suggest.sh`: event `UserPromptSubmit`, no `matcher` key, `timeout` 3,
command:

```text
test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "<HOME>/.claude/hooks/formation_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-formation hooks/formation_suggest.sh
```

```bash
EVENT=UserPromptSubmit BLOCK='{}' TIMEOUT=3
COMMAND='test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '\''# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1'\'' "${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash "'"$HOME"'/.claude/hooks/formation_suggest.sh"; exec "${HOME}/.local/bin/harness-hook" harness-formation hooks/formation_suggest.sh'
```

The removal script must print `equal to what sync wrote: 1`. A personal entry
with the same command but another `timeout` or a `statusMessage` is kept. If
the count is 0 or more than 1, nothing is changed: inspect the entries by
hand, or leave them. In the drift comparison (step 6), the
`[UserPromptSubmit]` count under `UNRESOLVED (unparsed command)` drops by one
and nothing else changes.

## Kimi (code_review_suggest.sh only)

Remove the entry by hand in an editor, then verify the whole file with the
comparison script below. The entry is this section of the block that
`install-kimi-hooks.sh` generated (with `$REPO` expanded to the canonical
checkout):

```text
[[hooks]]
event = 'UserPromptSubmit'
command = 'export HARNESS_CHASSIS=kimi; bash $REPO/plugins/harness-core/hooks/code_review_suggest.sh'
timeout = 5
```

1. Stop other writers: close every Kimi session on this host, and do not run
   `install-kimi-hooks.sh` until you are done.
2. Back up the file Kimi reads, with step 2 of the Claude procedure and
   `TARGET` set first. Go on only after `backup ok`:

   ```bash
   TARGET=${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml
   ```

3. In an editor, delete those four lines from `$FILE`. A TOML key belongs to
   the table above it, whatever comments sit between them, so look at the
   lines after the section up to the next `[[hooks]]` or `[table]`: if any
   key line is there (for example a `matcher` written below the end marker),
   it belongs to this entry. Stop, and restore with step 7 of the Claude
   procedure.
4. Verify. The script parses the backup and the edited file with `tomllib`
   (Python 3.11 or later). It requires that exactly one registration, equal
   to the one above in every key, disappeared, and that everything else
   (every other registration, in order, and every other key) is equal in
   value. It records the edited file's hash, so the restore in step 7 can
   check it:

   ```bash
   python3 -B - "$bk" "$REPO" <<'EOF'
   import hashlib, sys, tomllib
   bk, repo = sys.argv[1], sys.argv[2]
   path = open(f"{bk}/path").read().strip()
   data = open(path, "rb").read()
   open(f"{bk}/sha256.after", "w").write(hashlib.sha256(data).hexdigest() + "\n")
   before = tomllib.loads(open(f"{bk}/original", "rb").read().decode("utf-8"))
   after = tomllib.loads(data.decode("utf-8"))
   entry = {"event": "UserPromptSubmit", "timeout": 5,
            "command": f"export HARNESS_CHASSIS=kimi; bash {repo}/plugins/harness-core/hooks/code_review_suggest.sh"}
   hooks = before.get("hooks", [])
   found = [i for i, h in enumerate(hooks) if h == entry]
   print(f"registrations equal to the entry: before {len(found)}, after {after.get('hooks', []).count(entry)}")
   expected = dict(before, hooks=hooks[:found[0]] + hooks[found[0] + 1:]) if len(found) == 1 else None
   if expected is None or after != expected:
       sys.exit("not exactly that one registration removed; restore with step 7")
   print("ok: only that registration was removed")
   EOF
   ```

   If it does not print `ok`, restore with step 7 of the Claude procedure
   (same `$bk`).

## Codex

Codex runs the `hooks/hooks.json` of the cached generation of each enabled
plugin. Nothing in `~/.codex` is edited by hand, neither the cache nor the
trust state in `~/.codex/config.toml`. The entries leave when Codex uses the
generation built from the Stage 2 manifests. The launcher keeps the cached
copy while a plugin's manifest version is unchanged, so the Stage 2 pull
request must also bump the version in
`plugins/harness-core/.codex-plugin/plugin.json` and
`plugins/harness-formation/.codex-plugin/plugin.json`. The new generation is
then published by the normal Codex update in
[`codex_plugins.md#update`](codex_plugins.md#update), which is not part of
this runbook. Afterwards, start a new Codex thread and check `/hooks`:
neither hook is listed under UserPromptSubmit. Threads started earlier keep
their generation, and the hooks in it, until they end.

## Afterwards

The hook files stay in `~/.claude/hooks/` and in older Codex generations.
They still run through an entry you kept (a personal copy), in a session or
Codex thread started before the removal, and nowhere else. Note the host and date of each removal on
the Stage 2 issue, so that the two-week observation in the plan starts from
it.
