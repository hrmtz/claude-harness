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
   after changing user-scope servers. It refuses a missing or malformed object
   and requires an existing destination file.
4. Check `formation claude-account list`. The login column indicates only that
   `.credentials.json` exists. Formation never reads it or verifies a subscription.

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
unknown label, missing directory, missing login marker or `--account` on
another CLI exits 2. Named accounts appear in the registry's `account` field
and in `formation status` as `[claude@acct-a]`. Only new launches read changes.

`formation pick-reviewer` prints a provider per line and gives the spawn
arguments for a labelled Claude pick on stderr. For example, use
`--cli claude --account acct-b` for `claude@acct-b`. An author specified as
`--author claude@acct-a` excludes every Anthropic reviewer.
