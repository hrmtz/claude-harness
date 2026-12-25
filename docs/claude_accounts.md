# Fixed Claude accounts in Formation

Use separate Claude logins for orchestration and workers on the same host.
Both logins share the same projects, including transcripts and memory. Only
use this setup when both accounts may access that material.

## Set up the second login

Start with a configured `~/.claude`. To keep the default login visible to
`capacity-oracle` for orchestrator admission, include it in the accounts
list. For a first setup, create `~/.config/harness/claude_accounts.json`
with the following content, replacing `/home/USER` with your absolute home
directory. If the file exists, preserve its other accounts and assignments.

```json
{
  "accounts": [{"label": "acct-a", "config_dir": "/home/USER/.claude"}],
  "roles": {"orchestrator": "acct-a"}
}
```

The owner then runs these steps.

1. Run `formation claude-account init acct-b "$HOME/.claude-acct-b" --role worker`.
   This creates a private directory (0700) and registers its absolute path.
   Omit `--role worker` to leave assignments unchanged while setting up the login.
2. Run `CLAUDE_CONFIG_DIR="$HOME/.claude-acct-b" claude`, sign in with
   `/login` using the second subscription, then exit Claude.
3. Run `formation claude-account sync-mcp acct-b` with the second login idle.
   This replaces only the user-scope `mcpServers` object in the second
   directory's `.claude.json`. Other target fields stay intact, including
   project settings and account data. The command prints no values. Repeat it
   after changing user-scope servers. A missing `mcpServers` key syncs as an
   empty object; a key that is not an object is refused. It requires an
   existing destination file.
4. Check `formation claude-account list`. The login column is `yes` when
   `.credentials.json` is a regular file and not a symlink. When that file is
   absent, it is also `yes` when `.claude.json` is a regular file, not a
   symlink, and its `oauthAccount` value is a non-empty object. Formation does
   not read `.credentials.json`, does not print tokens, and does not verify a
   subscription. Malformed JSON counts as not logged in. When roles are set
   and no assigned account is logged in, `list` prints one line on stderr:
   every launch through the harness will be refused on this host.

`init` links entries from `~/.claude`, including `projects/`, `settings.json`,
`plugins/`, `hooks/`, `CLAUDE.md` and skills. Login files, policy and remote
settings, backups, daemons, shell state, sessions and usage caches stay local.
Repeat `init` to link newly added entries. It refuses overlapping directories
and conflicting files. It never logs in for you.

## Assign roles

After setup, the file contains both logins. Use absolute paths in place
of the example paths and labels matching `[a-z0-9-]{1,32}`.

```json
{
  "accounts": [
    {"label": "acct-a", "config_dir": "/home/USER/.claude"},
    {"label": "acct-b", "config_dir": "/home/USER/.claude-acct-b"}
  ],
  "roles": {"orchestrator": "acct-a", "worker": "acct-b"}
}
```

```bash
formation spawn --cli claude --orchestrator plan.md lead
formation spawn --cli claude work.md builder
formation spawn --cli claude --account acct-a review.md reviewer
formation status
```

The example launches the lead on `acct-a`, the builder on `acct-b` and the
reviewer on `acct-a`. An explicit account wins even when a role or model is
given. Without an explicit model, `--orchestrator` still asks
`capacity-oracle orchestrator-model` about the bare `claude` provider
(`acct-a` here), even when the launch explicitly selects another account.
An admission refusal never reroutes the launch.

Formation sets `CLAUDE_CONFIG_DIR` in the pane command for an alternate directory
and clears it for the default directory or an unassigned role. With no config
file and no explicit account, the launch is unchanged. A bad configuration,
unknown label, missing directory, account that is not logged in, or
`--account` on another CLI exits 2. Named accounts appear in the registry's `account` field
and in `formation status` as `[claude@acct-a]`.

For local workers, `[claude@acct-b?]` means the running Claude process uses a
different configuration directory from the one currently mapped to `acct-b`.
This can happen after restarting Claude inside the pane. An unset
`CLAUDE_CONFIG_DIR` selects `~/.claude`. If Formation cannot identify the
process or read its environment, it leaves the label unchanged. The check
does not verify the login, change the registry or query remote workers.

`formation pick-reviewer` prints a provider per line and gives the spawn
arguments for a labelled Claude pick on stderr. For example, use
`--cli claude --account acct-b` for `claude@acct-b`. An author specified as
`--author claude@acct-a` excludes every Anthropic reviewer.

## Use the same layout on every host

When Formation runs workers on more than one host (for example with
`formation spawn --host`), give every host the same layout so a label means
the same login everywhere.

| Item | Every host |
|---|---|
| Worker login | the default directory `~/.claude`, assigned the `worker` role |
| Orchestrator login | `~/.claude-<label>`, created with `formation claude-account init <label> "$HOME/.claude-<label>" --role orchestrator` |
| Accounts file | `~/.config/harness/claude_accounts.json` with the same labels and roles; only the home path differs |
| Shared entries | linked from `~/.claude` by `init` (`projects/`, `settings.json`, `plugins/`, `hooks/`, `CLAUDE.md`, skills) |

`init --role orchestrator` changes only the orchestrator role. Set
`roles.worker` to the label of the default directory yourself, whether the key
is missing or names another label. Then check both rows with
`formation claude-account list`.

With `formation spawn --host mac-worker --cli claude --account acct-b work.md builder`,
host 1 sends the label to host 2. The remote helper runs Python 3 and
`../lib/claude_accounts.py` from its installation to check the account on
host 2 before opening the pane. The launcher sets `CLAUDE_CONFIG_DIR` after
login startup, or clears it for the default directory. An unknown label or
an account that is not logged in on host 2 exits 2. Only the label appears in the registry
and `formation status`.

Without `--account`, remote launches keep the login shell's environment.
Neither host's role settings apply. Check both the tmux server environment
and the login shell's startup files if the worker uses an unexpected directory.

On a host where people start Claude by hand, the shell's default decides
which login those sessions use. Exporting `CLAUDE_CONFIG_DIR` to the
orchestrator directory sends hand-started sessions there. Keep a command for
the other login, such as `alias claude-worker='env -u CLAUDE_CONFIG_DIR claude'`.
Do not export the variable to another directory on a host that receives remote
workers.

### Copying a login to another host

`formation claude-account init` never logs in. Formation never reads
`.credentials.json`. `list` and launches treat an account as logged in when
that file is a regular file and not a symlink, or when it is absent and
`.claude.json` is a regular file, not a symlink, whose `oauthAccount` value
is a non-empty object. A malformed `.claude.json` counts as not logged in.
A launch refuses a `.claude.json` symlink before that check.
`sync-mcp` reads both `.claude.json` files and rewrites the target, changing only its `mcpServers` object.
The owner either signs in with `/login` on each host or, if they allow it,
copies the login.

The following was observed with Claude Code 2.1. Formation does not call
`claude` or the Keychain to check it. On Linux, and on macOS over SSH,
Claude Code stores the login in `.credentials.json`. On a Mac with a GUI
session it keeps the login in the Keychain and records `oauthAccount` in
`.claude.json` without writing `.credentials.json`. Formation accepts that
object, so `list` shows `yes` and a launch can proceed. An account with
neither marker is not logged in.

- Copying an account's `.credentials.json` and the `oauthAccount` object of
  the matching `.claude.json` from a host where that login works was enough
  for `CLAUDE_CONFIG_DIR=<dir> claude auth status` to report `"loggedIn": true`.
  Copy without printing either file, keep the credentials file at mode 0600,
  and back up the target first.
- The copy shares one refresh token across hosts. If one host refreshes it,
  the others may be signed out. Sign in again on the host that lost its login.

`formation claude-account sync-mcp <label>` reads the user-scope `mcpServers`
object from the default `~/.claude.json` and needs an existing `.claude.json`
in the target directory, which `init` does not create. If the default file has
no `mcpServers` key, the target gets an empty object. If the key is present but
not an object, the command refuses and changes nothing.
