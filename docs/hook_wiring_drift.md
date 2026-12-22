# Claude hook wiring drift observer

Issue #186 selects a nightly local cron observer (option A).

The checked state is host-local `~/.claude/settings.json`, so cloud CI cannot
observe it. A `SessionStart` warning would share the same wiring failure domain
as the hooks it checks and would add work to every session. The nightly process
is independent, cheap, and catches:

- `ORPHAN`: live-wired but absent from every plugin.
- `DORMANT`: a declared registration (event, matcher and expanded command,
  with its count) is not live. A missing matcher, a changed argument or a
  same-named file in another directory counts.
- `UNDECLARED`: a live command runs a harness hook but no manifest declares
  that exact registration.
- `DUPLICATE`: the same entry point is wired more often than declared, for
  example once from this checkout and once from another clone. Sync keeps the
  other clone's entry, because no manifest or record proves it is ours; remove
  it by hand.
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

## Deploy, record and restore

`sync_hooks_to_live.py` identifies a registration by event, matcher and exact
command. It removes a live registration only when the deployment record
(`~/.claude/harness-hooks-deployed.json`, written by each sync) declares that
triple, and no more copies than that count. Only while no record exists do the
manifests of `--previous REV` take its place; once a record exists it always
wins and `--previous` is ignored. The current manifests prove nothing about
what is already live: a personal registration identical to a newly declared
one is kept, and drift then reports the duplicate. When more copies of a
triple are live than the record owns, only copies identical to what the
manifest writes are removed; if that cannot be told (the hook is no longer
declared), all copies stay and drift reports them. Doubt keeps a
registration; it never removes one. Everything else, including stale or edited forms
of harness commands, is kept as external. Without a record and without
`--previous`, sync refuses and writes nothing while any live registration
looks like a harness hook; a host without harness wiring deploys as a new
install. A record, settings file or `--previous` manifest that cannot be read
or does not have the expected shape stops the sync before anything is written.
Before the first sync that writes a record, pass the revision that
was deployed last:

```bash
python3 scripts/sync_hooks_to_live.py --dry-run --previous <rev>
```

Both modes print every changed registration: `+` added, `-` removed, and
`= external` kept. An external command is masked whole, except that a known
shell or interpreter (`bash`, `sh`, `python3` and a few others) is named; its
arguments are always masked. Read this list before a live deploy.

Sync writes the hooks, the settings and the record as one step. It reads the
settings again just before replacing them, so a change made while it runs is
kept. The new settings, the new record and copies of both current files are
written to temporary files in the same directories first; each replace is a
rename, and the result is read back. If any step fails, the copies are renamed
back, the hooks are restored from the backup, no temporary file is left, and
sync exits 2. It creates `~/.claude/hooks/` when a new install lacks it, and
writes nothing outside the target home.

Save every CLI's hook wiring before a deploy, and restore it to roll back:

```bash
python3 scripts/lib/hook_wiring_state.py save ~/sanada_backup_persistent/hook_wiring_<ts>
python3 scripts/lib/hook_wiring_state.py restore ~/sanada_backup_persistent/hook_wiring_<ts>
python3 scripts/lib/hook_wiring_state.py verify ~/sanada_backup_persistent/hook_wiring_<ts>
```

The saved state holds the Claude settings, `~/.claude/hooks/`, the deployment
record (or its absence), the Kimi and Codex `config.toml`, the Grok
`harness.json`, the Codex plugin directory and the agy plugin copies. Restore
first checks that the saved state is complete: every item listed, each saved
file and each file of a saved directory unchanged since the save (`state.json`
holds their SHA-256 and permission bits), and the settings, Grok file and
record well formed. `verify`
runs the same check, and both exit 2 on any gap. Restore then saves the state
it replaces, then removes items that were absent at save
time. If any step fails, it puts the replaced state back. After restoring a
state without a record, the next sync needs `--previous` again. Stop Codex sessions before a restore, because it replaces the plugin
cache they read. Each sync backup under `hooks_sync_<ts>` has the same format
and holds the Claude items only.
