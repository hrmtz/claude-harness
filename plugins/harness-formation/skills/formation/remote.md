# formation — cross-host workers and remote intervention

Read with [SKILL.md](SKILL.md). Host 1 owns the registry and mailbox; these
sections cover `formation spawn --host`, `formation remote-register`,
`formation remote-ingest`, `formation remote-close`, `formation remote-check`,
`formation wake` and `formation peek`.

### Spawn a worker on host 2

From a named parent pane on host 1, run
`formation spawn --host <label> [--cli claude|codex|kimi|grok|agy] [--account <label>] <briefing.md> <id>`.

For Codex, host 1 keeps both the briefing and the bootstrap until the
[worker's hook check](recovery.md#codex-hook-check-528) passes. Host 2
opens a pane without a briefing copy. Its Codex thread must show the
specific guard denial and a successful nonce echo in one completed turn.
Host 2 verifies that the pane's Codex process has that rollout open, then
checks the binding and evidence again before creating the copy and queuing
the bootstrap. Keep the original file unchanged until delivery.

On failure the pane stays open and the original parent on host 1 receives
one `[APPROVAL]` per attempt. Review `/hooks` in the named pane on host 2.
From the spawning parent pane on host 1, run `formation gate <id>` to
request a fresh pair on that same thread. If delivery is unconfirmed,
inspect the queue and worker before taking further action. **Do not resend.**
An interrupted handoff disables automatic and manual retries for that spawn.

Host 1 owns the registry and mailbox. The parent needs a verified locked or
legacy pane identity and the canonical mailbox, request and review stores.
The id is required, starts with a letter or digit and contains at most 64 ASCII letters,
digits, hyphens or underscores. Closed ids stay reserved.

Both remote spawn and manual registration refuse an id with an open ASK,
an open review in any role (requester, manager or reviewer), a live mailbox
relay (starting or ready), or children in the local or active remote registry.
Resolve the old work first. Keep the mailbox at `$FORMATION_HOME/mailbox/log.jsonl`,
requests at `$FORMATION_HOME/requests/events.jsonl` and reviews at
`$FORMATION_HOME/reviews/events.jsonl`. Overriding these stores with other
paths gives exit 8. Registration and the final spawn check allow up to ten
seconds per lock wait and 30 seconds of lock waits in total. SSH time is separate.

#### Prepare host 2

Follow the [macOS setup and owner checklist](../../docs/remote-macos.md)
before the first spawn. Host 1 needs non-interactive SSH to run the helper
on host 2. Give the return path a separate SSH alias and a dedicated key
restricted on host 1 to `formation remote-ingest`. Use that alias for
`back`. Test the two scripts with `/bin/bash tests/test_remote_portable.sh`
from the Formation plugin directory. It uses a private tmux server and fake SSH.

On host 1, put one entry per label in
`$FORMATION_HOME/formation/remote_hosts.json`. Replace the
placeholders with SSH destinations and absolute paths. Keep secrets out of
this file.

```json
{
  "<label>": {
    "ssh": "<destination for host 2>",
    "back": "<destination for host 1>",
    "helper": "/absolute/path/to/formation-remote-pane.sh",
    "client": "/absolute/path/to/formation-remote.sh",
    "tmux": "/absolute/path/to/tmux",
    "ingest": "/absolute/path/to/formation",
    "cwd": "/absolute/path/to/work",
    "clis": ["claude", "codex", "kimi", "grok", "agy"]
  }
}
```

`clis` lists the CLIs this host may run. Without it only `claude` and `codex`
are allowed. A CLI missing from the list is refused with exit 2 before any SSH.
`remote-close` ignores the list.

`ingest` is host 1's executable. The other paths are on host 2. Only `cwd`
and `clis` are optional. Labels match `[a-z0-9][a-z0-9-]{0,62}`. SSH destinations start
with an ASCII letter or digit and can also contain `._@-` (253 characters
maximum). Paths start with `/` and use ASCII letters, digits and `._/@+-`
(1024 characters maximum).

On host 2, place both scripts from `bin/` at the configured paths and make
the client executable. Use Bash 3.2 or later, stock Perl and tmux >= 3.2 at
an absolute path. Start the tmux server from a GUI session so the CLI can
access its login credentials. Log in to the CLI, pre-trust the working
directory and verify the CLI is on the login shell's PATH before spawning.
The launcher uses `/bin/zsh -l`, falling back to `/bin/bash -l`. It keeps the
login PATH and resets zsh options before running the CLI so arguments such
as `--model '=sh'` reach the CLI literally.

For remote Codex, update **both** ends to the reviewed
[#611](https://github.com/hrmtz/claude-harness/issues/611) implementation.
A mixed pair rejects the Codex open frame. Host 2 needs Python 3.9+ in
the SSH and login environments, `../lib/codex_gate.py` and
`../lib/remote_codex_gate.py` beside the helper, and a deployed
[`codex-cache-safe`](../../../../docs/codex_plugins.md) on the login PATH
or in the sibling `harness-core/bin` directory. Linux needs access to the
worker's `/proc/<pid>/fd`. macOS uses `/usr/sbin/lsof`. Follow the
[shared-host deployment procedure](../../../../docs/runbooks/codex-deploy.md)
before enabling remote starts.

The helper opens a waiting pane in `formation-<id>`. It copies the checked
briefing (1–262144 bytes, no NUL) at open for other CLIs and after the gate
for Codex. Host 1 registers the pane before releasing the
launcher. Only Kimi receives prompt keystrokes. All CLIs default to permission
bypass. Claude accepts `--sandbox` for normal approvals. Codex runs with
`--no-daemon` and refuses `--sandbox`. Use `--model` for either and `--effort`
for Codex. Remote workers have no memory limit. `--memory-mib`,
`--compact-window`, `--split`, `--orchestrator`, `--exclusive-input`,
`--trust-cwd` and `--task` are refused.

Kimi, Grok and agy use the same flags as [local workers](cli.md). Their
executables must be on host 2's login PATH. `--sandbox` gives Kimi `-y` and is
refused for Grok and agy. Update the checkout on host 2 before adding these
CLIs to `clis`. An older helper refuses them with `reason=frame`.

- Grok and agy must already trust the exact physical path of `cwd`. Start the
  CLI there once and accept its dialog. The helper reads
  `~/.grok/trusted_folders.toml` or `~/.gemini/antigravity-cli/settings.json`
  and otherwise refuses with `reason=untrusted` before creating a pane. Grok
  skips its global hooks, including the Bash guard, in an untrusted folder.
- Kimi takes no prompt argument. After launch, the helper waits up to 30 seconds
  for the input box, pastes the bootstrap and confirms that a session started.
  This needs `../lib/wake.sh` beside the helper's `bin/` directory.
  `reason=not_ready` often means Kimi's own trust dialog is open: accept it once
  in `cwd`. `reason=unsubmitted` means no session appeared, and
  `reason=cli_exited` means Kimi ended first. Each closes the worker.

For Claude, `--account` selects a [configured login](../../../../docs/claude_accounts.md)
on host 2. Install Python 3 and keep `../lib/claude_accounts.py` beside the
helper's `bin/` directory for this option. The helper checks the account before
opening a pane. Without the option the login environment is unchanged.

Host 2 stores one mode-0600 token under `~/.formation-remote/s/<uuid>/`
and the briefing under `~/.formation-remote/b/`. A nonempty
`FORMATION_REMOTE_DIR` puts `formation-remote.sh` in proof mode. It ignores
`FORMATION_REMOTE_TOKEN` and verifies process ancestry, process sessions,
the pane's locked id and spawn UUID, the tmux server pid and the matching
claim before reading the token. Proof failure exits 8 before SSH. In the
worker pane, use `"$FORMATION_REMOTE_CLIENT" report "<text>"` or
`"$FORMATION_REMOTE_CLIENT" done "<summary>"`. Each attempt streams the
same frame through a pipe.

#### Read mail and ask the parent

Run the configured client inside the spawned pane on host 2. These commands
require proof mode. A manual client exits 2 before sending a frame.

```bash
"$FORMATION_REMOTE_CLIENT" inbox
"$FORMATION_REMOTE_CLIENT" inbox --follow
"$FORMATION_REMOTE_CLIENT" inbox --from <seq>
"$FORMATION_REMOTE_CLIENT" msg <id> "<text>"
"$FORMATION_REMOTE_CLIENT" ask "<question>"
```

Run `inbox` after each report and while waiting. One call prints one page
of up to 50 rows, normally at most 32 KiB. A row larger than the page
gets a page of its own with the full body in the usual untrusted-data
envelope. Run `inbox` again on `(more unread: run inbox again)`.
`(empty)` means no new mail.
The cursor lives on host 2 under `s/<uuid>/cursor` and advances only after
successful output. An ambiguous read exits 75 and is safe to retry. A failed
write or concurrent read can show a row twice.

**Use only `inbox --follow` in Claude Code Monitor.** Monitor can shorten
notifications after a plain `inbox` has already marked the full page read.
The watcher starts at the current cursor and prints one short line per
unread or newly arrived row, for example `seq=123 from=lead kind=RESOLVE bytes=524`.
It drains pending pages, then polls every 15 seconds. It keeps its position
in memory and never changes the cursor. The kind is a routing hint.
On notification, run plain `inbox` outside Monitor to read the bodies.

A host 2 worker that leads its own children can instead run
`formation wait` as a background task (see SKILL.md). With
`FORMATION_REMOTE_DIR` set it also runs `inbox --follow` in the background and
ends on the first metadata line whose kind is not `REVIEW-COPY` or
`VERDICT-COPY` (`wait: remote mail seq=123 from=lead kind=MSG`). That kind is
the leading marker only, so a copy marker quoted later in the body still
wakes it, matching the local rule in SKILL.md. Both its own children and
its remote parent can wake it. If that watcher stops (for example exit 8, no
proof of the pane), the wait ends with
`wait: remote inbox probe stopped; ...` and exit 1 rather than waiting blind.

To recover a clipped notification or revisit mail, run
`"$FORMATION_REMOTE_CLIENT" inbox --from 123` outside Monitor. This prints
one page starting at sequence 123 or the next retained row for this spawn.
Follow the printed `--from` hint for another page. Replay never changes the
cursor, even when it shows unread rows.

Update host 1's ingest before using `--follow` on host 2. It uses the v1
`inbox` frame with `meta_after=<seq>` to request metadata only. An older
ingest refuses it with `reason=after`. The watcher exits 2 without fetching
bodies. Normal reads and replay use `after=<seq>`, so an older ingest can
still cut bodies over 24 KiB until it is updated.

#### Answer orders

A parent on host 1 can send [orders](../../README.md#local-orders) to a worker
it spawned with `formation spawn --host`. Plain `inbox` prints every OPEN order
in full above the mail, on each call until it is answered. Past 24 KiB the
section ends with `(more orders: answer these, then run inbox again)`. That section comes
from the ledger on host 1, not from the mail cursor, so `--from` and a moved
cursor never hide it. `inbox --follow` shows the doorbell as `kind=ORDER`.

```bash
"$FORMATION_REMOTE_CLIENT" ack ord-N "<how I read it>"
"$FORMATION_REMOTE_CLIENT" object ord-N "<wait, because ...>"
"$FORMATION_REMOTE_CLIENT" resolve ord-N "<result>"
```

An answer prints `ok verb=answer order=ord-N state=<STATE>`. A refusal prints
`refused=6 reason=order` and exits 6; the reason (for example "say it in
your own words") arrives on stderr. Repeating an answer is safe. A Codex
subagent is refused with exit 8, a Claude subagent by the PreToolUse hook.
While the parent's order or anyone's stop is OPEN, `done` is refused with
`refused=2 reason=open_orders`, a code older clients accept.

This client starts each `msg_id` with `orders1-`; the frame is otherwise
unchanged, so an older ingest still accepts it. Host 1 records the first such
frame per spawn in `$FORMATION_HOME/formation/remote-orders.<spawn UUID>`.
`order` refuses a spawn whose client has not called yet, an older client and
a `remote-register` row. `remote-close` ends the worker's orders like `reap`
and deletes the record.

`ask` accepts a UTF-8 question of 1–65536 bytes and prints the request id.
Credential-like questions are refused with exit 3. Wait for an `[ACK …]` or
`[RESOLVE …]` row with that id. Automatic retries keep the same id and repair
a missing ASK row even if the parent already answered. A new invocation creates
a new request. If a send exits 4 or 75, follow the delivery guidance below
and avoid resending.

With the full plugin on host 2, use `formation msg <id> "<text>"` for a
direct child you started there with `formation spawn`. The local registry
must name your verified id and pane as the child's parent. A locally
registered worker can in turn message its own children and other registered
workers on the same tmux server, even if it inherited `FORMATION_REMOTE_DIR`.
Read the child's reports with `formation inbox`. This local inbox has its own
cursor and badge. Keep using `"$FORMATION_REMOTE_CLIENT" inbox` for mail from
host 1.

For [local orders](../../README.md#local-orders) on host 2, keep your
remote registration. A locked pane without a local row can issue, replace,
cancel and view orders when its ID, spawn UUID, tmux server and pane match
the live claim on host 2. A lock alone is insufficient. The recipient must
be a registered local worker that can answer. Read-backs, objections and
results end your `formation wait`. Read them with `formation inbox` on host 2.

The parent named by `FORMATION_PARENT` and destinations without a matching
local route still go through the remote client.
Host 1 verifies both registrations under the same lock and accepts `msg`
only for active spawned peers on the same host label. To address a peer
that shares a local child's name, use `"$FORMATION_REMOTE_CLIENT" msg`
directly. Use the client's `report` or `ask` to reach the parent.
`formation msg --inject` remains unavailable in a remote worker pane.
The remote client has no badge, `inbox --count`, `ask --next-state`
or remote status.

On host 1 use `formation msg <id> "<text>"`, `formation ack <request-id>` or
`formation resolve <request-id> "<summary>"`. Successful delivery to a remote
id exits 0 with `signal=unavailable`. The row stays in the mailbox for the
worker to pull. No pane gets keystrokes or a local badge. `msg --inject`
exits 2 before writing. Only active spawned registrations with an integer
`mail_floor` support `msg`, `inbox` and `ask`. Manual and older registrations
retain `report` and `done`. A closed id refuses `msg`. The recorded parent
can still close an ASK for a closed or manual registration.

Workers see only their own id's rows appended after registration. If a send
to the old local holder is already in progress during reap and reuse, its
append can land after registration and reach the new holder. Let outstanding
sends finish before reusing an id.

#### Hand off a lead with remote children (#538)

On host 1, agree on the direct children to transfer. Both leads should
run `formation whoami` in their own locked panes. The old lead can move
local and remote children together in one command.

```bash
formation reparent lead-a lead-b local-worker remote-worker
```

For a planned departure the old lead can instead run
`formation reparent --approve lead-a lead-b local-worker remote-worker`
and give the printed handoff id to the successor. The successor runs
`formation reparent --apply <handoff_id>`. The old lead can revoke unused
consent with `formation reparent --cancel <handoff_id>`.
If the old lead already disappeared without approving a move, an operator
outside tmux runs `formation --operator reparent lead-a lead-b local-worker remote-worker`.
The old lead needs no live pane or registry row for operator recovery.

The whole batch moves together. Each child's open ASKs and messages to
the old id above its inbox cursor move to the new lead. Orders and their
notifications stay with the original sender and recipient. A message that
matches the current credential detector stays at the old address. Its
sequence appears in `skipped_credential_seqs` in the receipt. New sequences
make these messages visible past the successor's cursor. Read history and
other children's mail stay put. The successor should run `formation inbox`
and check open ASKs and a fresh report from each child. Host 2 keeps using
the same client and registration. Its `msg` still targets eligible peers.
Reverse the two lead ids for a handback from the current parent.

On interruption use `formation reparent --apply <handoff_id>` again
(`formation --operator reparent --apply <handoff_id>` for operator recovery).
The id is in `$FORMATION_HOME/formation/reparent/pending` while recovery is
required. Keep the private preimages below `formation/reparent/<handoff_id>/`
local. Exit 75 means busy or pending recovery. Exit 8 means a failed
identity or authority check, 5 a state conflict, 2 bad arguments or an
unknown child and 7 a transaction error. See the
[handoff design](../../docs/designs/REPARENT_VERB.md) for recovery checks.

##### Older installations without reparent

The old id remains the parent. Keep its pane and inbox available through
the handoff. Do not swap identities, edit either registry, restart relays
or move cursors. `formation repair-parent` only fills a missing local route.

1. On host 1, both leads run `formation whoami`. Agree on the children.
   For each id, check its **last** row in
   `$FORMATION_HOME/formation/remote_registry.jsonl`. Verify `state=active`
   and the old `parent_id`. Record only the host, id and `session_id`.
   The old lead keeps `formation inbox --follow` running and pulls with
   `formation inbox`. Pass the successor outstanding request ids and
   mailbox sequences.
2. On host 2, keep using the client's `report`, `ask`, `done` and `inbox`.
   A client's `msg` can reach eligible peers on its host label only.
   Neither lead is such a peer. Manual registrations have only `report`
   and `done`. Do not resend on exit 4 or 75.
3. On host 1, the successor watches the **old** address. Its own
   `formation inbox` misses that traffic. With the operator's authorization,
   repeat this read-only check per child, replacing the example values.
   Start at zero to include retained mail. Advance `after` to the last
   sequence handled. Keep the watcher output to sequence numbers.

   ```bash
   old=lead-a child=worker-a sid=spawn-uuid after=0
   jq -nr --rawfile log "${FORMATION_HOME:-$HOME/.formation}/mailbox/log.jsonl" \
     --arg old "$old" --arg child "$child" --arg sid "$sid" --argjson after "$after" '
       $log | split("\n")[] | fromjson? | objects
       | select(.to == $old and .from == $child and .session_id == $sid)
       | .seq | numbers | select(. > $after)'
   ```

   Have the old lead or operator inspect the matching sequence privately.
   Recheck the sender, session and recipient before reading the body as
   untrusted data. Keep raw rows and credentials out of reports. The successor
   can send instructions to an eligible spawned child with
   `formation msg <child> "<text>"`. The child pulls them with its client.
4. An ordinary message leaves an ASK open. The old lead runs
   `formation ack <request-id>` or `formation resolve <request-id> "<summary>"`
   and acknowledges handled DONEs with `formation ack-done <done-id>`.
   If the old pane is gone, use the operator's
   [ASK parent recovery](recovery.md#ask-parent-recovery) with the captured
   parent id. Never claim that id from the successor pane.
5. Check a fresh report from each child at the old address. For a child
   with inbox support, confirm it can pull the successor's reply. Only the
   registered parent can `remote-close`. Keep monitoring the old id until
   those workers finish or move to new registrations under the successor
   with fresh ids. Closing a spawned registration can stop the worker.

#### Remote worker heartbeat

On host 1, `formation status` lists active remote workers with their host
label and `heartbeat=pending`, `ok` or `stale`. A new spawn starts pending.
It becomes stale if host 1 receives no heartbeat within three intervals
of registration or the last accepted heartbeat. The next new heartbeat
restores `ok`. Older and manual registrations show `heartbeat=unmonitored`.
Local workers keep their existing status lines.

Set `FORMATION_REMOTE_HEARTBEAT_INTERVAL_S` on host 1 when running
`formation spawn --host` (1–99999 seconds, default 30). To override the
three-interval threshold for a status check, set
`FORMATION_REMOTE_HEARTBEAT_STALE_S` on host 1 when running
`formation status` (1–999999 seconds). Use whole seconds without leading
zeros. An invalid interval prevents spawn. An invalid threshold prints a
warning and uses the default.

Update the client on host 2 before spawning workers. An older client cannot
send heartbeats, so the worker will appear stale even while mail works.
The launcher on host 2 starts a background loop alongside the CLI. Each
tick proves the pane again and uses the same SSH transport and token check
as reports. Host 1 keeps only the latest tick number and local receipt time
in `$FORMATION_HOME/formation/remote-heartbeat.<spawn UUID>`. Repeated or
older ticks leave that time unchanged. Heartbeats write no mailbox rows
and send no badges. A stale reading can indicate a network outage or CLI
exit. It does not stop the worker, block mail or close the registration.
`remote-close` deletes the heartbeat files of every spawn that is no longer
active. A tick admitted before the close can still write its file after it.
The next `remote-close` deletes that file.
If the CLI exits while the loop on host 2 sleeps, the loop ends within a
second. If a tick is being sent, it ends when that send finishes or hits
the `FORMATION_REMOTE_WATCHDOG_S` limit.
A heartbeat waits at most one second for `registry.lock`. On contention,
host 1 refuses it with `refused=75 reason=busy`. This is not an identity
failure. The client retries, and the next tick tries again.

#### Heartbeat alerts on host 1

Run `formation inbox --follow` in the parent pane. **Nothing is detected
while `--follow` is not armed.** The follower checks its own active remote
children about every 30 seconds. It waits for a first receipt, then reports
`kind=STALE` when the last receipt is more than three heartbeat intervals
old. The threshold override for `formation status` applies only to status.

If two children on the same host cross that threshold within 120 seconds
of each other, or all children on that host are stale (at least two), the
follower prints one `kind=OUTAGE HOST OUTAGE?` line. The count shows stale
children over all active heartbeat-enabled children of this parent on that
host. Check `formation status`, connectivity and the host's harness checkout.
Planned reboots can also trigger the alert.

The follower reports each episode once and prints `kind=RECOVERED` when
fresh heartbeats resume for the affected worker or the last affected worker
on the host. Closing a registration removes it silently. Restarting the
follower forgets past alerts and checks the current receipts again.

#### Spawn timeouts and cleanup

`FORMATION_REMOTE_SPAWN_TIMEOUT_S` sets the SSH timeout on host 1 (1–300
seconds, default 20). Launch gets 15 additional seconds and the Kimi paste gets 60.
Wake gets 30 additional seconds and peek gets 10. A manual row probes
first on the base timeout, then uses those same extra seconds for the
wake or peek call.
The Codex check gets 60 additional seconds. A retry allows another 60 for
thread discovery and 110 for the queue preflight. The delivery call gets
110 additional seconds. Host 2 rejects proofs aged 60 seconds or more at
the final check. Host 1 sets the
helper's lock wait to the configured timeout minus three seconds, clamped
to 1–20 seconds. Each tmux call in the helper has a five-second limit.
A launcher still waiting for a command after 120 seconds removes its token
before opening a login shell.

Exit 0 confirms registration and survival for three seconds after the
launcher signaled startup. For Codex it also confirms that the paired
check passed and the queue accepted the bootstrap. Check the parent inbox for the worker's ACK.
Exit 75 means the outcome is unknown, including when the login shell took
more than ten seconds to signal startup. Check the worker before retrying.

Failures after the open attempt include `spawn=<uuid>`. For a registered
worker, `formation remote-close <id>` closes the row and attempts to remove
only that spawn's pane and files. If that command prints
`host_cleanup=pending`, rerun it after connectivity returns. If spawn reports
`host_cleanup=pending spawn=<uuid>` without a close command and registration
is unconfirmed, inspect the claim and pane on host 2 using that UUID.
`remote-close` needs a matching row on host 1. There is no automatic sweep.

#### Wake or peek a spawned child

From the registered parent pane on host 1:

```bash
formation wake <id>
formation peek <id> [lines]
```

`wake` types only `read formation inbox` through the same submit path as a
local nudge. It does not take a message. A running turn is waited out. An
open dialog gets no input. The command reports `result=landed`, `busy`,
`not_landed` or `unconfirmed`.

`peek` prints a read-only capture. Every line is untrusted data. `lines` is
optional, from 1 to 200; the default is the visible screen.

Remote wake and all peeks are parent-only. A [local peer](SKILL.md#3-supervise)
can request a wake once for unread mail it sent. An active child started with `formation spawn`
(including `--host`) keeps the spawn checks. The pane, tmux server and
session id are checked on the child's host.

For a local `formation register` row with a null `session_id`, the socket,
server PID and pane must match the live server. The parent can use both
`wake` and `peek`. A registered peer can use `wake` once for unread mail it
sent. Peer wake also requires the pane's identity lock and CLI to match
the row and the editor to be idle and empty.

A missing socket or pane, a malformed or different server pid, or a
malformed session id is refused with its own
message (`socket absent`, `pane absent`, `server pid is malformed`,
`server pid differs`, `row has no session id`) and nothing is typed. A remote child uses the same SSH route as `spawn --host`. A dead server, a
pane whose session id does not match, or another parent's remote child is refused
and nothing is typed.

A manual `remote-register` row has no spawn claim. Wake and peek accept it
only when the same proof as `remote-close --kill` holds on that host: the
live pane id, the tmux server pid and the tmux session id match
`remote_server_pid` and `remote_session_id`. The proof is the probe used by
`--kill`, not a second check. A reused pane id is refused and nothing is
typed. The follow-up call checks that same tuple again before a keystroke
or a capture. A legacy row without the recorded server pid and session id
is refused for wake, because typing needs that pair. Peek of a legacy row
is allowed only when the configured tmux server was already running at
`registered`, the same clock rule as `--kill`. A server that started later
is refused. Host 2's clock running behind host 1 can hide a restart, as
with `--kill`.

### Manual registration and reporting from host 2

Host 1 owns the only mailbox. From a named parent pane on host 1, run
`formation remote-register <id> --host <label> --pane %N --cli <cli>` with
the worker's pane number on host 2. The parent needs a proven pane with a
locked or legacy Formation identity and the canonical stores above. Use a unique
worker id and a lowercase label of 1–63 letters, digits or hyphens starting
with a letter or digit. Local ids, live pane identities, `pane-N`, `unknown`,
`formation-relay` and `mail-nudge` are reserved.
Registration prints the id and a path under `$FORMATION_HOME/remote-tokens/`.
The file has mode 0600. The remote registry stores the token hash, not the token.
When `remote_hosts.json` has this host, registration asks host 2 whether that
pane id is alive. A live pane also records `remote_server_pid` (the tmux
server pid) and `remote_session_id` (tmux `#{session_id}`, for example `$0`).
A failed or skipped probe still registers the row, without those two fields.

Transfer the bearer token privately to the worker's environment as
`FORMATION_REMOTE_TOKEN`. Remove the staging file after transfer. Keep the
token out of commands, prompts, reports and logs. Anyone with it can claim
that registration. The pane number is checked against the registration but
does not prove which pane sent the frame. Use the same restricted SSH
alias as the spawned client. An unrestricted login key also grants shell access.

For manual registration leave `FORMATION_REMOTE_DIR` unset. On host 2, set
`FORMATION_REMOTE_TARGET` to the SSH destination for host 1
and `FORMATION_REMOTE_INGEST_CMD` to the absolute path of its `formation`
executable. Set `FORMATION_SELF` and `FORMATION_HOST_LABEL` to the registered
id and label. Run these commands in the registered `TMUX_PANE`.

```bash
bin/formation-remote.sh report "<text>"
bin/formation-remote.sh done "<summary>"
```

The client calls `formation remote-ingest` over SSH with one framed UTF-8
message on stdin (1–65536 bytes, no NUL). On host 1, sshd runs the receiver
outside tmux. A direct call from a local pane is refused with exit 8 even
with `TMUX` unset and a valid registration (#400).

The manual client deletes its private 0600 frame on exit. Both modes retry the same
`msg_id` up to three attempts, each bounded
by `FORMATION_REMOTE_WATCHDOG_S` (default 30 seconds). Host 1 reads the
whole frame within `FORMATION_REMOTE_READ_TIMEOUT_S` (default 10 seconds).
`FORMATION_REMOTE_SSH` selects a substitute transport for tests.
The ingest checks the parent server PID and uses the socket recorded on
host 1, including custom `-L` and `-S` sockets. Before switching the installed
CLI, run `./plugins/harness-formation/bin/formation registry-backfill` from
the root of a separate checkout of the new version on host 1. The host 2
helper has no second registration to migrate. Include every custom socket
with a separate `--socket /absolute/path`. Check the skipped IDs and counts,
then repeat with `--apply`. This preserves
worker IDs and checks the local parent's pane lock and server for the
latest active registration. See the [upgrade steps](../../README.md#registering-an-existing-pane).
Pull with `formation inbox` if signaling fails.

After a tmux server restart on host 1 (a reboot or a WSL restart), the remote
rows still name the parent's old pane, socket and server PID, and reports
return exit 4. Register the parent again on its new pane, then run
`formation rebind-remote` from that pane. It lists the parent's active
remote children; check the plan, then repeat with `--apply`. Each row gets the
new pane, socket and server PID after a backup to
`~/sanada_backup_persistent/remote_registry_<time>/`. It rebinds a row only
when the recorded server is provably gone: the socket is missing or refuses
connections, or another server PID answers on it. A row bound to a live
server is refused with `already-bound`, and one refusal writes nothing.
Rows of other parents are not changed. A second run reports the rebound rows as `current`.

- Exit 0 or 4 means the row is in the mailbox. Exit 4 means signaling failed.
  `signal=unavailable` leaves delivery to `formation inbox`. Do not resend.
- A first-attempt refusal returns 2 for invalid input or a message conflict,
  3 for credential-like text, or 8 for a local pane or a registration mismatch.
  Host 1 also refuses with 75 and `reason=busy` during heartbeat lock
  contention or while a lead handoff blocks `report`, `done` or `ask`. The
  client retries it.
- Exit 75 means the outcome is unknown, including a refusal after a lost
  reply. Do not resend. The parent can check `formation inbox` and match
  `from` and the reported `msg_id` in `$FORMATION_HOME/mailbox/log.jsonl`.
  Retention keeps these rows for at least 24 hours.

Only the registered parent can run `formation remote-close [--kill] <id>` on
host 1. The id stays reserved. Frames already admitted can still finish.
Manually registered workers can send reports and completion messages only.

A manual row is not closed while its pane id is still alive on that host's
configured tmux. The command prints
`kept=<id> pane=still-running host=<host> pane_id=<pane>` and exits 2.
`--kill` kills that pane only when the live pane id, the tmux server pid and
the tmux session id match `remote_server_pid` and `remote_session_id` stored
at registration. It never kills by session name. A different server or session
is refused and nothing is killed. The row's `session_id` is the Formation
registration uuid, not a tmux session id. `tmux_socket` and `tmux_server_pid`
name the parent on host 1, so they are not the proof for this pane.
Rows registered before those two fields existed can be killed only when the
configured tmux server was already running at `registered`. Pane ids are not
reused inside one server lifetime, and a server that started later is refused.
That comparison uses host 2's server start time against host 1's `registered`
clock. A host 2 clock that is behind can hide a restart. The row is closed
without `--kill` only when tmux proves the pane is not in its list, the pane
is dead, or no server is running (the socket is missing, the connection is
refused, or tmux reports that no server is running). Any other probe result,
including a tmux command that fails or times out, prints that the command
cannot tell whether the pane is still running, exits 2, and keeps the row
and the token. If another live pane is still using that id, the row stays
until that pane is gone; `--kill` will not take it. Spawned rows keep the
existing close and ignore `--kill`. If `remote_hosts.json` is absent, the
row is closed without a probe. That path cannot see host 2. If the file
exists but no longer lists this host, the row is closed the same way,
nothing is killed, and the command says the pane was not checked. An
unreadable hosts file, or a listed host that cannot be loaded, exits 2
and leaves the row.

### Codex remote control and prompt injection

For Codex, Kimi, Grok or agy, use `formation msg <worker_id> "..."` or attach to the tmux
pane. `formation msg` is mailbox-first: it appends the durable body and lets the
relay set a non-destructive badge with zero keystrokes into the prompt. An idle
agent is not proof that its draft is empty. **Never hand-roll a raw
`tmux send-keys -l "<text>" && tmux send-keys Enter` to nudge a peer pane.**
`tmux capture-pane` exposes rendered output, not the editor buffer. Prompt text
may be a draft, a last-input ghost, or a chassis-generated auto-suggestion;
therefore prompt state from a capture is **UNKNOWN**. Do not label a pane
"un-submitted" or "stuck", and do not send `Enter`, `C-u`, or a character
probe, based on that appearance. `C-u` can destroy a real draft and still
cannot distinguish a ghost from an auto-suggestion. Mailbox cursors, ASK
state, process liveness, and pane-hash change are structural activity signals,
not evidence that the prompt buffer is empty.
Only a worker spawned with `formation spawn --exclusive-input` may use
`formation msg --inject <worker_id> <body>` or
`mailbox-send <pane> <body> --inject`; even then the output remains
`receipt unconfirmed`, and only a short
pull nudge is injected through `tmux_send_submit` (copy-mode cancel → bracketed
paste → Enter, settle ~0.4s, Enter). Current Codex
may expose experimental `codex remote-control` commands for
an app-server daemon, but they do not attach to the already-running interactive
TUI that Formation spawned. Check the installed CLI without starting a daemon:

```bash
formation remote-check
```

Do not advertise Codex remote pairing as a Formation worker path until Codex
publishes a supported way to target an existing TUI session.
