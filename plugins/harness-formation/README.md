# harness-formation

Spawn Claude Code, Codex, Kimi, Grok, Antigravity or Qwen workers in tmux panes and coordinate through an append-only JSONL mailbox. Claude workers also support phone/web remote control via `/rc`.

> All `formation` CLI + `mailbox_relay` runtime ships inside this plugin.

## What's inside

| Path | What it does |
|---|---|
| `skills/formation/SKILL.md` | Skill definition (when to spawn vs use Task tool, briefing template, credential discipline); `cli.md`, `remote.md`, `recovery.md` and `patterns.md` beside it hold per-CLI, cross-host, recovery and long-run (R1-R4) detail |
| `skills/babysit-pr/SKILL.md` | Receipt-gated CI monitoring, bounded source repair, and review follow-up for Formation-owned PRs |
| `bin/formation` | CLI: worker coordination plus the read-only `integration-audit` report |
| `lib/worker_memory.sh` | Worker memory limit (`spawn --memory-mib`, default 8192 MiB). Linux uses cgroup v2 or `RLIMIT_AS`. macOS monitors the worker pane's process tree. |
| `bin/formation-mail-nudge` | Optional one-shot/watching escalation for ignored badges; never starts automatically |
| `bin/formation-stall-watch` | Structural stall observer using mailbox silence and pane stability |
| `bin/install-formation-mail-nudge-service` | Explicit systemd user-service install/uninstall for the optional watcher |
| `bin/formation-window-status` | Explicit journaled tmux window-list apply/status/revert tool |
| `lib/mailbox.sh` | Durable JSONL storage, locking, sequence allocation, and read cursors |
| `lib/mailbox_delivery.sh` | Shared recipient/sender resolution, relay delegation, and exclusive-injection policy |
| `lib/mailbox_notify.sh`, `lib/mailbox_relay.sh` | Zero-keystroke pane signaling primitives and the per-worker signal daemon |
| `lib/mailbox_watch.py` | Each relay keeps one reader. It follows complete JSONL rows by byte offset and uses sequence numbers to skip retained messages after rotation. |
| `lib/requests.sh` | Durable semantic ASK/ACK/resolve state, separate from transport |
| `lib/orders.sh`, `lib/orders.py` | Local orders and read-backs in a separate ledger. See the [commands](skills/formation/SKILL.md#3-supervise). |
| `hooks/order_subagent.py` | Keeps Claude subagents from acting on orders as the pane owner |
| `lib/wake.sh`, `lib/redact.sh` | The single exceptional submit primitive and shared credential refusal/audit |
| `hooks/formation_suggest.sh` | Unregistered in Stage 2 ([#497](https://github.com/hrmtz/claude-harness/issues/497)); kept until no host still registers it, then deleted |
| `hooks/mailbox_unread_advisor.sh`, `hooks/mailbox_unread_stop_gate.sh` | Report unread mail, restore orders at session start and [check unanswered orders at turn end](skills/formation/recovery.md#unread-mail-hooks-for-the-parentorchestrator-loop) |
| `hooks/pr_receipt.sh` | PostToolUse hook: mints a local PR ownership receipt only for an active Formation session |

## Install

```bash
# in Claude Code
/plugin marketplace add hrmtz/claude-harness
/plugin install harness-core@claude-harness
/plugin install harness-formation@claude-harness
```

`harness-core` supplies the cross-CLI identity guard used by every Formation
worker launch. Install both plugins; Formation fails closed if the guard is
unavailable.

After install:

1. Symlink the CLI onto `PATH`:
   ```bash
   ln -sfn ~/.claude/plugins/marketplaces/claude-harness/plugins/harness-formation/bin/formation ~/.local/bin/formation
   ```
   The other commands on this page (`mailbox-send`, `formation-mail-nudge`,
   `formation-stall-watch`, `formation-window-status`, the installers) are in
   the same `bin/`. Link them the same way or use full paths. Codex workers
   also need the [cache-safe launcher](../../docs/codex_plugins.md#install).
2. Verify:
   ```bash
   formation status   # → "(no workers)"
   ```
3. Audit integration state without changing GitHub, branches, worktrees, or
   checkouts:
   ```bash
   formation integration-audit --repo OWNER/REPO \
     --parent-checkout /path/to/parent
   formation integration-audit --repo OWNER/REPO \
     --parent-checkout /path/to/parent --json
   ```
   The report reconciles open/draft/recently merged PRs, linked issues,
   recorded checks/reviews/tests, remote branches, local worktrees, parent
   divergence/dirty counts, and Formation worker state. Missing auth, refs, or
   evidence—including pane-gone workers with unknown repository—is `ACTION`;
   exit status is `1` when an `ACTION` is present, `0` for PASS/WARN-only reports, and `2` for invalid
   invocation or unreadable fixture input.
4. Codex/Kimi panes: install the mailbox-first pane-messaging rail (gh #105/#130/#166)
   into the always-loaded AGENTS surface so agents that have not loaded the
   Formation skill still route through durable `formation msg`. The rail covers
   fixed `formation wake` nudges and the exclusive-input requirement for `--inject`.
   ```bash
   RAIL=~/.claude/plugins/marketplaces/claude-harness/plugins/harness-formation/bin/install-pane-messaging-rail.sh
   bash "$RAIL"                       # ~/AGENTS.md (Codex global)
   bash "$RAIL" <project>/AGENTS.md
   ```
   The Kimi `AGENTS.md.template` already carries the same rail (§9). The installer
   is marker-bounded and idempotent, fails closed on any inconsistent marker
   state, preserves foreign content, and takes a persistent Sanada backup
   before modifying an existing file.

### Optional typing record

The owner can enable the record for one tmux server. From a pane on that server,
in the same plugin directory that runs the Claude Code hook, run
`python3 -IB lib/typing_record.py install`. Use `python3 -IB lib/typing_record.py remove`
to remove only `after-send-keys[891]` and `after-paste-buffer[891]`. Other hook
entries and the recorded file stay in place. Neither hook starts automatically.

The hooks run in the background. They record time, server, target pane and flag
letters in `~/.formation/typing.jsonl` (under `FORMATION_HOME` if set, mode 0600).
The existing UserPromptSubmit hook adds a witness with the session and prompt
IDs, a SHA-256 digest of the exact UTF-8 prompt, effective hooks, pipe and pane
synchronization state, and whether the prompt was a CLI argument. No input text
or argument values go into the record.

With `lib/` on the Python import path, call
`typing_label.label(cli, row, previous, path)` with the CLI name, the original
transcript row, the preceding human input in the pane (including queued input)
and the record path. Only Claude is supported. An entire Formation bootstrap or
nudge is `agent`. A human terminal input needs matching clean witnesses at both
ends, no program input through three seconds after submission, and a record
continuing past that window to be `typed`. Other cases are `unknown`, including
tagged pastes. A short untagged paste, input through an attached client or
another tmux hook, or a dropped program record can still look `typed`.

### Citing the owner's words

`formation own add <session> <row-uuid>` stores a pointer to one input row of a
Claude transcript on this host in `~/.formation/own/register.jsonl`: host,
session, row uuid, line index, row time, SHA-256 digest of the text and the
citing agent. It stores no text and prints `own-N`. `formation own show own-N`
rereads the row, checks the uuid and digest, and prints the text with its
label from `typing_label.label`. A missing transcript, a shorter or truncated
file, another row at that line or a changed text is refused with the reason.
`formation order --own own-N` shows the recipient the start of the text and the
label, or `not readable here` when the pointer belongs to another host. A remote
recipient sees only the number, the host and `not readable here`, never the text.

Pasted text (`<pasted_content>`) and credential-shaped text (the mailbox's `is_credential_like`) are
not citable, and credential-shaped text is never shown. Turns whose folder is excluded
from hippocampus are refused. hippocampus keeps that list in its database, so
the owner keeps a copy, one absolute prefix per line, in
`~/.formation/own/excluded_paths`, compared like hippocampus's `classify_cwd`
(by component, `/home` and `/Users` mirrored, case-insensitive under `/Users`).
Without that file nothing can be cited; an empty file excludes nothing. The copy
is kept by hand and can drift from the database.

### Exporting typed inputs for hippocampus

Run `formation own export` on the host that recorded the input. It checks local
Claude transcripts under `$CLAUDE_CONFIG_DIR/projects` (default `~/.claude/projects`)
and appends to `$FORMATION_HOME/own/typed.jsonl` (default `~/.formation/own/`,
mode 0600). The first line gives the format version and digest rule. Each later
line contains `session`, `uuid`, `ts` (UTC), `digest` (SHA-256 of the exact UTF-8
input, including whitespace), `lines` (a final newline adds no extra line) and
`cwd`. No turn text is stored.

Only `typed` inputs with a timestamp and an allowed folder qualify. The same
credential check and `excluded_paths` list apply. A missing list stops the export.
Missing or broken typing evidence yields no new rows. The command is safe to
repeat daily. It saves byte positions in `own/typed-offsets.json`, retries
incomplete lines and open grace windows, and rescans rewritten transcripts.
Each session and row UUID pair is appended once. Changes to the exclusion list
do not remove previously exported rows. No schedule is installed.

## Use

```bash
cp ~/.claude/plugins/marketplaces/claude-harness/plugins/harness-formation/skills/formation/templates/briefing.md ./briefing.md
$EDITOR ./briefing.md

formation spawn ./briefing.md refactor-1                  # Claude Code worker
formation spawn --cli codex ./briefing.md refactor-2      # codex, kimi, grok, agy or qwen
formation spawn --host <label> ./briefing.md refactor-3   # on another host, not for qwen

formation status                                          # all workers
formation inbox                                           # their reports
formation msg refactor-1 "The build log is available"
formation reap refactor-1
```

The worker answers with `formation report`, `formation ask` and
`formation done`. `formation help` lists every command. More detail:
[per CLI, accounts, reviewers](skills/formation/cli.md),
[other hosts](skills/formation/remote.md),
[repair and registry](skills/formation/recovery.md).

`formation spawn --cli codex ./briefing.md worker` checks that the
guard blocks a harmless marker and a separate command echoes a fresh nonce
before queuing the briefing. If the check fails, the parent receives one
`[APPROVAL]` row and the worker stays open. Review `/hooks` in that pane,
then run [`formation gate worker`](skills/formation/recovery.md#codex-hook-check-528)
from the original parent to retry. For [remote Codex workers](skills/formation/remote.md#spawn-a-worker-on-host-2),
host 1 holds the briefing until the thread on host 2 passes. Run the retry on host 1.

`formation spawn --cli grok ./briefing.md reviewer` starts an interactive
Grok worker with `--no-leader --always-approve --sandbox disabled` (#378).
The bootstrap is a positional prompt. Use `--model` to select a model.
Install the [Grok hooks](../../docs/grok_hooks.md) before granting this authority.

`formation spawn --cli qwen ./briefing.md helper` uses an optional
[`formation-qwen` adapter](skills/formation/cli.md#local-qwen-offload) on PATH.
Use a dedicated worktree for edits and offline tests. The adapter checks
readiness before pane creation and handles follow-ups via `formation msg`.

Codex (#370), Grok (#378) and agy refuse `--sandbox` with exit 2 before
creating a worker, even alongside `--bypass-sandbox`. Codex's `workspace-write`
and Grok's Linux workspace sandbox block the tmux identity check required
by `formation report` and `formation done`. Grok also blocks writes to
`~/.formation`. If isolation is required, do not retry in the default
full-authority mode. Claude and Kimi still accept `--sandbox`.

Prompt injection is not inferred from an apparently idle pane. If a worker
truly has no concurrent human input, create it with
`formation spawn --exclusive-input ...`; this records the contract in both the
registry and `@formation_exclusive_input`. Only then may
`formation msg --inject <worker> ...` or `mailbox-send ... --inject` send a
short pull nudge. The message body stays in the mailbox.
New local orders, cancellations and objections also use this nudge when both
the registry and live pane confirm exclusive input. Codex uses its native
queue with zero keystrokes, including on [shared workers](#local-orders).
The text stays in the order ledger.
Every injection remains `receipt unconfirmed` and uses the shared delayed-submit
primitive. On a Claude Code or Codex pane it waits up to about 5 s for a running
turn to end and otherwise pastes nothing (`inject=skipped-busy`; mail-nudge
nudges the pane once it is idle), and it pastes once more only when the first
nudge neither shows on screen nor starts a turn within about 3 s (#809).
Normal zero-keystroke signals now report
`receipt=unconfirmed recipient_activity=unknown`: a durable row and pane badge
do not prove that the recipient read its inbox. Do not resend the body. For an
urgent instruction, inspect `formation status` or the explicit
`formation-stall-watch`; an idle recipient may not act until a later turn.

### Local orders

Use `formation msg` for information. To track a change of plan, send an order
to a registered local worker or a worker spawned with `formation spawn --host`
([remote answers](skills/formation/remote.md#answer-orders)). Hand-registered
remote panes, remote clients without order support and Qwen recipients cannot answer.
A registered local pane can send orders. A lead spawned by a parent on
another host can also send, replace, cancel and view orders when its live
spawn record matches its locked ID, tmux server and pane. Keep the lead
unregistered locally so its route to the remote parent stays intact.
The [briefing](skills/formation/templates/briefing.md) records the same intent
(`why`, `free`, `until`) without creating an order.

```bash
# Lead. Send to worker and keep the printed number (here ord-1).
formation order --why "Check compatibility" --free "Choose cases" --until 2h worker "Review the parser"

# Worker. Read back in your own words before starting.
formation inbox
formation ack ord-1 "I will check old inputs against the new parser"
# After the check
formation resolve ord-1 "All old inputs passed"
```

Give a purpose with `--why` (required) and say what the recipient can decide
with `--free`. A comma-separated list of IDs gives each recipient a separate
number. `--answer-in` sets the time to answer (default `30m`). After that,
an unanswered order is overdue but stays OPEN. `--until` sets the end of
accepted work as a duration from issue (default `24h`) or a UTC time
(`YYYY-MM-DDTHH:MM:SSZ`). Even then an OPEN order needs an answer.
Give your own reading. A copy of the order or a bare `ok` fails.
Act only while IN_FORCE. A late `ack` can return OVER.

The owner or parent can add `--tactic いろいろやろうぜ` or another
[listed tactic](skills/formation/SKILL.md#3-supervise) to an order. The name
appears with that order in `orders`, `inbox`, the read-back and SessionStart.
`formation status` lists active orders with named tactics. A tactic changes
no permissions or approval requirements.

**Change or cancel.** If the inputs are missing, the worker can object once
before accepting with `formation object ord-1 "The old inputs are missing"`
and wait. The sender or current parent can replace the order with
`formation order --why "Check compatibility" --replaces ord-1 worker "Review the fixtures"`
or cancel it with `formation cancel ord-1 "The check can wait"`. Both end
the old order. For a cancellation, the worker reports progress under the
**new** number. `formation ack ord-2 "No tests started"` closes it.

**Stop and completion.** Any eligible sender can issue a stop with
`formation order --stop --why "Disk full" worker "Pause the build"`.
The worker stops at the next safe point and reports where in the `ack`.
A stop has no default expiry. To resume on your own, resolve it with a reason.
Stops and cancellations allow no objection.
Local `formation done` exits 6 before sending if the current parent's order
(including a cancellation) or anyone's stop is OPEN. A remote `done` is refused
the same way with exit 2. Other orders are requests and never block completion.

**Idle Codex workers.** A new order or cancellation from the parent can wake
a locally spawned Codex worker even after `formation done`, without
`--exclusive-input`. Formation queues one attributed `read formation inbox`
on the verified spawn thread. A draft, dialog, running turn, unknown screen
or missing thread binding leaves the badge for a later pull. When that
worker's rollout grows and the new tail is a `task_complete`, its mailbox
relay queues one wake for each still-unread open order through the same path.
An unchanged rollout does not start that check. A queue
refusal is retried once, at the next completed turn, and then left alone.
A wake already queued is not queued again. The relay never types.
`order-wake=queued` confirms only queuing.
Check `formation orders` for the worker's reply. Exit 4 means the order is
already durable. Do not resend it to try to wake the worker.

**What wakes `formation wait`.** Order mail carries only `[ORDER ord-N]`.
Check `formation orders` for current work and replies. `formation orders --all`
includes other agents and closed orders. Cite the number without relaying text.

- Unread orders and cancellations end the recipient's wait. An objection
  ends the sender's wait. The sender's `wait` also returns on `overdue` or
  `gone` (someone else reaped the recipient). Run `formation inbox` to mark
  those notices seen before waiting again.
- A read-back or result also ends the wait for a lead verified through its
  remote spawn record. Locally registered senders read these replies in
  their next `formation inbox` without waking. Replacement by a parent
  and expiry leave both waiting.
- `formation inbox --follow` streams mail and order alerts as metadata.
  Each `wait` or `--follow` process scans the ledger at most once every
  30 seconds. [`wait`](skills/formation/SKILL.md#one-shot-wait-formation-wait-833)
  also reports a silent direct child (default `60m`).

**Cost.** In one run of the [synthetic transcripts](tests/test_orders.py),
an order, request or stop added an estimated 176–199 tokens over `formation msg`
(characters divided by four) and one response for a separate `ack`. The test
budget is 250 extra tokens and one extra response per example.

### Local workers on macOS

Use the system `/bin/bash` 3.2, Python 3, system Perl, tmux 3.2+ and jq.
Formation checks PATH, then `/opt/homebrew/bin` and `/usr/local/bin` for
tmux and jq. Install missing tools with `brew install tmux jq`. Formation
uses Perl's `flock(2)` and polls for new mail. The selected CLI may have
additional dependencies. Run `/bin/bash tests/test_host_portable.sh` from
this plugin to exercise a local spawn without a model or network access.

From a pane with a locked identity, `formation whoami` verifies the actual
tmux server, pane process and intervening session IDs. A conflicting pane,
missing `TMUX` inside tmux or an unreadable process chain gives exit 8.
For a new parent pane, run `formation register --cli claude my-lead` with
the appropriate CLI and name first.

Every `FORMATION_RSS_INTERVAL_S` seconds (default 1), Formation sums the
physical footprint of the worker's pane shell and descendants. The interval
setting keeps its original name. The counter is now libproc's
`proc_pid_rusage` field `ri_phys_footprint`, which includes compressed memory
(#736). The monitor and its probe are excluded. A child that calls `setsid()`
or changes process group still counts. The monitor can miss peaks between
samples and processes reparented outside the tree. Set the default in MiB
with `FORMATION_WORKER_MEMORY_MIB` (8192). A per-spawn `--memory-mib` wins.

`ps` supplies only PIDs and parent PIDs. If the listing is late or the sample
fails, the supervisor walks the same tree with libproc alone under a one-second
budget (#722). Both paths use the same footprint counter. As soon as the
readable bytes exceed the limit, the supervisor stops the tree and exits 137.
If neither path gives a complete reading or proves an overrun, the worker
keeps running unmonitored until a retry succeeds. Each change between the
two walks and no reading appends one line to
`$FORMATION_HOME/formation/<worker>.footprint.log`. The startup line goes to
that file too. Neither is written to the worker pane. Stderr keeps the limit
stop (`worker tree footprint exceeded limit`). The command never starts if
the supervisor cannot verify the worker pane.

### MCP connection failures

On a local Claude row, `mcp=failed:alpha,beta` lists servers whose last
recorded dial for that session failed. Check `/mcp` in that pane to reconnect.
A new `dial_start` clears the mark. `mcp=-` means the scan found a dial and
no recorded failures. It does not confirm a live connection.

`formation status` matches the pane's Claude process and start time to
`sessions/<pid>.json` in its config directory. It uses the unique transcript
filename to find the project and shares the [Claude log detector](../harness-core/README.md#mcp-connection-notices).
It never opens the transcript or prints log messages. The scan runs alongside
the other status checks and shares each project's log listings and dial results
across workers. The roster has a 1.5 second scan budget. Completed results survive
a timeout. `mcp=?` means unknown, including unfinished scans, remote workers,
other CLIs and missing session data. The Claude hook keeps its 150 ms budget.

### Worker approval prompts

`formation status` shows `[APPROVAL]` ahead of a stale report when a worker
pane displays a recognized Codex folder, app or command approval, the Codex
model-switch dialog shown after a content-filter hold (`class=codex-model-switch`;
switching models is an owner decision), Claude tool approval or Kimi
confirmation. The per-worker relay checks the visible pane
every few seconds. It sends one alert per visible prompt class to the verified
parent. A change of class or a cleared dialog followed by a recurrence can
trigger another alert. The alert contains the worker ID, pane ID, prompt class
and a fixed action summary. It omits captured text and commands.

Inspect the named pane and decide there. Detection is best effort for known
English prompts. It never submits input, changes folder trust or opens an ASK.
If the relay is down or the recorded parent route cannot be verified, use
`formation status` to check directly. A missing alert does not prove progress.

### Registering an existing pane

Ordinary CLI panes with a startup-assigned `@formation_identity_locked` can
receive `formation msg <codename> "message"` or `mailbox-send <codename> "message"`
immediately, without registration. Senders first consult the registry, then
look for exactly one live pane with that locked identity. Duplicate identities
are refused; window names are not routing identities. Recipients use
`formation inbox`. Discovery does not grant exclusive-input authority or create
a managed worker. `mailbox-send --no-nudge` stays offline-capable and requires
a registered id or numeric pane instead of live discovery.

Pane numbers are local to a tmux server. New registrations record the socket
and server PID. Formation checks the recorded PID before delivery and uses
`tmux -S` for pane writes. Run interactive sends, `ack`, `resolve`, `spawn`
and `reap` from a proven pane. `--operator` alone cannot select a server.
Missing context refuses with exit 8 before a local answer closes its ASK.
If the recipient's recorded server is down or its PID changed, `formation msg`
and `mailbox-send` exit 8 without queuing mail. Use `mailbox-send --no-nudge`
to queue mail offline.

A relay uses its worker's registration. An outside `--operator reparent`
requires one live server across the affected registrations. Legacy rows
without socket metadata need an explicit tmux context. If an SSH report
or ASK returns exit 4 because the parent server cannot be verified, the
row is already in the mailbox. Pull with `formation inbox`. Do not resend it.

**One-time upgrade for existing registrations (#677).** Before switching the
installed CLI, run `./plugins/harness-formation/bin/formation registry-backfill`
from the root of a separate checkout of the new version on host 1. Use the
same account and `FORMATION_HOME` as the running service. This previews the
changes and lists skipped IDs. Review `unmatched` separately from `inactive`
remote IDs, then repeat the same command with `--apply`. Worker IDs stay intact.
Host 2's remote helper keeps its own spawn state and needs no registry update.
Repeat the upgrade on each host that manages its own Formation registry.

The search covers the caller's socket, registered sockets and the user's
tmux directory under `TMUX_TMPDIR` (default `/tmp`), including named servers.
**Pass `--socket /absolute/path` for every other custom socket on both runs.**
An omitted server cannot be checked for duplicate locks. A leftover socket
file is skipped when the OS refuses the connection. A stale caller PID or
a listener that cannot be verified stops the run before any registry changes.
Each local worker ID must appear in exactly one live pane's own
`@formation_identity_locked` option, at the registered pane number.
For each remote ID, the check uses the local `parent_pane` and `parent_id`
of the latest row if it is active.
Ambiguous, stale, partial and inactive registrations stay unchanged.

Preview releases `registry.lock` after reading the registries. `--apply` holds
the lock throughout. When it finds matches, it backs up both registries under
`~/sanada_backup_persistent/`, prints `backup=`, rechecks the panes and fills
only missing socket/PID pairs. An `.absent` marker records a missing file.
After an interruption, preview again. A crash between file replacements can
leave only one registry updated. To roll back, pause writers, check for newer
registrations and restore both originals from the backup under the same lock.

Use `formation register` inside a tmux pane that Formation did not spawn, or
inside a surviving pane after an approved registry reset, when managed-worker
metadata or parent routing is needed:

```bash
formation register --cli claude --task coordination lead
```

Registration requires the pane-local `$TMUX_PANE` to agree with independent
process-ancestry resolution and with a targeted tmux lookup. It refuses a
duplicate id, duplicate pane, inherited `FORMATION_SELF` mismatch, existing
pane identity conflict (exit 2), and a shell served by a shared Codex daemon
or a `FORMATION_HOME` / `FORMATION_REGISTRY` that points away from the
canonical home (exit 8; start Codex with `codex --no-daemon`, which
`formation spawn` does for its workers, #335). A pre-existing pane is always registered with
`exclusive_input=false`, and the live `@formation_exclusive_input` option is
removed. Its relay state is explicitly `DEAD` with reason
`manual-registration-no-relay`; mailbox senders therefore use the existing
zero-keystroke direct signal fallback. Credential-shaped `--task` or `--goal`
metadata is refused before registry or pane mutation. Registration preserves
the existing window name; locked pane identity, not mutable display text,
remains the routing source of truth.

If the pane inherited both `FORMATION_PARENT` and `FORMATION_PARENT_PANE`,
register the parent first. Registration accepts that route only when the latest
parent registry row and its locked pane identity agree. With neither variable,
the row is intentionally `parent=UNROUTABLE`: it can receive `formation msg`
and read `formation inbox`, but has no inferred report destination.
Never derive the caller pane with untargeted
`tmux display-message -p '#{pane_id}'`; that returns the session's active pane,
which may belong to another agent.

If option update fails, registration restores every captured pane option and
does not append a row. Re-run the same id after fixing the cause. A conflicting
locked identity remains fail-closed and requires inspection before an approved
registry reset. If rollback itself fails, the command exits 8 with
`PARTIAL REGISTRATION`; inspect the named pane and registry before retrying.

### Optional ignored-badge escalation

`formation-mail-nudge` uses the caller's verified tmux server. Without
`TMUX`, it requires exactly one live server matching a registered socket
and PID. It logs and skips workers outside that server. With no unique
server, a single sweep exits 8 and `--watch` waits for the next interval
without writing to tmux.

`formation-mail-nudge` is exceptional, opt-in automation for an exclusive
spawned worker. It requires both the latest registry row and the live pane to
declare `--exclusive-input`, plus an old badge and a stable pane snapshot.
It skips Codex order badges even if the original queue attempt was skipped.
The worker's mailbox relay, not this sweep, queues one wake for an unread
open Codex order when a later turn completes. An unchanged rollout does not
start that check.
For eligible mail it sends exactly one short `formation inbox` pull nudge, never the mailbox
body and never a retry. A later badge clear/advance or durable row from that
canonical worker is the only success evidence; a pane repaint is not. If
neither appears through the verification interval, it appends one fixed-metadata
alert to the spawn-time parent and signals that parent with zero prompt keystrokes. Legacy or
mismatched parent routes are reported visibly and are never guessed.
After `FORMATION_MAIL_NUDGE_NO_ATTEMPT_ALERT` seconds (default 300),
`nonexclusive` and `registry-route-invalid` still require inspection.
With both exclusive checks and a valid parent route, an advancing activity
timer or a recent report from that worker after the pending sequence defers
`idle-never-stable`. Without either signal the parent receives one informational
notice per worker and pane until the badge clears, even if its number rises.
This path sends no prompt keystrokes and never marks mail as read.

```bash
formation-mail-nudge --dry-run
formation-mail-nudge                 # one sweep
formation-mail-nudge --watch         # foreground watcher
formation-mail-nudge --watch --quiet # drop routine lines; keep escalations
install-formation-mail-nudge-service --dry-run install
install-formation-mail-nudge-service install
install-formation-mail-nudge-service uninstall
```

Neither plugin install nor `formation spawn` starts the watcher. Persistent
operation is an explicit systemd user-service choice; the installer resolves
the canonical checkout rather than persisting a caller worktree.

`formation-window-status` is likewise explicit for its first application.
`apply` changes server-global window formats and journals their exact
preimage; `--arrange` is separately opt-in. `revert` restores that journal for
the same tmux server, and `status` is read-only. Because tmux global options
live only in server memory, a tmux server restart silently drops an applied
format; when the mail-nudge watcher is running, its watch loop re-applies the
format for the verified server if it has no journal (#283). An explicit `revert` leaves
a per-server marker the watcher honors, so reverting sticks until the next
`apply` or server restart. Set `FORMATION_WINDOW_STATUS_AUTO=0` on the watcher
to disable re-application entirely:

```bash
formation-window-status status
formation-window-status apply --lead "$TMUX_PANE" --task "review"
formation-window-status apply --arrange --dry-run
formation-window-status revert
```

`formation-stall-watch` classifies a worker as stalled only when two
independent clocks have both expired: the worker has emitted no mailbox row,
and its captured pane hash has not changed. It validates the live pane identity
against the latest registry row and stores observation state below
`~/.formation/state/stall-watch/`. Kimi's idle TUI redraw changes its leading
spinner glyph without doing work, so that glyph is normalized; semantic pane
text remains part of the hash. Workers with an unresolved ASK report
`WAITING_PARENT`, not `STALL`. Every result reports
`prompt_state=UNKNOWN`: `capture-pane` cannot distinguish an editable draft,
a last-input ghost, or a chassis-generated auto-suggestion. `STALL` therefore
means only that the two structural clocks expired; it never claims that an
input box is blocked or safe to modify.

```bash
formation-stall-watch --silence 900 --idle 900 --json
formation-stall-watch --watch --quiet
```

ASKs are durable semantic state, stored separately from mailbox transport.
`formation ask` returns a request id and makes the worker `WAITING_PARENT`;
the parent closes it explicitly with `formation ack` or `formation resolve`.
`formation status` keeps unresolved requests visible after later reports, and
`formation reap` refuses them unless `--force` is explicit. Spawn also passes
the parent's pane route separately from its semantic identity: worker
`report`/`done`/`ask` and parent `ack`/`resolve` all append first, then use the
same zero-keystroke relay-or-direct signal policy. `formation done` also stays
pending in `status` and `inbox` until the parent runs `formation ack-done <id>`. A dead relay therefore does
not silently remove the badge fallback, and the body never enters a prompt.
One exception to zero keystrokes: the first `ack` or `resolve` of a waiting ASK
types one short `[FORMATION-NUDGE]` line into the local worker's prompt, even
without `--exclusive-input`.
Worker `report`, `done`, and `ask` require the caller's proven pane lock to
match its registry row and the row to name its parent. Exit 8 means the route
check stopped the command before it wrote mail or ASK state. An absent parent
pane with a known parent ID still permits pull-only delivery.
See [Local orders](#local-orders) for the `formation done` check (exit 6).
Subagents sharing a pane can inherit its mailbox identity. They should return
results only to the worker, who alone reports progress and completion. In a
registered Codex worker, differing nonempty `CODEX_THREAD_ID` and
`CODEX_SESSION_ID` trigger exit 8 before mail or status changes. Other CLIs
and shells missing either marker keep the existing pane checks.
The parent pane is discovered by process ancestry only. The controlling-TTY
fallback that #216 added for wrapper processes that break the root-PID chain
was removed in #335: such a caller is refused, so keep the process chain
intact or run the command outside tmux. `TMUX_PANE` and mutable window names
are never proof;
stale/inherited sibling ids are ignored. Spawn from a pane without a valid
locked/legacy identity is refused. A caller outside every pane needs both a
valid `FORMATION_SELF` and a `TMUX` that names a server: spawn then warns and
uses that id as a pull-only parent. Without `TMUX` it exits 8.
`formation status` renders missing/invalid routes as `parent=UNROUTABLE`
without mutating legacy rows. An operator in the intended parent pane can
repair exactly one unambiguous legacy row with
`formation repair-parent <worker_id>`; the command derives the parent from the
verified current pane and its locked identity. It also requires the target
child pane to be live and still carry the worker's locked/legacy identity,
then synchronizes that pane's parent options with an in-place registry update
under the registry lock. Before mutation it writes registry, target-row, and
pane-option preimages below `~/sanada_backup_persistent/` (override with
`FORMATION_PARENT_REPAIR_BACKUP_ROOT`) and prints that recovery path.
Set-option or registry failures roll pane options back; closed/recycled child
panes and mismatched non-null routes are refused. An already exact pane+row
pair is a byte-for-byte no-op.

To hand off live local and remote children, the old lead runs
`formation reparent <old> <new> <worker_id>...` on host 1. Open ASKs and
unread mail follow the selected children, except that order notifications stay
with their original recipients. For prior approval, recovery
after a lead disappears and safe retries, see the
[handoff procedure](skills/formation/remote.md#hand-off-a-lead-with-remote-children-538).

Review work has a separate durable lifecycle. The requester runs
`formation review-request <reviewer-id> <subject>` and retains the printed
review id. Formation sends the id to the reviewer and copies the request to
the requester's manager. The assigned reviewer closes it with
`formation verdict <review-id> <PASS|BLOCK> <summary>`; the verdict is copied
to both requester and manager. `formation reviews --stale-minutes <N>` exposes
unanswered requests directly, so a watcher does not have to infer progress
from mailbox unread counts or pane text.

Lifecycle commands return exit `4` when the row/state is durable but a known
pane could not be signaled. Do not automatically retry `report` or `done` on
that code—the retry would append a duplicate row. For `report`, `done` and `ask`
a missing or unverified pane route is pull-only and remains exit `0`, with
`signal=unavailable` on stderr. The first `ack` or `resolve` for a local worker
without a pane route exits `4`; the answer is stored.

## Migration from legacy standalone formation

If you previously installed the standalone `formation` CLI via `bash <(curl ...)/install.sh`:

```bash
# remove old symlinks
rm -f ~/.local/bin/formation ~/.claude/skills/formation

# install plugin (above)

# the plugin brings the skill; only the CLI needs a link
ln -sfn ~/.claude/plugins/marketplaces/claude-harness/plugins/harness-formation/bin/formation ~/.local/bin/formation
```

New installs use `~/.formation/` runtime state (mailbox/log.jsonl, formation/registry.jsonl). `FORMATION_HOME` can point elsewhere only for callers outside tmux (cron, an operator's terminal); from inside a tmux pane the identity gate reads the registry under `~/.formation/` and refuses a `FORMATION_HOME` that points away from it (#335), so move a legacy runtime dir to `~/.formation/` instead.

## Credential discipline

Same rules as the standalone `formation` skill (see `skills/formation/SKILL.md`):

- Never paste plaintext credentials into messages, briefings, or pane prompts
- `formation msg` / `formation spawn` hard-refuse credential-shaped bodies (exit 3)
- Reference SOPS-encrypted files by path + decrypt command, not value

## Remote access

Claude workers are named `formation-<id>` and can be selected through Claude
Code `/remote-control` (`/rc`). For Codex, run `formation remote-check` to
detect whether the installed CLI exposes its experimental remote-control
command. That command manages a separate app-server daemon and cannot attach to
an existing Formation worker TUI, so tmux and `formation msg` remain the
supported Codex intervention paths.

## Related

- `harness-core` — credential leak scrub + bash command guard hooks (load-bearing pre-req for credential discipline)
- `harness-magi` — three-perspective preflight review (use before spawning workers on high-stakes tasks)
- `harness-rails` — long-run heartbeat + cron watcher (compose with formation R1-R4 long-run rules)
