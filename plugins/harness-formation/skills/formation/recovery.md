# formation — identity gate, delivery internals and recovery

Read with [SKILL.md](SKILL.md). Use this file when a command exits 8, mail
does not arrive, a pane must be registered by hand, or a parent route is lost.

#### Registering a pre-existing pane

When the current tmux pane was not spawned by Formation, or survived an
approved registry reset, register it from inside that pane:

```bash
formation register --cli claude|codex|kimi|grok|agy \
  [--task <label>] [--goal <text>] <id>
```

This command is self-registration only. It requires `$TMUX_PANE` to match both
process-ancestry resolution and a targeted tmux lookup. It fails closed with
exit 2 on a pane mismatch, duplicate ids or panes, inherited `FORMATION_SELF`
mismatch and existing pane identity conflicts, and with exit 8 from a shell
served by a shared Codex daemon (start a hand-launched Codex with
`codex --no-daemon` first) or when `FORMATION_HOME` / `FORMATION_REGISTRY`
point away from the canonical home. Nothing on the pane is changed before
these checks pass. Never substitute untargeted
`tmux display-message -p '#{pane_id}'`; that reports the session's active pane
and can silently register a sibling agent.

Registered panes are always nonexclusive: the row stores
`exclusive_input=false` and the live `@formation_exclusive_input` option is
removed. The row records `relay=DEAD` with
`manual-registration-no-relay`, so delivery uses the zero-keystroke direct
signal fallback. Credential-shaped `--task` or `--goal` metadata is refused
before registry or pane mutation. Registration preserves the existing window
name; locked pane identity remains the routing source of truth. If
`FORMATION_PARENT` and
`FORMATION_PARENT_PANE` are present, register the parent first; both the parent
registry row and locked pane identity must agree. With neither variable,
registration is intentionally `parent=UNROUTABLE` and does not invent a
reverse route. Option-update failure restores every captured option and
appends no row; after fixing the cause, re-run the same id. A different locked
identity remains fail-closed pending inspection and an approved registry reset.
If rollback itself fails, exit 8 reports `PARTIAL REGISTRATION`; inspect the
named pane and registry before retrying.

**Replacing a manually registered pane on the same tmux server.** Closing
the pane leaves its registry row behind. Until you remove it, a new pane
with the same identity lock gets exit 8 from `formation whoami` and
`formation msg`. When Formation confirms the old pane is gone, the refusal
includes both recovery commands.

1. After the old pane closes, run `formation reap <id>` from another
   working pane on that server. The refused pane cannot run `reap` itself.
   If quitting the CLI left the pane open, keep its registration.
2. Once the owner starts the new pane, they run
   `formation register --cli <cli> <id>` **inside that pane** with the
   original ID. For Codex, start `codex --no-daemon` first. Confirm the ID
   and `context=worker` with `formation whoami`.

If the tmux server restarted, pane numbers can be reused. Do not reap the
old ID. See [Troubleshooting](#troubleshooting) for stale registry rows.

### Identity gate (#335)

- **The environment is a claim, the pane is the proof (#335):** a Codex TUI
  normally attaches to one per-user app-server daemon, and every tool shell and
  hook of a later session then inherits the first session's `FORMATION_SELF`,
  `FORMATION_PARENT`, `FORMATION_PARENT_PANE`, `FORMATION_SESSION_ID` and
  `TMUX_PANE`. `formation spawn --cli codex` therefore starts Codex with
  `--no-daemon` (one in-process server per worker), and everything that acts as
  the caller runs an identity gate first, in its own shell: every `formation`
  local identity-consuming verb, `mailbox-send`, the goal
  statusline, the PR receipt hook and `formation-window-status --task`.
  - **Threat model.** The gate stops accidental wrong identity: an environment
    inherited from the shared daemon, a lost registry row, a stale variable.
    It is not a boundary against a worker that deliberately evades it; the
    mailbox is a plain file every worker can append to.
  - The gate has four outcomes, shown by `formation whoami` as `context=`:
    - `operator`: no tmux server is an ancestor of the shell (cron, a plain
      terminal, a job reparented to init). The environment applies. `$TMUX`
      unset is not taken at its word (#400): a worker ran
      `env -i FORMATION_SELF=<parent> formation msg ...` after an exit-8
      refusal and was served as an operator. With `$TMUX` unset the gate still
      walks the ancestry; if it reaches a tmux server it recovers the socket
      (the server's own listening sockets, so `-S` / `-L` servers too, else
      the per-user socket directory, each checked against the server's pid)
      and runs the normal pane proof, or refuses with exit 8 if no socket
      answers. This socket recovery uses Linux `/proc`. On macOS the gate
      checks the server PID, live pane PID, actual parent chain and
      `os.getsid()` values. A missing `TMUX` inside tmux or a conflicting
      `TMUX_PANE` gives exit 8.
      A worker's double-forked job that lost its pane looks the same, so a
      claim to a **registered** id (a row in the local or remote registry),
      through `FORMATION_SELF`, `MAILBOX_FROM` or `--from`, gets exit 8 here
      (#405). The operator overrides it on the command line:
      `formation --operator <command> ...` or `mailbox-send --operator ...`.
      There is no environment variable for it, because a detached job would
      inherit one. Unregistered ids (a cron or headless lead) need no flag.
      The flag has no effect in a pane. An agent never uses it.
    - `worker`: the caller's pane is proven and the registry has a row for
      that pane with the pane's lock. Identity, parent, parent pane and session
      id are all taken from that row; the environment's values are discarded
      together.
    - `pane`: the proven pane has an identity lock but nothing says it is a
      worker (a hook-named lead, an ordinary named CLI pane). The caller acts
      as that lock and nothing else.
    - `lead`: the proven pane has no identity lock at all (a plain shell
      pane). `FORMATION_SELF=<id>` and `--from` apply.
  - `report`, `ask` and `done` require `context=worker` and a parent ID in
    the worker's registry row. An unproven sender or missing parent gets
    exit 8 before any mailbox row or ASK event. A registered parent ID
    without a pane still supports pull-only delivery.
  - For explicit `msg`, a caller carrying worker parent or session variables
    needs a matching worker registration. A target that matches a stale
    inherited parent also gets exit 8 when the registry names another parent.
  - In `worker` and `pane` a contradicting `FORMATION_SELF` is overridden,
    named on stderr and tagged on each row sent
    (`identity_note: "env-claimed:<claimed id>"`), and `mailbox-send --from
    <other>` is refused. Workers never prefix `FORMATION_SELF=` by hand.
    **The `FORMATION_SELF` recovery path needs a pane without an identity
    lock.** From a terminal outside tmux, delivery to a registered local worker
    exits 8. A shell inside a
    locked pane that drops `$TMUX` (`env -i`, `env -u TMUX`) is not outside
    tmux (#400).
  - `pane` and `lead` are findings, never what is left over when a lookup
    fails. They need the registry to parse and to be a list of worker rows, no
    row for this pane and no spawn marker on the pane. In every context one id
    belongs to one pane: a lock that is registered to another pane as well is
    refused (`formation spawn` also refuses to add a second row for a name or
    pane that was registered while it was starting, and closes its pane).
  - Refused with exit 8, nothing sent or read, for every CLI type:
    - `$TMUX` is set and no pane can be established: the process table or the
      tmux server cannot be read, or no pane's own process is an ancestor of
      the shell (an orphaned background job, a wrapper that breaks the process
      chain);
    - the pane is reached through two or more foreign process sessions (the
      shared Codex daemon);
    - the pane's lock cannot be read; the registry is unreadable or not a
      list of worker rows; the pane is a worker pane (spawn marker, or a row
      for the pane under another id) without its matching row; the lock is
      registered to another pane. After an approved registry reset, register
      the pane again;
    - a missing registry file: only standalone `mailbox-send` refuses on it.
      `formation` itself creates an empty registry at start-up (that is the
      bootstrap for the first `register` / `spawn`), so there "missing"
      behaves as "empty": an unlocked pane is a lead, a locked pane acts as
      its lock, and a pane with a spawn marker is still refused. Protection
      against a lost row rests on the spawn marker and the lock, not on the
      file's absence;
    - the caller is in a pane and `FORMATION_HOME` / `FORMATION_REGISTRY` point
      away from the canonical home (a stale variable). The gate reads the
      registry under the home directory from the account database.
    A refused Codex worker cannot be repaired in place: `formation reap` it
    and spawn it again. A hand-launched Codex must be started with
    `codex --no-daemon` before `formation register`.
  - **How the pane is proven.** From the process table: a pane counts when its
    own process is an ancestor of the caller. There is no controlling-terminal
    fallback (#216's was removed). A shell that dropped `$TMUX` inside a pane
    is proven through the ancestor tmux server (#400). Not detected: a shell
    under a tmux server the variable does not name, and a detached job whose
    parent died so it was reparented to init with `$TMUX` dropped: it has no
    tmux ancestor left and lands as an operator, where it can claim only an
    unregistered id (#405). The proof runs once per command.
  - **What the session count shows, and what it does not.** A CLI that owns the
    pane gives a tool call at most one process session of its own; Codex's
    shared daemon adds its own sessions, so two or more foreign sessions
    between the caller and the pane are refused. This rejects the shared
    daemon as it exists in codex-cli 0.167. It is a property of the path, not
    an attribution proof: a shared server that served several panes while
    adding only one session would pass. That residual is why spawn removes the
    shared server with `--no-daemon` instead of relying on the count.
  - Detached jobs: a job with one extra session of its own (`setsid` once,
    `nohup` with the parent alive) still passes. A job behind two sessions, or
    one whose parent has died, is refused; it hands its result to the worker's
    own shell, which reports. The same applies to a `codex exec` child of
    another CLI's tool shell.
  - `formation whoami [--pane]` is the supported way for an agent to ask who
    it is. Do not read `$TMUX_PANE` or `$FORMATION_SELF` for that.
  - The Codex SessionStart hook assigns no identity from a daemon-served
    session; it tells the session to use the identity in its bootstrap message.
  - **Test fixtures.** A test cannot use the canonical home.
    `FORMATION_TEST_FIXTURE=1` together with an explicit `FORMATION_HOME`
    makes the gate read that fixture's registry.
    `FORMATION_TEST_OPERATOR=1` (only with a fixture) lets a test's driver
    process, which talks to the fixture's tmux server or a stub from outside
    its panes, count as an operator. They are a convenience for tests that run
    from a worker's pane. They are not isolation and not a security control: a
    fixture that points at live state reaches it.

### ASK parent recovery

- Parent authorization uses the exact `parent_id` captured by the ASK. If a
  tmux/server recovery changes the lead's fallback identity, the local
  operator can recover without weakening the gate:
  `FORMATION_SELF=<original-parent-id> formation ack <request-id> <summary>`.
  Run this from a plain shell pane without an identity lock (dropping `$TMUX`
  inside a pane does not count, #400). Outside tmux,
  `formation --operator ack ...` works only for a worker without a local
  registry row, such as a remote worker. For a registered local worker it exits
  8 and leaves the ASK open.
  In a pane with an identity lock (a worker, a registered lead, a hook-named
  lead) the claim is overridden with a warning and the ack is judged as that
  pane's own identity.
  Use `formation status`, whose sticky ASK row remains caller-independent and
  shows both `request=` and the stored `parent=` id. Do not treat `lead` as a
  wildcard.

### Repairing a missing parent route

Spawn resolves the parent pane from process ancestry only (the
controlling-TTY fallback of #216 was removed in #335); it never trusts a
possibly inherited `TMUX_PANE`. A pane without a
valid locked/legacy identity cannot spawn. A caller outside every pane needs a
valid `FORMATION_SELF` and a `TMUX` that names a server; that id becomes a
pull-only parent. Without `TMUX` spawn exits 8. `formation status` shows legacy missing
routes as `parent=UNROUTABLE`; from the intended parent pane,
`formation repair-parent <worker_id>` repairs one unambiguous null row
only when the target child pane is live and still owns that worker identity.
It synchronizes the child pane's parent options and the registry row, writes
persistent Sanada preimages first, rolls pane options back on failure, and
prints the recovery path. Closed/recycled panes and mismatched non-null
routes are refused; an already exact pane+row pair is a no-op.

### Delivery mechanics

- **Auto-starts a mailbox relay daemon** (`lib/mailbox_relay.sh`) in the
  background that watches `~/.formation/mailbox/log.jsonl` via inotify and
  sets `@formation_mail_pending` and a display signal for new entries addressed
  to this worker. It sends zero keystrokes into the worker prompt; the worker
  pulls the durable body with `formation inbox`. The relay
  pid is recorded at `~/.formation/formation/<name>.relay_pid`; logs at
  `/tmp/formation_relay_<name>.log`.

### Unread-mail hooks for the parent/orchestrator loop

Two Claude and Codex hooks flag unread mail and pending orders without typing
into a pane. Use [the inbox](SKILL.md#3-supervise) to read the full details.

- `mailbox_unread_advisor.sh` (UserPromptSubmit / SessionStart / PostToolUse)
  injects the unread count as context. The PostToolUse path surfaces new mail
  at the next tool boundary during a long autonomous turn; it probes at most
  every `FORMATION_MAILBOX_ADVISOR_PROBE_INTERVAL` seconds (default 20).
  SessionStart also lists up to ten open or accepted orders and objections
  awaiting your decision, even after you have read all mail. Check the full
  list with `formation orders` before resuming work.
- `mailbox_unread_stop_gate.sh` (Stop) blocks a turn from ending with unread
  mail once per max sequence (#273). It records the block before emitting
  the reason and allows re-entry when `stop_hook_active` is true.
  An OPEN binding order can block once per turn even after the mail
  is read. Requests only use the unread-mail check. Overdue orders and
  recipients reaped by someone else trigger a reminder until the sender runs
  `formation inbox`. Set `FORMATION_MAILBOX_STOP_GATE_DISABLE=1` to disable the gate.

Both fail open silently when the `formation` CLI or a mailbox identity is
absent. These hooks cover busy turns and turn end for mail reminders.
They do not queue a Codex order wake: Stop runs before the rollout records
`task_complete`. The worker's mailbox relay rechecks the queue once per new
`task_complete` for each still-unread open order. An unchanged rollout does
not start that check. A refusal is retried once
at the next completion. An idle local Codex worker can also receive a
parent's [order wake](../../README.md#local-orders) through its verified
thread queue when the order arrives during an idle screen. For ordinary
idle mail use the
[Monitor rail](SKILL.md#idle-wake-rail-arm-a-mailbox-monitor-before-going-idle-282).

### Optional mail nudge and window-list presentation

The normal mailbox signal remains badge-only and sends zero prompt
keystrokes. `formation-mail-nudge` is an exceptional opt-in sweep/watcher for
spawned workers whose latest registry row **and** live pane both carry the
`--exclusive-input` contract. The sweep skips Codex order badges even
when the sender found a busy worker. The relay, not this sweep, rechecks
a Codex order wake on a new `task_complete`. An unchanged rollout does not
start that check. After the configured stale and snapshot-idle
periods it calls the shared `mailbox_inject_nudge` / `tmux_send_submit` path
once for that sequence and reports `receipt unconfirmed`; it never injects the
mailbox body. The shared nudge itself pastes a second time only when the first
neither shows on screen nor starts a turn; a pane still running a turn is
skipped (`result=deferred-busy`) and retried on a later sweep (#809). Only a badge clear/advance or a later
durable row from the canonical worker counts as effect; a pane repaint does
not. If neither is observable after the verification interval, it appends one
fixed-metadata alert to the recorded parent and uses the existing zero-keystroke signal path.
A missing/mismatched legacy parent route is visible and never guessed.
After `FORMATION_MAIL_NUDGE_NO_ATTEMPT_ALERT` seconds (default 300),
`nonexclusive` and `registry-route-invalid` still require inspection.
With both exclusive checks and a valid parent route, an advancing activity
timer or a recent report from that worker after the pending sequence defers
`idle-never-stable`. Without either signal the parent receives one informational
notice per worker and pane until the badge clears, even if its number rises.
This path sends no prompt keystrokes and never marks mail as read.

Use `formation-mail-nudge --dry-run` before a one-shot run or `--watch`.
Neither plugin install nor spawn starts it. Persistent operation requires an
explicit `install-formation-mail-nudge-service install`; its uninstall command
archives the namespaced unit/state. The service installer resolves the
canonical checkout and never records a disposable worktree.

`formation-window-status status` is read-only. Its explicit `apply` journals
the same tmux server's exact global-format and changed-pane preimages;
`--arrange` is separately opt-in. `revert` restores the journal when safe.
The mail-nudge watcher, when running, re-applies the window format for a tmux
server that has no journal (server restarts drop tmux global options, #283);
an explicit `revert` leaves a per-server marker that suppresses this until the
next `apply` or server restart.

### Compacting the ASK event log

`requests-compact` never runs by itself. It keeps the latest valid event of
every request, open or closed, so authorization and repeated `ack` / `resolve`
behave as before. It first saves the whole log to
`$FORMATION_HOME/requests/archive/events_precompact_<time>_<random>.jsonl.gz`; these
archives are never pruned. Superseded and malformed rows remain only there.
It does not touch the mailbox, whose retention is separate.

## Troubleshooting

- **`formation: refusing — body matches credential pattern`**: the
  redaction filter caught something that looks like a secret in an outgoing
  mailbox entry, a `msg` text, or a briefing file. Re-phrase around a SOPS
  decrypt command. Check `~/.formation/mailbox/refuse.log` to confirm which
  channel tripped it.
- **Claude seed submission failed**. Local spawn passes the bootstrap once
  as Claude's initial prompt argument. It never pastes or presses Enter.
  Spawn waits up to 30 seconds for the worker's bootstrap followed by a
  running turn or an empty editor. A report from the same worker session
  also confirms startup if the turn has scrolled away.

  Without confirmation, spawn keeps the pane and registry row, starts the
  relay, prints `seed unconfirmed: check pane <id>` and exits 11. This
  includes a trust, login or approval dialog before the bootstrap appears.
  Check the pane and the worker's reports. Leave any dialog for a human to
  review. Enter could answer the dialog. Do not resend the seed or respawn
  the worker while delivery is uncertain.
- **Kimi seed submission failed**. Local spawn closes the new pane if a
  startup dialog blocks the editor or no supported prompt appears within
  30 seconds. Kimi's project trust dialog is the exception. That screen is
  titled `Trust this project?` and offers `Trust and continue`. Spawn exits 10
  and prints `kimi trust dialog for <dir>`. The pane stays open, it is not
  registered, and the seed is not pasted, so a later spawn does not deliver
  the briefing twice. Answer `Trust and continue` in that pane, or rerun
  `formation spawn --cli kimi --trust-cwd` to send one Enter on that selected
  row for the working directory only. Without `--trust-cwd`, spawn never
  answers the dialog. The flag is local Kimi only; `--host` and other CLIs
  refuse it before a pane exists. `KIMI_CODE_TRUST_WORKSPACE=1` is not used:
  it marks every directory that process opens and does not write Kimi's
  per-directory trust record.
  Run the CLI interactively in the worker directory with the same
  account. Review any folder trust, login or approval request yourself, then
  retry `formation spawn`.
- **Parent `formation inbox` empty but worker claims it reported**: run
  `formation inbox --history` in the parent pane; the row may already be read.
  If the worker's command exited 8, nothing was sent. If `formation status`
  shows `parent=UNROUTABLE`, run `formation repair-parent <worker_id>` from the
  intended parent pane.
- **Stale registry rows after a tmux restart**: pane ids start again at `%0`
  when the tmux server restarts, so a row from the old server can name a pane
  that now belongs to someone else. The identity gate then refuses that pane
  ("worker pane but no matching row"). Do NOT use `formation reap` for this:
  it closes the pane the row names, which is now an unrelated live pane.
  `formation registry-check` lists every row as `ok`, `stale_dead_pane` or
  `stale_pane_reused` without changing anything; `formation registry-prune
  --stale` shows which rows it would remove and `--apply` removes exactly
  those after copying the registry to `registry.jsonl.bak-<time>`. It never
  touches a pane and never removes a row whose pane carries the row's id.
  Both commands work from a refused pane.
- **`formation: REFUSED (exit 8)`**: the identity gate could not prove whose
  shell this is; the message names the reason. For a Codex worker served by
  the shared daemon the inherited identity may be another worker's and it
  cannot be repaired in place: `formation reap` it and spawn it again (spawn
  uses `--no-daemon`). For a lead it usually means the registry is
  unreadable, or the pane's row was lost (register the pane again). A row tagged
  `identity_note` in the mailbox log marks mail whose sender was corrected
  from a contradicting environment.
- **`/rc` attach fails**: confirm the worker's claude started with
  `--name formation-<id>` (`session_name` in
  `~/.formation/formation/registry.jsonl`).
- **A known injected message remains un-submitted, or the pane jumps into
  slash/file "search-mode"**:
  First establish the failure from the injection event and downstream
  activity, not from input-box text in `capture-pane`. A capture cannot
  distinguish an editable draft, a last-input ghost, or an auto-suggestion.
  The dominant cause is the **target pane being in tmux copy-mode** (the user
  scrolled up to read, or a prior action left it there). In copy-mode,
  `send-keys` is consumed by copy-mode, not the app: the submit `Enter` copies
  the selection and exits instead of submitting (message sits un-submitted),
  and a literal `/` from `send-keys -l` opens copy-mode *search* (the
  "search-mode" symptom). A secondary cause is `send-keys -l` itself — typed
  keystrokes race the render tick and embedded newlines in a multi-line
  briefing submit early. `tmux_send_submit` (used by Kimi's initial seed and the
  exceptional `mailbox-send --inject` path) (1) **leaves copy-mode first**
  (`send-keys -X cancel` when `#{pane_in_mode}` is 1) and (2) injects via
  **bracketed paste** (`load-buffer` + `paste-buffer -p`, which reaches the app
  tty even from copy-mode and lands atomically), then sleeps before the submit
  Enter. If you hand-roll an injection: cancel copy-mode, use `paste-buffer -p`
  (not `send-keys -l`), sleep ~0.4 s, press Enter, wait ~0.5 s, then press Enter
  again. The delayed double-submit applies to both Claude and Codex textareas.
  Diagnose with
  `tmux display-message -p -t <pane> '#{pane_in_mode}'` (1 = in copy-mode). If
  your installation pre-dates this fix, update the plugin and refresh the
  `formation` symlink from your plugin install.
- **Mailbox has a new entry but the worker isn't reading it**: the relay
  daemon may have died. Check with `ps aux | grep mailbox_relay | grep
  <worker_id>`. If absent, restart it manually (the lib path is derived
  from `formation` itself so this works regardless of where the repo lives):
  ```bash
  LIB="$(dirname "$(readlink -f "$(command -v formation)")")/../lib"
  STATE="${FORMATION_HOME:-$HOME/.formation}/formation"
  READY="$STATE/<worker_id>.relay_ready"
  PIDFILE="$STATE/<worker_id>.relay_pid"
  rm -f "$READY" "$PIDFILE"
  FORMATION_RELAY_READY_FILE="$READY" \
    nohup bash "$LIB/mailbox_relay.sh" <worker_id> <pane_id> \
    > /tmp/formation_relay_<worker_id>.log 2>&1 &
  PID=$!
  for _ in $(seq 1 40); do
    [[ "$(cat "$READY" 2>/dev/null)" == "$PID" ]] && break
    sleep 0.05
  done
  source "$LIB/mailbox_notify.sh"
  if [[ "$(cat "$READY" 2>/dev/null)" == "$PID" ]] &&
     mailbox_relay_alive "$PID" <worker_id>; then
    printf '%s\n' "$PID" > "$PIDFILE"
  else
    kill "$PID" 2>/dev/null || true
    wait "$PID" 2>/dev/null || true
    rm -f "$READY"
    echo "relay failed to become ready; inspect the log" >&2
  fi
  ```
  A relay restarted this way only sets badges. It sends no `[APPROVAL]`
  alerts, so check `formation status` for those.
  Do not publish the pidfile before the ready marker matches the child PID;
  doing so recreates the startup race where a sender defers to a relay that has
  not anchored its mailbox high-water yet. Tail
  `/tmp/formation_relay_<worker_id>.log` to confirm events are firing. If the
  log shows `mode=polling`, install `inotify-tools` for lower-latency delivery.

## Codex hook check (#528)

`formation spawn --cli codex` registers the worker and releases the
launch barrier before checking the new thread. This includes
[`--host` workers](remote.md#spawn-a-worker-on-host-2). The only initial prompt is
a harmless guard probe and a nonce echo. Formation reads the Codex CLI
thread index and the matching rollout under `CODEX_HOME`. Both results must
belong to that turn and arrive within 60 seconds. Missing or ambiguous
evidence, an approval screen, or either failed control holds the briefing.
The pane stays open, `spawn` returns nonzero and the parent gets one
`[APPROVAL]` row for that attempt. For a remote worker the alert names
the host and its pane. Run the retry on host 1, even when host 2 uses the
same pane number.

Both a retry probe and the briefing go through the cache-safe launcher.
If it refuses a queue preflight or times out waiting for the generation
lock or inventory, the briefing stays pending. Check the deployment and
the launcher version. Once the cache is ready, retry from the original
parent with `formation gate <worker_id>`. An older launcher that lacks
`--formation-queue` also leaves the briefing pending.

1. In the named worker pane, review `/hooks`. Check the installed bundle
   and approve only expected changes. Leave the worker in that thread.
2. From the original parent pane, run `formation gate <worker_id>`.
   Each retry queues a fresh pair. A pass queues the original bootstrap
   and starts the local mailbox relay for local workers. Wait for the
   worker's report to confirm receipt. Queue acceptance alone does not
   confirm a read.
3. If the pane, parent, thread or briefing changed, resolve the mismatch
   before proceeding. For an unconfirmed enqueue inspect the queue and
   worker first. Do not resend the briefing or paste into the pane.

The check uses Codex CLI 0.180.0's `state_5.sqlite`, rollout format and
`codex queue --thread`. Unsupported formats fail closed. This check covers
new spawns. A manual `remote-register` does not check a running thread.
