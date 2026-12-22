# Claude hook wiring drift observer

Issue #186 selects a nightly local cron observer (option A).

The checked state is host-local `~/.claude/settings.json`, so cloud CI cannot
observe it. A `SessionStart` warning would share the same wiring failure domain
as the hooks it checks and would add work to every session. The nightly process
is independent, cheap, and catches:

- `ORPHAN`: live-wired but absent from every plugin.
- `DORMANT`: plugin-wired but absent from live wiring.
- `DUPLICATE`: the same entry point is wired twice, for example once from this
  checkout and once from another clone. `sync_hooks_to_live.py` replaces the
  other clone's entry.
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

`scripts/sync_hooks_to_live.py` never removes the registration of a hook that a
manifest has dropped. It rewrites the registrations that the current manifests
declare, and keeps every other live command as external. That includes the
dispatcher command an earlier sync wrote for a hook that is no longer declared.
After such a change, the drift check counts the leftover under
`UNRESOLVED (unparsed command)` for its event (it cannot name a dispatcher of
an undeclared hook) until it is removed by hand. (A live command equal to a still-declared one is rewritten
from the manifest, so a personal copy of a declared hook does not keep its own
attributes; this procedure is only for hooks no manifest declares.)

Remove a dropped hook only after the manifest change is in the canonical
checkout and a sync has run. Otherwise the next sync writes the entry back.

1. Back up the settings first:

   ```bash
   bk=~/sanada_backup_persistent/hooks_manual_removal_$(date +%Y%m%d_%H%M%S)
   mkdir -p "$bk" && cp -p ~/.claude/settings.json "$bk/"
   ```

2. Find the entry by its triple: event, matcher, and the exact command
   string an earlier sync wrote (the runbook for each removal gives it).
   Compare the whole string, not a substring. A grep for the hook name also
   finds personal entries and other clones.
3. Remove only the entry that equals what sync wrote, attribute for attribute
   (`type`, `command`, `timeout`). Keep every entry with other attributes,
   such as another `timeout` or a `statusMessage`: that is a personal copy.
   If no entry or more than one entry equals it, stop and decide by hand.
   Drop a block whose `hooks` list becomes empty; keep the event key. The
   script below does exactly this and prints counts only:

   ```bash
   python3 - "$EVENT" "$MATCHER" "$COMMAND" "$TIMEOUT" <<'EOF'
   import json, os, sys, tempfile
   event, matcher, command, timeout = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
   path = os.path.realpath(os.path.expanduser("~/.claude/settings.json"))
   settings = json.load(open(path))
   wrote = {"type": "command", "command": command, "timeout": timeout}
   blocks = settings["hooks"][event]
   same = [(b, h) for b in blocks if (b.get("matcher") or "") == matcher
           for h in b["hooks"] if h.get("command") == command]
   exact = [(b, h) for b, h in same if h == wrote]
   print(f"entries with this triple: {len(same)}, equal to what sync wrote: {len(exact)}")
   if len(exact) != 1:
       sys.exit("not exactly one entry equals what sync wrote; nothing changed")
   block, hook = exact[0]
   block["hooks"].remove(hook)
   settings["hooks"][event] = [b for b in blocks if b["hooks"]]
   fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
   with os.fdopen(fd, "w") as f:
       json.dump(settings, f, indent=2)
   os.chmod(tmp, os.stat(path).st_mode & 0o777)
   os.replace(tmp, path)
   print(f"removed 1, kept {len(same) - 1} with other attributes")
   EOF
   ```

4. Validate the JSON:

   ```bash
   python3 -m json.tool ~/.claude/settings.json >/dev/null && echo valid
   ```

5. Run the drift check. The `UNRESOLVED (unparsed command)` count for the
   event must drop by exactly one, and no other line may appear or change.
   With no other leftover it reports `IN SYNC`:

   ```bash
   python3 scripts/check_hook_wiring_drift.py
   ```

6. On any doubt, such as an unexpected count, invalid JSON or a new drift
   line, put the backup back:

   ```bash
   cp -p "$bk/settings.json" ~/.claude/settings.json
   ```

Sync does not delete hook files either. A dropped hook's file stays in
`~/.claude/hooks/`, where nothing runs it. The removal of the two Stage 2
advisory hooks follows
[`hook_removal_stage2_runbook.md`](hook_removal_stage2_runbook.md).
