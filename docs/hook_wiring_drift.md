# Claude hook wiring drift observer

Issue #186 selects a nightly local cron observer (option A).

The checked state is host-local `~/.claude/settings.json`, so cloud CI cannot
observe it. A `SessionStart` warning would share the same wiring failure domain
as the hooks it checks and would add work to every session. The nightly process
is independent, cheap, and catches:

- `ORPHAN`: live-wired but absent from every plugin.
- `DORMANT`: plugin-wired but absent from live wiring.
- `DUPLICATE`: the same entry point is wired twice, for example once from this
  checkout and once from another clone. `sync_hooks_to_live.py` keeps both
  unless one is identical to an entry it writes; remove the other by hand
  (see below).
- `UNRESOLVED`: the command may reach a harness hook in a form the checker
  cannot follow, such as a wrapper argument, `~user` or `HOOK=<path> <wrapper>`.

Any of these exits 1. Input/checker failure exits 2. The cron wrapper logs
the full safe hook-name report locally and posts only a fixed summary to the
`claude-harness` Discord channel; it does not send hook commands or settings
content.

Install or refresh the idempotent crontab entry:

```bash
bash scripts/install_hook_wiring_drift_cron.sh
```

Run the live check directly:

```bash
python3 scripts/check_hook_wiring_drift.py
```

The same cron run also calls `scripts/check_agy_plugin_drift.py`, which compares
the hook files of `harness-core` and `harness-rails` with the copies that
`agy plugin install` made. It skips hosts without those copies and never
reinstalls. It does not compare `hooks.json`, because agy converts that file on
install, so reinstall after a change to hook events or matchers.

## Removing a hook from the live settings

`scripts/sync_hooks_to_live.py` treats a live entry as its own only when the
entry is identical, in every field, to an entry it writes now from the
manifests, in a block with the same attributes (the `matcher` key present
with the same value, or absent in both). It rewrites those entries and keeps every
other entry untouched ([#496](https://github.com/hrmtz/claude-harness/issues/496)).
A hook that a manifest no longer declares is therefore never removed by sync,
whatever the form of its entry. The drift check reports the leftover by form:

- A compound command, such as the dispatcher form
  `test … || exec bash …; exec … harness-hook …` that sync writes for every
  hook today, is counted under `UNRESOLVED (unparsed command)` for its event.
- A plain path entry, a `[bash|sh] <path>` or `"<path>"` command whose path
  is under `~/.claude/hooks/` or a harness plugin checkout (such as
  `"<repo>/plugins/harness-core/bin/install-cache-safe-entrypoints"`), is
  reported under `ORPHAN` by its hook name, once for all live entries of
  that hook.

Sync keeps a personal entry too: one that shares a declared path, and one
whose command equals a declared command but whose other fields differ (its
own `timeout` or `statusMessage`). If that leaves two entries for a declared
hook, the drift check reports `DUPLICATE`, and both stay until one is removed
by hand.

So the procedure below is a hand edit. **Never run sync, an installer or
`render_kimi_hooks.py` as part of it.** It removes one entry from one file.
Here that file is `~/.claude/settings.json`; the Stage 2 runbook gives the
Kimi variant.

1. **Stop other writers.** Close every session of the CLI on this host (for
   Claude Code, all of them: a session can write its settings). Make sure no
   sync, installer or other edit of the file runs until you are done. Run the
   steps from a plain terminal.

2. **Back up first**, into a new directory of its own. `TARGET` is the file
   the CLI reads (the Kimi runbook sets it to its own file). Go on only if the
   last line prints `backup ok`:

   ```bash
   TARGET=${TARGET:-$HOME/.claude/settings.json}
   FILE=$(python3 -B -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$TARGET")
   mkdir -p ~/sanada_backup_persistent \
     && bk=$(mktemp -d ~/sanada_backup_persistent/hook_removal_XXXXXX) \
     && cp -p "$FILE" "$bk/original" && cmp -s "$FILE" "$bk/original" \
     && printf '%s\n' "$FILE" > "$bk/path" \
     && python3 -B -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$bk/original" > "$bk/sha256" \
     && echo "backup ok: $bk"
   ```

   `sha256` is the file as backed up. Every later step refuses to write if
   the file no longer has it.

3. **Record the drift result before the edit:**

   ```bash
   { python3 -B "$REPO/scripts/check_hook_wiring_drift.py"; echo "exit $?"; } > "$bk/drift.before" 2>&1
   ```

4. **Remove the one entry.** Find it by its triple: event, the block's
   attributes, and the exact command string an earlier sync wrote (the
   runbook for each removal gives them). `BLOCK` is the block's attributes
   as JSON: `'{}'` for a block without a `matcher` key, `'{"matcher": "Bash"}'`
   for one with it. A missing `matcher` and `"matcher": ""` are different
   blocks, and only the exact one matches. Remove only the entry that equals what sync wrote, attribute
   for attribute (`type`, `command`, `timeout`). Keep every entry with other
   attributes, such as another `timeout` or a `statusMessage`: that is a
   personal copy. The script below does this:
   - it prints counts only;
   - it changes nothing unless exactly one entry equals what sync wrote;
   - it drops a block whose `hooks` list becomes empty, and keeps the event key;
   - it aborts if the file changed since the backup.

   ```bash
   python3 -B - "$bk" "$EVENT" "$BLOCK" "$COMMAND" "$TIMEOUT" <<'EOF'
   import hashlib, json, os, sys, tempfile
   bk, event, attrs, command, timeout = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4], int(sys.argv[5])
   path = open(f"{bk}/path").read().strip()
   recorded = open(f"{bk}/sha256").read().strip()
   def digest():
       return hashlib.sha256(open(path, "rb").read()).hexdigest()
   if digest() != recorded:
       sys.exit("the file changed since the backup; nothing changed")
   settings = json.loads(open(path, "rb").read())
   wrote = {"type": "command", "command": command, "timeout": timeout}
   blocks = settings["hooks"][event]
   same = [(b, h) for b in blocks if {k: v for k, v in b.items() if k != "hooks"} == attrs
           for h in b["hooks"] if h.get("command") == command]
   exact = [(b, h) for b, h in same if h == wrote]
   print(f"entries with this triple: {len(same)}, equal to what sync wrote: {len(exact)}")
   if len(exact) != 1:
       sys.exit("not exactly one entry equals what sync wrote; nothing changed")
   block, hook = exact[0]
   block["hooks"].remove(hook)
   settings["hooks"][event] = [b for b in blocks if b["hooks"]]
   data = (json.dumps(settings, indent=2) + "\n").encode()
   fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
   try:
       with os.fdopen(fd, "wb") as f:
           f.write(data)
       os.chmod(tmp, os.stat(path).st_mode & 0o777)
       if digest() != recorded:
           sys.exit("the file changed during the edit; nothing changed")
       os.replace(tmp, path)
   finally:
       if os.path.exists(tmp):
           os.unlink(tmp)
   open(f"{bk}/sha256.after", "w").write(hashlib.sha256(data).hexdigest() + "\n")
   print(f"removed 1, kept {len(same) - 1} with other attributes")
   EOF
   ```

5. **Validate the JSON:**

   ```bash
   python3 -B -m json.tool "$FILE" >/dev/null && echo valid
   ```

6. **Compare the drift result.** Do not require the check to pass. Require
   that the only change is the removed entry:

   ```bash
   { python3 -B "$REPO/scripts/check_hook_wiring_drift.py"; echo "exit $?"; } > "$bk/drift.after" 2>&1
   diff "$bk/drift.before" "$bk/drift.after"
   ```

   For a compound command, the line `[<event>] N` under
   `UNRESOLVED (unparsed command)` becomes `N-1`; if N was 1, the section
   disappears. For a plain path entry, the `live-wired` count drops by one;
   the hook's `ORPHAN` line disappears only if no other live entry of that
   hook remains (a personal copy you kept keeps it). If nothing else was
   reported, the result becomes `IN SYNC` with `exit 0`.
   Any other difference means something else changed: restore. A personal
   copy you kept still counts, and still runs the hook. So does every session
   started before the edit, until it is restarted.

7. **Restore on any doubt**, such as an unexpected count, invalid JSON or an
   unexpected drift difference. The restore refuses if the file changed
   after the edit (or, if no edit was made, after the backup); it checks
   again right before it renames the copy into place. In that case
   someone else wrote it: compare by hand.

   ```bash
   python3 -B - "$bk" <<'EOF'
   import hashlib, os, shutil, sys, tempfile
   bk = sys.argv[1]
   path = open(f"{bk}/path").read().strip()
   expected = open(f"{bk}/sha256.after" if os.path.exists(f"{bk}/sha256.after") else f"{bk}/sha256").read().strip()
   def unchanged():
       return hashlib.sha256(open(path, "rb").read()).hexdigest() == expected
   if not unchanged():
       sys.exit("the file changed after the edit; not restored, compare by hand")
   fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
   os.close(fd)
   try:
       shutil.copy2(f"{bk}/original", tmp)
       if not unchanged():
           sys.exit("the file changed during the restore; not restored, compare by hand")
       os.replace(tmp, path)
   finally:
       if os.path.exists(tmp):
           os.unlink(tmp)
   print("restored")
   EOF
   ```

Sync does not delete hook files either. A dropped hook's file stays in
`~/.claude/hooks/`. It still runs through any live entry left for it (such
as a personal copy you kept) and in sessions started before the removal;
nothing else runs it. The removal of
the two Stage 2 advisory hooks follows
[`hook_removal_stage2_runbook.md`](hook_removal_stage2_runbook.md).
