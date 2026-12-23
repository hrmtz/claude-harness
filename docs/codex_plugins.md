# Codex native plugins

The repository marketplace is `.agents/plugins/marketplace.json`. It exposes:

- `harness-core`: lifecycle safety hooks, including Codex self-naming
- `harness-rails`: operational hooks and the versioning skill
- `harness-formation`: Formation worker skill, mailbox hooks and CLI
- `harness-magi-codex`: one-shot Magi plus bounded dual-Magi and ultramagi skills

## Install

From a clone of this repository:

```bash
codex plugin marketplace add /absolute/path/to/claude-harness
codex plugin add harness-core@claude-harness
bash /absolute/path/to/claude-harness/plugins/harness-core/bin/install-cache-safe-entrypoints --replace
codex plugin add harness-rails@claude-harness
codex plugin add harness-formation@claude-harness
codex plugin add harness-magi-codex@claude-harness
```

Codex discovers `hooks/hooks.json` and `skills/*/SKILL.md` from each enabled
plugin. Hook commands receive `PLUGIN_ROOT` plus the compatibility
`CLAUDE_PLUGIN_ROOT`, so the same hook files work in both CLIs.

The cache-safe entrypoint installer takes a persistent Sanada backup before
replacing a conflicting user-level command. The core plugin also runs a
non-replacing bootstrap as its first Codex `SessionStart` hook, but the explicit
install step above ensures the dispatcher and direct-launch guard exist before
the first plugin-backed session starts.

The launcher needs Python 3, `jq`, `flock` and `timeout` (or `gtimeout`).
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
still waits up to 30 seconds and the SessionStart hook keeps its own deadline.
Formation prints progress and exits 70 before creating a pane if preflight
times out. The saved snapshot can prepublish generations but cannot verify
which versions Codex selects. Both fresh checks must succeed.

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
cache. The legacy Magi installer also refuses to overwrite a foreign directory
or symlink at a managed skill path. Resolve that ownership conflict explicitly
instead of deleting the foreign entry through the harness installer.

## Update

The install steps register a local marketplace. The marketplace upgrade
command only handles Git-backed marketplaces. For an enabled local plugin
with a new manifest version, pull the registered checkout and let the
launcher publish the new generation alongside the old ones.

```bash
git pull --ff-only
CODEX_CACHE_SAFE_CHECK_ONLY=1 codex-cache-safe
```

Start a new Codex thread and re-review hooks whose definition hash changed.
If the manifest version is unchanged, the launcher preserves the cached copy.
Only reinstall with `codex plugin add` after all sessions using that cache
have stopped. Reinstallation can remove paths they still use.

### Recover a stale generation

If the launcher exits 70 with `did not converge`, compare `source` and `active`.
A temporary checkout can leave a newer directory in the shared cache. Codex
can keep selecting it after the checkout disappears. Editing `config.toml`
or refreshing the local inventory snapshot does not remove that directory.

1. Locate the registered checkout. In
   `${CODEX_HOME:-$HOME/.codex}/plugins/harness-local-inventory.json`, match the
   reported plugin ID to its `source_path`. A worker worktree may differ.
2. Run the two update commands above in the registered checkout. For #326,
   the replacement Magi generation is `0.3.1+codex.20261215164834`. This
   supersedes the abandoned `0.3.1+codex.20260913073531` without removing it.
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
