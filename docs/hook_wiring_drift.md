# Claude hook wiring drift observer

Issue #186 selects a nightly local cron observer (option A).

The checked state is host-local `~/.claude/settings.json`, so cloud CI cannot
observe it. A `SessionStart` warning would share the same wiring failure domain
as the hooks it checks and would add work to every session. The nightly process
is independent, cheap, and catches:

- `ORPHAN`: live-wired but absent from every plugin.
- `DORMANT`: plugin-wired but absent from live wiring.
- `DUPLICATE` flags extra registrations of the same entry point, for example
  one from this checkout and one from another clone. Sync preserves the
  other clone's entry. Review it before removing it by hand.
- `UNRESOLVED`: the command may reach a harness hook in a form the checker
  cannot follow, such as a wrapper argument, `~user` or `HOOK=<path> <wrapper>`.

It does not check whether the optional Go guard answers. For that, look for
`go_guard fallback` lines in `~/.claude/state/hook_logs/hooks.log`.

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
reinstalls. It also compares each plugin's root `hooks.json` and the size check
`bin/harness_hook_size_gate.py` of `harness-core`.

## Removing a hook from the live settings

`scripts/sync_hooks_to_live.py` backs up the live settings and hooks before
writing. It replaces registrations of managed scripts with the current
manifest entries, including all declared matchers. **A custom matcher, timeout
or status message on a managed script will be lost.** This changes the
ownership rule from [#496](https://github.com/hrmtz/claude-harness/issues/496).
Personal scripts, commands from separate clones and unrecognized wrappers
stay in their original blocks. Sync records each command it writes, paired
with the manifest script it belongs to (`{"text", "hook"}`), in
`~/.claude/state/harness-sync-deployed.json`, not in `settings.json`.
Claude Code validates that file, and other tools rewrite it. The record drops a live command only when that exact text is recorded, its
`hook` is still declared in the manifest this run reads, and the text is a
harness dispatcher (a `harness-hook` token, or the script path of a plain
`bin/` entrypoint). Current manifest commands, retired dispatchers, and
managed script paths are still owned without the record. A hook removed
from the manifest is not trusted via the record, so its live row stays and
the drift check can report it. A newer recorded form is then replaced
instead of appended
([#848](https://github.com/hrmtz/claude-harness/issues/848)). A missing,
unreadable, or corrupt record, including a bare list of strings, drops
nothing through the record. Pasting a user command that is not a harness
dispatcher into the record does not remove it. A suffix such as
` # personal` keeps a different text. Current manifest commands stay owned
even if the record was not published after `settings.json` was written.
Do not undo a hook change by running an older sync that does not understand
the file: that rerun appends,
and the hook runs twice. Restore the settings backup, and restore or delete
the record with it. The sync backup copies the record as
`harness-sync-deployed.json` when it is a regular file.

Sync also removes registrations of the three harness-core scripts retired in
[#648](https://github.com/hrmtz/claude-harness/pull/648) under any event.
These are `check_early_check_timer.sh`, `long_task_advisor.sh` and
`admission_reminder.sh`. Other undeclared scripts still require manual
review and removal after a backup. See the
[Stage 2 runbook](hook_removal_stage2_runbook.md) for the two scripts in
[#497](https://github.com/hrmtz/claude-harness/issues/497).
