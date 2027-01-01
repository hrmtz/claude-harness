---
name: formation
version: 0.2.0
description: |
  Spawn a Claude Code, Codex, Kimi, Grok, Antigravity (agy) or Qwen worker in a new tmux pane when
  a task justifies hours of wall time and needs live observability, mid-flight
  redirection, or human-in-the-loop acks. Use this when an ephemeral subagent is
  insufficient: specifically for work where the user wants to tail the worker's
  pane, send follow-up instructions, or approve decisions through the mailbox.
  Claude workers can additionally use Claude Code remote control. Also use
  --cli qwen when the user requests local offload of a short task.
allowed-tools:
  - Bash
  - Read
  - Write
  - Edit
  - AskUserQuestion
---

# formation — peer pane orchestration

A "worker" is a separate Claude Code, Codex, Kimi, Grok, Antigravity or Qwen process running in its own tmux pane,
seeded with a briefing file. Workers are for tasks that earn the cost of a fresh
agent process: **minutes-to-hours of wall time, multi-turn, observable**.

Paradigm comparison:

| | Task tool | formation |
|---|---|---|
| Lifetime | one-shot, returns | persistent pane |
| Observability | result only | user tails the pane live |
| Mid-flight redirect | impossible | `formation order` for tracked local work |
| Remote decision | no | redirect: `formation msg`; close ASK: `formation ack` / `resolve`; Claude TUI: `/rc formation-<id>` |
| Nesting | shallow | worker can spawn its own |

Prefer Task for quick greps, single-file reads and one-shot research unless the
user requests local Qwen offload.

## When to invoke

Reach for this skill when the user says things like:
- "別pane起こして並列で{{長時間タスク}}やってもらえ"
- "worker spawn して {{briefing}} 渡して"
- "formation で {{task}} 走らせたい"
- "Spark の Qwen に {{task}} を任せたい"
- Anywhere the task description implies "hours of work, I want to go do
  something else and check in later / redirect via phone."

## Prerequisites (verify before first spawn)

1. Running inside tmux (`[[ -n "$TMUX" ]]`). If not, tell the user to attach.
2. `formation` is on PATH (symlink the plugin's `bin/formation` into `~/.local/bin`).
3. Python 3, `jq` and `sops` available. Linux uses `flock` and optionally
   `inotifywait` (from `inotify-tools`). The relay polls every second without it.
   [Local macOS workers](../../README.md#local-workers-on-macos) use system
   Bash 3.2 and Perl's descriptor locks. Formation also checks
   `/opt/homebrew/bin` and `/usr/local/bin` for tmux and jq.

## Epic → task → worker

1. The lead owns **one Epic per multi-task project** in the repository's
   native tracker, with a checkbox for each task.
2. **Delegate each task.** The lead reads only workers' `formation done`
   summaries and PR conclusions to decide acceptance, merge order and
   production cutovers.
3. **One task per worker** means one PR or one verification run. After
   `formation done`, the lead reaps the worker and gives the next task
   to a fresh worker with a short briefing and handoff.
4. **At design plateau**, the design worker (Fable or Opus) follows the
   [Epic admission gate](../../../harness-magi/skills/ultramagi/SKILL.md#epic-admission-gate-before-0)
   to open or update the Epic with the design's invariants, non-goals,
   rollback steps and one checkbox per slice. The worker sends the
   Epic number (or the local path if unnumbered) via `formation done` and
   stops so the lead can assign implementation to a different worker.
5. **On long runs**, the worker writes `HANDOFF.md` at an agreed task boundary
   and stops after `formation done`. The lead splits the remaining work into
   new tasks.

## Invocation flow

### 1. Clarify the briefing with the user

Workers cost hours; a vague briefing wastes them. Ask the user for:
- Mission (one sentence: what does "done" mean)
- Scope IN / OUT
- Intent (`why`, `free`, `until`) and decisions that require asking
- Success criteria checklist

If the user's request is already rich enough, skip straight to writing the
briefing file. Otherwise use `AskUserQuestion` to fill gaps. Prefer writing
the briefing under the current project at `./formation/briefings/<id>.md` so
it's version-controlled with the work.

Template: `templates/briefing.md`, resolved relative to this `SKILL.md`.

### 2. Spawn

```bash
formation spawn [--bypass-sandbox|--sandbox] [--trust-cwd] [--cli claude|codex|kimi|grok|agy|qwen] \
  [--model <model>] [--effort <level>] [--orchestrator] [--account <label>] \
  [--exclusive-input] [--task <label>] [--new-window|--split] \
  [--memory-mib <MiB>] [--compact-window <tokens>] <path/to/briefing.md> [worker_name]
```

Each local worker gets an 8192 MiB limit by default (`--memory-mib <MiB>`).

### Reference files

The body keeps the steps needed on every invocation. Read the file in this
directory when its case applies:

- [cli.md](cli.md): memory limits (`--memory-mib`), `--cli qwen`, `--compact-window`
  (`CLAUDE_CODE_AUTO_COMPACT_WINDOW`, `model_auto_compact_token_limit`,
  `GROK_AUTO_COMPACT_THRESHOLD_PERCENT`, `AGY_CLI_AUTO_COMPACT_OVERRIDE`;
  400000 lean / 1000000 standard), `--account`, `formation claude-account`,
  choosing the CLI, `formation pick-reviewer`, `--sandbox`, `--bypass-sandbox`,
  `--trust-cwd` (local Kimi project trust only),
  `--model`, `--effort`, `--orchestrator`.
- [remote.md](remote.md): host 2 workers with `formation spawn --host`,
  `formation remote-register`, `formation remote-ingest`, `formation remote-close`,
  `formation remote-check`, `formation wake`, `formation peek`, and [handing local or remote workers to another
  lead](remote.md#hand-off-a-lead-with-remote-children-538) with `formation reparent`.
- [recovery.md](recovery.md): `formation register`, the identity gate behind
  `formation whoami` and exit 8, `formation repair-parent`, relay, mail nudge,
  `formation requests-compact`, troubleshooting.
- [patterns.md](patterns.md): leases, patterns, nesting, worker memory, and
  long-run rules R1–R4; check
  [which rules apply](patterns.md#applicability) before a long run.

- **Placement defaults to a new tmux window** (isolates the worker's SessionStart
  window-rename from the parent — the ember-tanuki incident); pass `--split` for
  the old split-pane behavior. Claude and Grok receive the bootstrap as one
  positional prompt. Kimi receives a paste. agy uses `-i`.
- **Local and remote Codex workers start with a hook check** (#528, #611). The parent queues the
  bootstrap only after a guard denial and a successful nonce echo in that
  thread. Failure exits nonzero and leaves the pane open. On a
  `class=codex-hooks` alert, review the worker's `/hooks` and approve only
  expected changes. From the original parent run `formation gate <worker_id>`
  to retry a held briefing. See [recovery](recovery.md#codex-hook-check-528)
  and [remote setup](remote.md#prepare-host-2).
- Registers the worker in `~/.formation/formation/registry.jsonl`.
- `--exclusive-input` is an explicit promise that no human or other sender
  will type into this worker's prompt concurrently. It records
  `exclusive_input=true` in the registry and
  `@formation_exclusive_input=1` on the pane. Without that spawn contract,
  `--inject` is refused after the durable row is appended and signaled.
- `FORMATION_SELF=<name>` and `FORMATION_PARENT=<parent_id>` are exported into
  the worker's pane env; the worker uses those to address the parent.
- **The environment is a claim, the pane is the proof (#335).** Every
  identity-consuming verb proves the caller's pane from process ancestry.
  `formation whoami [--pane]` is the supported way for an agent to ask who it
  is; do not read `$TMUX_PANE` or `$FORMATION_SELF`. Workers never prefix
  `FORMATION_SELF=` by hand. Exit 8 and its recovery: [recovery.md](recovery.md#identity-gate-335).
- A mailbox relay daemon starts after admission and sets a badge with zero
  prompt keystrokes; the worker pulls the body with `formation inbox`
  ([delivery mechanics](recovery.md#delivery-mechanics)).

### 3. Supervise

```bash
formation status          # active order tactics, workers, task, age, MCP failures, last report (or last pane line)
formation integration-audit --repo OWNER/REPO  # read-only reconciliation of work, PRs and issues
formation registry-check  # read-only: each registry row vs live panes (ok | stale_dead_pane | stale_pane_reused)
formation registry-backfill [--socket PATH]... [--apply]  # preview legacy tmux bindings before rollout
formation registry-prune --stale [--apply]   # remove only stale rows; dry run without --apply
formation rebind-remote [--apply]  # after a tmux restart: move your remote children to this pane and server
formation inbox           # open orders, objections, replies and unread mail
formation inbox --history # last 50 addressed rows; does not move the unread cursor
formation msg <id> "<x>"  # ordinary information
formation msg --inject <id> "<x>" # exclusive worker only; short pull nudge
formation wake <id>       # fixed nudge for a child or a local peer with unread mail from you
formation peek <id> [lines]  # read-only capture, framed as untrusted data
formation ack <request-id> ["summary"]
formation resolve <request-id> "<summary>"
formation order --why "<purpose>" [--tactic <name>] [--free "<scope>"] [--until 24h|UTC] [--answer-in 30m] [--replaces ord-N]... [--own own-N] [--stop] <id>[,<id>...] "<text>"
formation own add <session> <row-uuid>  # cite an owner input by pointer, prints own-N
formation own show own-N  # check the digest, print the text and its label
formation own export      # append typed Claude input metadata to $FORMATION_HOME/own/typed.jsonl
formation orders [--all]  # current orders and replies; --all includes closed orders and other agents
formation ack ord-N "<my reading>"
formation object ord-N "<reason to wait>"
formation resolve ord-N "<result>"
formation cancel ord-N... "<why>"
formation ack-done <done-id>  # after acting on a DONE; reading the inbox does not close it
formation requests-compact [--dry-run]  # shrink the ASK event log; keeps every request
formation pick-reviewer [--author <cli>] [--count N] [--json]
formation review-request <reviewer-id> "<subject>"
formation verdict <review-id> <PASS|BLOCK> "<summary>"
formation reviews --stale-minutes <N>
formation reap <id>       # end orders addressed to this id, stop relay, close pane, drop row
```

**Local orders (#891).** Send from a registered local pane or a
[lead spawned by a remote parent](remote.md#read-mail-and-ask-the-parent)
whose live spawn record matches its locked ID, tmux server and pane.
Registered local workers and workers spawned with `formation spawn --host`
[answer](remote.md#answer-orders). Hand-registered remote panes, remote
clients without order support and Qwen recipients are refused. The current parent's orders and anyone's `--stop` bind. Other orders are
requests. Give the purpose with `--why` and allowed choices with `--free`.
`--answer-in` defaults to 30m. Set `--until` as a duration from issue (default
24h) or a UTC time (`YYYY-MM-DDTHH:MM:SSZ`). Stops have no default expiry.
Each output line starts
with the order number, recipient and status. Cite the number instead of
relaying the text. `[ORDER ord-N]` in mail is only a notification.

Use `--tactic <name>` with one exact name from the table below. Each order keeps
its own tactic. `orders`, `inbox`, the read-back and SessionStart show it.
`formation status` lists one line per active order with a named tactic.
Omitting the flag leaves the order and its display unchanged.

**Formation tactics** — If no tactic is named, use `みんながんばれ`.
Only the owner or the parent names a tactic, in an order.

| Tactic | Stance |
|---|---|
| ガンガンいこうぜ | Speed first. Proceed without asking and report afterward. Flag concerns in one line and keep going. |
| みんながんばれ | Review and run checks. Ask only before what cannot be undone. |
| いのちをだいじに | Protect quota and context. Claude judges and reviews. A cheaper model family builds. No wide fan-out. |
| いろいろやろうぜ | Explore. Run small trials, measure results and discard trials freely. Nothing reaches production. |
| めいれいさせろ | The owner calls each move. The lead shows options and costs, waits, then does only the named move and returns. |

**Not a tactic** — Even under `ガンガンいこうぜ`, follow project rules, honor stops, protect secrets and get the named person's go-ahead before a production write.
**A tactic never loosens approvals for production, secrets, irreversible deletes or spending.**

**The owner's own words (#891).** `formation own add` stores a pointer to one
input row of a Claude transcript on this host: host, session, row uuid, line,
time, digest and who cited it, never the text. `formation own show own-N`
rereads the row and prints its text and label: `agent` (a Formation nudge or
bootstrap), `typed` (came through the terminal, no program seen typing) or
`unknown`. A changed, missing or truncated row is refused, never guessed.
`--own own-N` on an order shows the recipient the start of the text and its
label, or `not readable here` on another host (a remote recipient gets only the number and host). Credential-shaped text, pasted text and turns from
folders listed in `$FORMATION_HOME/own/excluded_paths` (the owner's copy of
hippocampus's excluded folders) are refused. Without that file nothing can be
cited or exported. Run `formation own export` on the recording host to append
one row per typed input with a UTC timestamp. The private file contains no turn
text. Repeated runs skip previously exported session and UUID pairs.

Read `formation inbox`. Before acting, read back in your own words or object
once and wait. Unanswered orders stay OPEN past both deadlines. Work only
while IN_FORCE, then resolve. For a stop, halt at the next safe point and
ack where you stopped. Ack a cancellation's new number with progress so far.
Neither accepts an objection. The sender or current parent can replace or cancel.
Repeat an interrupted broadcast to repair missing deliveries. An answered
recipient gets a refusal naming the number to replace. Read-backs and results
appear in the sender's next inbox without a new message.
See [examples and cost](../../README.md#local-orders).

New orders and cancellations notify the recipient by mail. An objection
notifies the sender the same way. When the registry and live pane both
confirm `--exclusive-input`, Formation also sends a short pull nudge.
Local Codex workers use their verified thread queue with zero keystrokes.
A parent's order or cancellation can also wake a shared Codex worker
after `done`. Drafts, dialogs, busy turns and uncertain bindings leave the
badge for a later pull. When a later turn completes, that worker's mailbox
relay queues one wake per still-unread open order through the same path.
Idle polls do not start the check while the rollout is unchanged.
A queue refusal is retried once at the next completed turn. A wake already
queued is not queued again, and repeating a command never repeats a sent
nudge. The mail-nudge sweep still does not retry Codex orders. Nothing is
typed into the pane.

On local Claude and Codex workers, SessionStart restores up to ten orders,
including accepted work and objections you need to settle. The Stop hook
can block once per turn for an open binding order or an unseen `overdue` or
`gone` notice. Local `formation done` exits 6 before sending if an order from
your current parent or anyone's stop is still OPEN. Run `formation inbox`
and answer it. Requests use the ordinary unread-mail reminder and never
block `formation done`.

After `inject=skipped`, a registered sender can run `formation wake <id>` once for its unread mail to a local peer. Never use raw `tmux send-keys`.

Peer wake checks the live pane and an empty editor before pasting the fixed
nudge once. It treats a Claude or Codex hint as empty only when the entire
hint is dim and the cursor is visible at the first input cell.
It reports `turn started`, `typed-not-submitted` or `unknown` from the screen.
Leave an unconfirmed nudge alone. Remote wake and all peeks require the parent.

A parent can run `formation wake <id>` for a local child, an active child
started with `formation spawn --host`, or a manual `remote-register` row
whose live pane still matches that row. It types the fixed text
`read formation inbox` and never a message body. It waits out a running turn,
types nothing into a dialog, and reports whether the nudge landed. A stale
tmux server is refused. `formation peek <id> [lines]` is a read-only capture
of that child's pane, framed as untrusted data. `lines` is 1–200; the default
is the visible screen. Both check the pane, the tmux server and the session
id on the child's host.

For a local `formation register` row with a null `session_id`, the socket,
server PID and pane must match the live server. The parent can use both
`wake` and `peek`. A registered peer can use `wake` once for unread mail it
sent. Peer wake also requires the pane's identity lock and CLI to match
the row and the editor to be idle and empty.

A missing socket or pane, a malformed or different server pid, or a malformed
session id is refused with its own message (`socket absent`, `pane absent`,
`server pid is malformed`, `server pid differs`, `row has no session id`)
and nothing is typed. A spawned local row
still requires its session id on the pane. A remote manual row uses the same proof as
`remote-close --kill`: the pane id, `remote_server_pid` and
`remote_session_id` must match the live pane. A mismatch is refused and
nothing is typed. A legacy manual row that never recorded those two fields
cannot be woken. Peek of that row is allowed only when the remote tmux
server was already running at `registered`, the same clock rule as `--kill`.

For `report`, `done`, `ask`, `msg`, `order`, `object`, `cancel`, `ack`, `resolve`, `review-request` and
`verdict`, use `-h` or `--help` to print usage without sending (exit 0).
An empty body, a lone option or a body starting with `--` gives a usage
error (exit 2). Put `--` immediately before the body to send option-like
text literally, as in `formation msg <id> -- "--help"`. Omitting the
optional ASK `ack` summary still sends the default acknowledgement. An `ord-`
number always requires a reading.

**DONE needs its own acknowledgement (#274).** `formation done` records a
pending completion bound to that mailbox row. Reading the inbox moves the
cursor and clears the badge, but the DONE stays listed as
`!! DONE_UNACKED id=done-<seq>-<checksum>` in `formation inbox` and
`formation status` until its parent runs `formation ack-done <done-id>`.
Acknowledge it after you have acted on the completion. Newer mail never clears
it, repeats change nothing, and the worker gets no message. Reaping a worker as
its parent also closes the DONEs of that worker session and prints their ids.
If a DONE cannot be recorded, `formation inbox` prints the mail, exits 1 and
leaves it unread.

`[PANE CLOSED]` in `formation status` marks a registry row whose pane is gone
without a reap. The text after it is the last report, not a current state.
After closing a manually registered pane, run `formation reap <id>` from
another pane on the same running tmux server. When the owner starts the
new pane, they run `formation register --cli <cli> <id>` from inside it.
See [registration and recovery](recovery.md#registering-a-pre-existing-pane).

For `mcp=failed:<servers>`, ask the owner to check `/mcp` in that Claude pane.
`mcp=-` means no recorded failures were found for a session with dial records.
`mcp=?` means unknown, including remote and non-Claude workers.

#### Status text is not state (#288)

The end of a worker line in `formation status` is its **last report string**. A
worker that reported "waiting for ACK on X" shows that text until it reports
again, even after every ACK for X has arrived. Never derive a pending, granted
or released state from it, and never repeat it on a timer as if it were current.

Leases and other requests between workers are decided from mailbox rows, not
status text: see [patterns.md](patterns.md#leases-between-workers-288).

When `formation status` or a `formation-relay` message shows `[APPROVAL]`,
inspect the named worker pane. Known Codex trust and approval dialogs,
the Codex model-switch dialog after a content-filter hold (`class=codex-model-switch`:
choose in the pane; switching models is an owner decision), Claude tool approvals and Kimi confirmations can block a worker before
it can ask. The alert is advisory. Never send blind keystrokes or infer
approval from it. The relay sends one notice per visible dialog class,
and can alert again after the dialog clears.

Whenever you return to idle in the lead pane, call `formation inbox` before
continuing — the worker may have asked a question or reported completion.

Claude hooks also surface unread mail at prompt, tool and stop boundaries
([recovery.md](recovery.md#unread-mail-hooks-for-the-parentorchestrator-loop)).

### Idle-wake rail: arm a mailbox Monitor before going idle (#282)

A fully idle Claude parent gets no new turn from a mailbox badge. The
event-driven wake uses the Claude `Monitor` tool plus
`formation inbox --follow`, which streams one bounded metadata line per batch of new
addressed mailbox rows (single-row metadata or batch count/maximum sequence —
never the body), touches
neither cursor nor badge, and rides the same inotify+timeout discipline as the
relay. Each emitted line becomes a task notification that starts a turn even
while the session is idle — zero keystrokes into any pane, and the event is
machine-tagged as a notification, never as user speech.

**A Claude lead/orchestrator that spawns workers MUST arm this once, right
after the first spawn:**

```
Monitor({
  command: "formation inbox --follow",
  description: "formation mailbox (self)",
  persistent: true, timeout_ms: 3600000
})
```

**Arm it unfiltered, workers included.** Never pipe `--follow` through
`grep`/`awk`: every line is already a doorbell, and the body (where PASS/BLOCK,
ASK text and so on live) is never in the stream, so a body-word filter can
match nothing and the wake silently dies (#390: a worker missed a PASS verdict
this way, twice in one session). Each single-row line carries
`kind=<ASK|VERDICT|RESOLVE|DONE|REVIEW|...|MSG>` and, for verdicts,
`verdict=<PASS|BLOCK>`; batch lines carry `kinds=` / `verdicts=`. They come
only from the CLI's leading `[KIND ...]` marker, bounded to `[A-Z-]`, so they
are routing hints, not trusted content.

Rows already pending at arm time collapse into one `pending=N` startup event,
so arming late cannot silently skip mail. On wake, pull with
`formation inbox` as usual — the event line is only a doorbell. Stop it with
`TaskStop` when the last worker is reaped. Codex leads can run
`formation wait` in the background.

Keep one Monitor per lead, not one per worker. After a notification, drain the
inbox once and act on the batch. Do not interleave unchanged `formation status`,
`formation inbox` or `capture-pane` polling while the Monitor is armed. A user
status request, a stalled job, or a required verification is still a reason to
inspect current state. ASK/DONE messages remain in the inbox until the normal
pull consumes them; batching does not acknowledge an ASK or a DONE.

The stream does not depend on the worker's relay: it reads the mailbox from the
parent's side, so a DONE from a worker with `relay=DEAD` still arrives (#273).
Its start line also carries `unacked DONE=N`, so a restarted stream still shows
completions that were read but not acknowledged. While tmux is reachable it prints one line when a child's pane
closes without a reap, within about 30 seconds.

For local orders you sent, `--follow` also reports unseen `overdue` and
`gone` notices. A lead verified through its remote spawn record also
gets `read` and `resolved`. The stream checks at startup and every 30 seconds
or on the next poll. It reports each order number and reason once. A batch
names up to eight pairs and counts the rest. Run `formation inbox` to see
all of them and mark them seen.

#### One-shot wait: `formation wait` (#833)

`--follow` never notices a child that simply stops sending. For that, run
`formation wait [--silent-after 60m]` as a background task (Claude Code
`run_in_background`). It blocks, then prints one line and exits when:

- unread mail for the caller exists, including mail that arrived before the
  wait started (`wait: mail unread=N through_seq=S from=...`). A review or
  verdict copy does not count when the body starts with `[REVIEW-COPY ` or
  `[REVIEW-COPY]`, or the same for `VERDICT-COPY`. A marker quoted later in
  the body still counts. A forged marker at the start is still ignored, the
  same limit as the doorbell kind hint (#390);
- an order or cancellation you sent is past its answer deadline
  (`wait: orders ord-12 overdue`) or someone else reaped its recipient
  (`ord-12 gone`). Read-backs and resolutions also wake a lead verified through
  its remote spawn record. Replacements by the parent and expiry of accepted
  orders do not wake you.
- an active direct child, local or remote, has sent no row for the given time
  (default 60m; `90s`, `2h` also work; a bare number means minutes)
  (`wait: silent child=<id> for=<min>m last_mail=<ts|none>`). Silence counts
  from the start of the wait when the child's last row is older. Reaped local
  children, closed remote children, children now under another parent, and
  children whose last row is their DONE are not reported.

Its exit is the task notification that wakes an idle lead. It reads stored
mail on every poll, never moves the cursor or clears a badge, and types into
no pane. Pull with `formation inbox` (or check the silent child), then start
the next wait. Only a normal inbox pull consumes order notices. The poll
interval is `FORMATION_WAIT_INTERVAL` seconds (default 30). Both wait and
follow scan the order ledger at most once every 30 seconds per process.
A caller whose parent is on another host (`FORMATION_REMOTE_DIR` set) also
ends the wait on the parent's mail; see [remote.md](remote.md).

### 4. Worker-side (what the worker pane should do)

Drop these patterns into the briefing so the worker knows its own protocol:

- Every ~30 min or at logical checkpoints:
  `formation report "<1-line status>"`
- When a decision exceeds its boundary:
  `formation ask "<question>"` — creates a durable opaque request id, marks
  the worker `WAITING_PARENT`, writes the ASK to the lead's mailbox, and
  non-destructively signals the parent pane recorded at spawn.
  Use `--next-state READY_TO_MERGE` (or another uppercase state) when a
  resolution should transition somewhere other than `RUNNING`. The lead must
  close it with `formation ack <request-id> [summary]` or
  `formation resolve <request-id> <summary>`; an ordinary `formation msg`
  does not clear the ASK. The answer arrives as a mailbox row plus one short
  `[FORMATION-NUDGE]` line typed into the local worker's prompt.
- If a tmux/server recovery changed the lead's identity, close the ASK as in
  [ASK parent recovery](recovery.md#ask-parent-recovery). Do not treat `lead`
  as a wildcard.
- Before spawning a reviewer for your own work, run `formation pick-reviewer`.
  Use `--cli claude --account <label>` for `claude@<label>` and
  `--cli <provider>` for the other results.
  Send the assignment to the worker id with
  `formation review-request <reviewer-id> "<subject>"`. The reviewer must
  answer with `formation verdict <review-id> <PASS|BLOCK> "<summary>"`.
  Formation copies the verdict to both requester and manager. A free-form
  report does not close the review request; unresolved work remains visible
  through `formation reviews --stale-minutes <N>`.
- **Reading the delivery line. Never re-send on the strength of it.** Every
  `msg` / `report` / `done` / `ask` prints one of four outcomes. Three of them
  mean the send is finished and the body is durable either way — a re-send only
  duplicates a long verdict and forces the recipient to de-duplicate it:

  | Output | Meaning | Your move |
  |---|---|---|
  | `signal=relay-owned … receipt=unconfirmed recipient_activity=unknown` | The recipient's relay owns the badge write. The row is durable, but inbox read is not proven. | Do not re-send. If urgent, inspect status or the explicit stall watcher. |
  | `signal=sent-directly … receipt=unconfirmed recipient_activity=unknown` | The sender set the badge itself. The row is durable, but inbox read is not proven. | Do not re-send. If urgent, inspect status or the explicit stall watcher. |
  | `signal=unavailable … receipt=unconfirmed recipient_activity=unknown … pull required` | No usable route. The row is durable; the recipient will see it when it reads its inbox. | Tell a human if it was urgent. Do not re-send. |
  | `FAILED (exit 4): receipt=unconfirmed recipient_activity=unknown` | The pane could not be signaled. Row still durable, but no badge appears. | Report the failure. Do not re-send the body. |

  If you believe a message was lost, check `formation inbox --history` or ask
  the recipient — do not put the same body in the mailbox twice.
- On completion:
  `formation done "<summary>"` — durable mailbox append, a pending completion
  that the parent closes with `formation ack-done`, and the same
  zero-keystroke parent signal. `formation report` uses this route too.
  A worker shown as `parent=UNROUTABLE` is repaired from the intended parent
  pane with `formation repair-parent <worker_id>`
  ([recovery.md](recovery.md#repairing-a-missing-parent-route)).
  If `report` / `done` / `ask` / `ack` / `resolve` exits `4`, its row or
  semantic transition is already durable but a known pane could not be
  signaled. Do not automatically resend `report` or `done` (that would append
  duplicates); the recipient will still pull the row with `formation inbox`.
  For `report`, `done` and `ask` a missing or unverified pane route degrades to
  pull-only exit `0` with `signal=unavailable`. The first `ack` or `resolve`
  for a local worker without a pane route exits `4`; the answer is stored.

### 5. Remote intervention path

For a Claude worker, from phone / web / another machine:
```
/remote-control formation-<worker_id>
```
Attaches the remote client to the worker's session. The user can type
directly at the worker's prompt — no separate injection mechanism.

For Codex, Kimi, Grok or agy, use `formation msg <worker_id> "..."` or attach to
the tmux pane. **Never hand-roll a raw `tmux send-keys` nudge**: prompt state
read from `capture-pane` is UNKNOWN. Exclusive-worker injection and Codex:
[remote.md](remote.md#codex-remote-control-and-prompt-injection).

## Credential discipline (mandatory)

**Never paste plaintext credentials into a formation message, briefing, or
pane prompt.** The mailbox is plain-text jsonl that persists indefinitely;
a leaked key lives there forever and shows up in every `tail`.

- Credentials live in SOPS-encrypted files (`*.enc.yaml`, `*.enc.env`).
- Agents reference them by path and command, not by value:
  - ✗ `formation msg worker-1 "use key sk-abc123..."`
  - ✓ `formation msg worker-1 "decrypt with: sops exec-env config/secrets.enc.yaml '<cmd using \$openai>'"`
- `formation msg`, `formation report/done/ask` (mailbox), and `formation
  spawn` (briefing file content) all run the same credential pattern check
  and **hard-refuse with exit 3** on match. Patterns covered: `sk-*`,
  `ghp_*`, `AKIA*`, `*_API_KEY=...`, PEM private keys, long JWTs, etc. The
  refusal is logged to `~/.formation/mailbox/refuse.log` (timestamp,
  channel, from-id and context such as the recipient or a file path; the body
  itself is NOT logged).
- If you hit the refusal, re-frame the message around a SOPS decrypt
  command — do not try to work around the filter by splitting the secret
  across messages or base64-encoding it.
- Briefings that require a secret should reference the encrypted file and
  the decrypt command, not embed the secret.

If SOPS is not yet set up for the project, stop and ask the user to do
`sops --encrypt` before continuing — do not fall back to plaintext.

## Design invariants

- **Memory MCP is shared** between lead and workers. Workers must namespace
  their writes under `formation/<worker_id>/` to avoid stomping lead entries.
  See [patterns.md](patterns.md#memory-namespace-detailed) for the canonical
  filename convention and worked examples.
- **CWD is inherited.** Local workers run in the same working directory as the
  lead pane. A `--host` worker runs in the directory set for that host.
- **Sanada and Matsuoka** protocols (backup-before-destructive, no-retreat)
  live in global `~/.claude/CLAUDE.md` and apply to all panes automatically.
- **Observer privilege**: the user can `tail -f ~/.formation/mailbox/log.jsonl`
  to watch all formation traffic. Never encrypt the mailbox itself — the
  redaction filter + SOPS discipline is what keeps secrets out of it.

## Nesting: fan out with subagents, not panes

Only the pane owner uses Formation. Tell each subagent to return its result
directly to the worker and skip all Formation commands, including the
bootstrap acknowledgement. Subagents can inherit the pane and mailbox
identity. A child's `done` can make the whole worker look ready to reap.
Collect all results and verify the full mission before sending `formation done`.

Trunk → formation pane (the few peers the human watches); branch → subagent.
Detail: [patterns.md](patterns.md#nesting-trunks-and-branches).

## Anti-patterns

- Spawning a worker for a task under 10 minutes without a local offload request.
- Briefings that say "figure it out" — specify the success criteria.
- Pasting any credential value into a message. See the discipline section.
- Workers writing to Memory MCP without the `formation/<id>/` prefix.
- Using `formation msg` to dump a multi-paragraph new briefing — re-spawn a
  fresh worker with a new briefing file instead.
- **Nesting formation panes for a worker's own fan-out.** A worker's child
  tasks belong in subagents (Agent/Task tool), not new panes — see "Nesting"
  above. Every nested `formation spawn` costs the human a pane; reserve it for
  children they genuinely need to watch or steer.
