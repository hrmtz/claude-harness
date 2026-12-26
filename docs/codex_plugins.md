# Codex native plugins

The repository marketplace is `.agents/plugins/marketplace.json`. It exposes:

- `harness-core`: lifecycle safety hooks, including Codex self-naming
- `harness-rails`: operational hooks and the versioning skill
- `harness-formation`: Formation worker skill, mailbox hooks and CLI
- `harness-magi-codex`: one-shot Magi plus bounded dual-Magi and ultramagi skills

## Install

For a new, unused profile, start with a clean checkout of the reviewed
commit. Register the local plugins before capturing their inventory.
For an existing shared installation, follow [Update](#update).

```bash
codex plugin marketplace add /absolute/path/to/claude-harness
codex plugin add harness-core@claude-harness
codex plugin add harness-rails@claude-harness
codex plugin add harness-formation@claude-harness
codex plugin add harness-magi-codex@claude-harness
bash /absolute/path/to/claude-harness/plugins/harness-core/bin/install-cache-safe-entrypoints --replace
```

Codex discovers `hooks/hooks.json` and `skills/*/SKILL.md` from each enabled
plugin. Hook commands receive `PLUGIN_ROOT` plus the compatibility
`CLAUDE_PLUGIN_ROOT`, so the same hook files work in both CLIs.

The cache-safe entrypoint installer takes a persistent Sanada backup before
replacing a conflicting user-level command. The core plugin also runs a
non-replacing bootstrap as its first Codex `SessionStart` hook, but the explicit
install step above ensures the dispatcher and direct-launch guard exist before
the first plugin-backed session starts. Each upstream Codex update resets
`~/.local/bin/codex` to the standalone binary. `codex update` run through the
wrapper puts the link back itself by running the installer with `--replace`,
prints one line, and keeps the updater's exit code. For an update started
another way, the bootstrap re-points that one link to `codex-cache-safe`, after
a backup in `~/sanada_backup_persistent/codex_link_<time>/`. It reports any
other file or link there with the installer command to run, and leaves it in
place unless you pass `--replace`.

The installer needs `jq`. The launcher needs Python 3 and `timeout` (or
`gtimeout`). Publishing also needs Git and an atomic no-replace rename.
The launcher uses `renamex_np` on macOS and requires a libc with `renameat2`
on Linux. Publication fails if the system cannot perform this operation.
It discovers configured marketplaces with `codex plugin marketplace list --json`
and queries each by name, excluding `openai-curated` and `openai-curated-remote`.
This avoids waiting for the remote catalog on startup. An explicit
`codex plugin list --json` still requests the global catalog.

Each inventory pass (read, then verification) allows 30 seconds total for
discovery and all scoped queries, with two more seconds to terminate a stuck
process. For a slow local marketplace, set `CODEX_CACHE_SAFE_TIMEOUT_SECONDS`
to an integer from 1 to 3600 before launching Codex or Formation. For example,
`CODEX_CACHE_SAFE_TIMEOUT_SECONDS=120 formation spawn --cli codex brief.md worker`
applies the same budget to preflight and worker startup. The generation lock
waits up to 30 seconds and the SessionStart hook keeps its own deadline.
Both fresh checks must succeed. The probes use a disposable `CODEX_HOME`
with a link to the user config and empty directories for the installed
version names. Git marketplace discovery also needs the manifests under
`.tmp/marketplaces`. The probes copy only regular `.agents/plugins/marketplace.json`
and `.claude-plugin/marketplace.json` files there. A registered marketplace
with no usable manifest still blocks launch.

Both direct launches and Formation check the saved local inventory and
the selected versions. A missing generation, different tree or failed
probe exits 70 before the session starts. Formation prints the reason and
creates no pane. Neither preflight writes the snapshot or installs a plugin.
SessionStart can seed a new profile. Successful explicit `codex plugin add`,
`codex plugin remove` and `codex plugin marketplace remove` commands through
the launcher refresh the snapshot under the generation lock. If the plugin
selection changes outside the launcher, refresh it with the installer above.

At launch the source comparison includes Git-tracked files and non-ignored
additions. The dispatcher can write ignored `__pycache__` files into the
checkout without blocking the next launch. Without a Git file list the
launcher checks the entire source. It always checks the entire cache
generation, including ignored files, and any existing digest record.

Formation's CLI still needs a PATH entry:

```bash
ln -s /absolute/path/to/claude-harness/plugins/harness-formation/bin/formation ~/.local/bin/formation
```

Plugin hooks run only when Codex's `hooks` feature is on. Check it on every
install, not only when migrating:

```bash
codex features list | grep -E '^hooks[[:space:]]'   # expect: true
codex features enable hooks                          # only if it shows false
```

If `hooks` is not listed, this Codex build has no hook support: upgrade Codex
before relying on the harness guards.

Restart Codex, open `/hooks`, review the plugin sources, and trust the hook
definitions. The app can enable or disable each installed plugin individually.

## Migrate from the legacy installers

The inline installers `install-codex-hooks.sh` and
`plugins/harness-magi-codex/install-codex-skills.sh` are retired. On a machine
that ran them, install the native plugins first, including the `hooks`
feature check above (the old installer used to enable it).

Open `/hooks` in a new Codex session and trust the plugin hook definitions.
Then remove only the old inline hooks (the marker-bounded block, and the
unmarked tables an older installer wrote) to prevent double execution:

```bash
bash /absolute/path/to/claude-harness/uninstall-codex-hooks.sh
bash /absolute/path/to/claude-harness/plugins/harness-magi-codex/uninstall-codex-skills.sh
```

An unmarked hook is removed only when its whole command and its event/matcher
match a registration the old installer wrote; a hook that merely calls a
harness script is left in place and printed for you to check. Finding unmarked
hooks needs Python 3.11+ (`tomllib`); on an older Python the uninstaller still
removes the marked block, and refuses if harness hooks may sit outside it. The hook
uninstaller takes a Sanada backup and preserves third-party hooks,
`[hooks.state]`, profiles, and all non-harness config. It refuses ambiguous or
duplicate managed markers. The Magi command removes only legacy skill links or
copies carrying its ownership marker; native plugin skills remain in the plugin
cache. It leaves a foreign directory or symlink at a managed skill path in
place and exits 1. Resolve that ownership conflict yourself.

## Close Codex

To close Codex (for example while its quota is spent), write one ISO-8601
timestamp with an offset to `~/.formation/codex-closed-until`, such as
`2026-12-27T07:16:00+09:00`. Until then `codex-cache-safe` refuses every start
that would contact the model, with one line naming the time, and exits 75.
That covers `formation spawn --cli codex`, `codex exec` and the dual-magi
fan-out. `--version`, `-V`, `--help`, `help` and `login status` still work.
After the time passes the file has no effect. A file that cannot be parsed
refuses every model start and names the file. There is no override flag: to
reopen early, remove the file. The deploy trust probe is a Codex worker, so it
can run only after reopening.

## Update

**Publishing a new generation can invalidate guards in running threads.**
Follow the [per-host deployment runbook](runbooks/codex-deploy.md) for the
first checkout move and every shared-host update. Ship #601 together with
the startup gate and deployment tool. A blocked worker must stop and report
to its parent. The deploy owner is fm-orch on yoichi.
The lock serializes cooperating launchers for one host user.
It cannot pause active tools, prevent a manual checkout move, or approve
hooks. The Stage 2 deployment hold remains in effect.

### Low-level publication on a clean source

The shared-host deployer stages from a named Git archive and retains
ignored bytecode in the checkout. The standalone publisher below is for
an already clean source. Its stricter source check includes ignored files.
The deploy owner must first close admission across fleets, pause work and
verify the reviewed commit and plugin versions. Use the registered source
in `$CODEX_HOME/plugins/harness-local-inventory.json` (default home
`~/.codex`). The source plugin must match its committed Git archive,
including executable bits, with no local edits, extra files or test residue.
Publication checks even ignored files such as hook bytecode and `.DS_Store`.
While admission is closed, inspect the registered plugin directory and
move any such artifacts outside it before publishing. Keep test worktrees
separate. Give changed bundles fresh versions.

During an authorized deployment, hold the lock across the checkout move
and all publications. The following shows the publication of one missing
generation when the checkout already matches. Set `REVIEWED_COMMIT` to
the full reviewed Git commit ID and use the same `CODEX_HOME` as the workers.

```bash
codex-cache-safe --with-deploy-lock codex-cache-safe --publish \
  harness-core@claude-harness "${REVIEWED_COMMIT:?full reviewed commit ID required}"
CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe
```

`--with-deploy-lock COMMAND [ARG ...]` holds an exclusive file lock on
`~/.local/state/harness/codex-deploy.lock`. It records the owner's UID,
PID and acquisition time. A deployment shell can run several `--publish`
commands as its direct children. A leftover file grants no authority.
`--publish` verifies the inherited lock, extracts a fresh `git archive`,
checks its paths and contents, and renames the staged tree exclusively.
Existing generations are never replaced, even if identical.

Compare the printed SHA-256 across hosts for each marketplace, plugin and
version. The host ledger under
`~/.local/state/harness/codex-generations/<marketplace>/<plugin>/<version>.sha256`
covers relative paths, entry types, executable bits and file bytes. The
publisher installs each complete record with an exclusive rename. Legacy
copies without a record still undergo the launch comparison above. Any
digest conflict requires a fresh version.

Release the lock while keeping admission closed. Require the read-only
check above, review the verified hooks and prove the guard in every
surviving or new thread before reopening. If validation fails, stay
paused and use a verified previous environment or an approved forward
repair. Moving the checkout back alone leaves the newer cache selectable.
Never use native `codex plugin add` to repair a shared installation.

### Recover a stale generation

If the launcher exits 70 with `did not converge`, compare `source` and `active`.
A temporary checkout can leave a newer directory in the shared cache. Codex
can keep selecting it after the checkout disappears. Editing `config.toml`
or refreshing the local inventory snapshot does not remove that directory.

1. Locate the registered checkout. In
   `${CODEX_HOME:-$HOME/.codex}/plugins/harness-local-inventory.json`, match the
   reported plugin ID to its `source_path`. A worker worktree may differ.
2. Have the deploy owner follow [Update](#update).
3. Retry the original launch only after the check exits zero. If the source
   still lags, ask the plugin maintainer for a reviewed generation with a
   fresh `+codex.YYYYMMDDhhmmss` suffix later than the cached one for that
   version. Keep older directories intact. Do not reuse an abandoned version
   for different source contents or bypass the launcher.

## Disable or uninstall

Use the Codex app plugin toggle for a temporary disable. To uninstall from the
CLI:

```bash
codex plugin remove harness-core@claude-harness
codex plugin remove harness-rails@claude-harness
codex plugin remove harness-formation@claude-harness
codex plugin remove harness-magi-codex@claude-harness
codex plugin marketplace remove claude-harness
```

Removing a plugin does not delete Formation mailbox state or project review
artifacts.
