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

`scripts/sync_hooks_to_live.py` never removes or alters a live entry that is
not identical to an entry it writes now: identical in every field, in a block
with the same attributes (the `matcher` key present with the same value, or
absent in both) ([#496](https://github.com/hrmtz/claude-harness/issues/496)).
So the entry of a hook that a manifest no longer declares stays, and so do
personal copies, entries for other clones and hand-written forms. The drift
check reports the leftovers, kept copies and duplicates it can identify; it
does not compare every entry, so some kept entries are not reported.

Removing a retired hook from the live settings is a separate step:
`scripts/retire_live_hook.py remove` backs the file up and removes exactly the
entry an earlier sync wrote, every attribute included, and `reinsert` puts it
back. [`hook_removal_stage2_runbook.md`](hook_removal_stage2_runbook.md) is
the procedure for each CLI, written for the two hooks of Stage 2
([#497](https://github.com/hrmtz/claude-harness/issues/497)).
