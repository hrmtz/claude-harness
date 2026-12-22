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
  other clone's entry, because it removes only its retirement list; remove it
  by hand.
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
command. It removes a live registration only when that triple exactly matches
an entry of `RETIRED`, a list written into the script, and no manifest
declares it any more. Today the list holds the two hooks stage 2 of
`docs/designs/harness_lightening_plan.md` unregisters (`code_review_suggest.sh`
and `formation_suggest.sh`). Nothing else is ever removed, whatever the
deployment record or the manifests say: a stale or edited form of a harness
command, a hook a manifest no longer declares, and another clone's entry stay,
and drift reports them for removal by hand.

A declared registration is written from its manifest block. If it is already
live, it must be live as often as declared; any other live count stops the
sync. Sync also stops, before anything is written, when a harness plugin's
hooks directory or `hooks.json` is missing or unreadable, when a manifest
declares no hooks, or when the settings file or the deployment record
(`~/.claude/harness-hooks-deployed.json`) cannot be read or has the wrong
shape. `harness-core`, `harness-formation`, `harness-magi-codex` and
`harness-rails` must always declare hooks.

Both modes print every changed registration: `+` added, `-` removed, and
`= external` kept. An external command is masked whole, except that a known
shell or interpreter (`bash`, `sh`, `python3` and a few others) is named; its
arguments are always masked. Read this list before a live deploy.

Every write stays under `$HOME`: the real path of the settings, the record,
`~/.claude/hooks/` and `~/sanada_backup_persistent/` is checked before the
first write, and a link that leads elsewhere stops the sync. Each file is
written to a temporary file in its own directory and renamed into place, so a
hook file hard-linked or linked to another file is replaced, never written
through. The settings and the record are replaced together: copies of both
current files are staged first, and if a step fails they are renamed back.
The settings are read again just before the replace, so a change made while
sync runs is kept. No temporary file is left on any path. Sync creates
`~/.claude/hooks/` when a new install lacks it.

Save the hook wiring before a deploy, and restore to roll back:

```bash
python3 scripts/lib/hook_wiring_state.py save ~/sanada_backup_persistent/hook_wiring_<ts>
python3 scripts/lib/hook_wiring_state.py restore ~/sanada_backup_persistent/hook_wiring_<ts>
python3 scripts/lib/hook_wiring_state.py verify ~/sanada_backup_persistent/hook_wiring_<ts>
```

The saved state holds the Claude settings, `~/.claude/hooks/`, the deployment
record (or its absence), the Kimi and Codex `config.toml`, the Grok
`harness.json`, the Codex plugin directory and the agy plugin copies; `verify`
compares all of it. `restore` writes back only `settings.json` and the
deployment record, wholesale, and removes the record if it was absent at save
time. It never touches `~/.claude/hooks/` or another CLI's configuration; a
hook file changed since the save stays as it is (`verify` reports it).
Restore first checks the saved state: every item listed with an allowed kind
(the settings a file, the record a file or absent), each saved file unchanged
since the save (`state.json` holds SHA-256 digests and permission bits), and
the settings and record well formed. `save` refuses a settings file or record
that is a directory. Restore saves the two files it replaces, then writes; if
a step fails, it puts them back. Each sync backup under `hooks_sync_<ts>` has
the same format and holds the Claude items only.
