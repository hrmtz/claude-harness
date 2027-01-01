# Formation orders (#891)

Status: revision 4, after review round 3. Slices 1 to 6 are in.
See [local orders](../../plugins/harness-formation/README.md#local-orders) for slices 1–3 and 5,
[remote answers](../../plugins/harness-formation/skills/formation/remote.md#answer-orders) for slice 4,
and the [optional typing record](../../plugins/harness-formation/README.md#optional-typing-record) for slice 6.

An order between agents arrives, is understood, and dies when it is cancelled, without the
owner carrying messages.

## 1. The idea

1. **At any moment at most one side owes the next move.** Read-back, objection, cancellation and
   expiry are moves in this one game. The side that owes is woken. Section 7 covers sender alerts.
2. **The ledger holds the order. The mail is only the doorbell.** A mail row says `[ORDER ord-12]` and
   nothing else. The text is read from the ledger at the moment of reading. A void order therefore
   cannot be shown as valid by an inbox, a history view, an old client or a replay.
3. **The ledger stores what a named agent did. The clock and the registry are applied when someone
   looks.** Overdue, expired and "void because replaced" are computed. No process runs for them.
4. **Another agent ends an order in one way: with a newer order that names it.** A cancellation is
   such an order, and its text is "stop this".

## 2. What the mailbox shows

48 hours before 2026-12-26 11:51 JST, chichibu, read only. "Lead" = an id without a parent, or one
that is a parent or received an ASK or DONE. 770 lead-to-lead rows; 730 without 40 review copies.

| Measured | Result |
|---|---|
| Random sample of 120 (seed 891), classified by hand by one reader | 38 orders, 12 requests, 70 information |
| Orders in the sample whose sender is the recipient's registered parent | 8 of 38 (all 730: 50 mails) |
| Time to the recipient's next mail to anyone | median 4.4 min, p90 92 min, over 30 min 148, never 7 |
| Same closing text to two or more leads within a minute | 223 mails in 69 groups |

- **"Only the direct parent can give an order" covers a fifth of the real orders.** Most leads are
  registered by hand and have no parent. The rule stays, but a request is tracked exactly like an
  order. Only its force differs (section 5).
- Broadcasts are normal, so one command addresses several recipients. A read-back leaves a locally
  registered sender waiting.

## 3. State machine

```mermaid
stateDiagram-v2
    [*] --> OPEN: order
    OPEN --> IN_FORCE: ack (read-back)
    OPEN --> OBJECTED: object
    OBJECTED --> IN_FORCE: ack
    IN_FORCE --> OVER: resolve, or until passed*
    OPEN --> OVER: replaced*, ack of a cancel
    OBJECTED --> OVER: replaced*
    IN_FORCE --> OVER: replaced*
    OVER --> [*]
```

`*` = computed on reading, not stored. Any state also goes to OVER when the recipient is reaped.

| State | Who owes | Meaning |
|---|---|---|
| OPEN | recipient | Not answered. The recipient must not start on it. |
| IN_FORCE | nobody | Read back, valid until `until`. |
| OBJECTED | sender | "Wait, because ...". Once per order. The sender replaces or cancels. |
| OVER | nobody | Done, replaced, expired, or recipient reaped. Final. |

- **An unanswered order does not expire.** After `--answer-in` it is marked overdue and the sender is
  told, but the recipient still owes the answer. Ignoring an order never frees anyone from it. An
  `ack` after `until` is recorded and says that the order is over.
- **A cancel is an order of kind `cancel`.** It has no `until`. Its `ack` says what was already done and
  ends it. It cannot be cancelled; a new order that replaces it says what holds now. So a recipient
  that accepted something always learns that it is dead, also after several replacements in a row. The
  inbox names every accepted order that died through the new one.
- **A stop or a cancel cannot be objected to.** The recipient obeys and says its doubt in the `ack`.

ASK, DONE and review requests are the short form of the same rule: one side owes, one answer ends it
(OPEN to OVER). They keep their code and files.

## 4. Commands and storage

New: `order`, `object`, `cancel`, `orders`. Reused for `ord-` numbers: `ack` and `resolve`.

```
formation order --why <purpose> [--tactic <name>] [--free <what you may decide>] [--until 24h|<UTC time>]
                [--answer-in 30m] [--replaces ord-N]... [--own own-N] [--stop] <id>[,<id>...] <text>
formation ack ord-N "<how I read it>"
formation object ord-N "<wait, because ...>"
formation resolve ord-N "<result>"           only after ack
formation cancel ord-N... "<why>"            sends the cancel order to each recipient
formation orders [--all]                     what I owe, what holds for me, what came back to me
```

- **Own log, same format.** `~/.formation/orders/events.jsonl` with its own lock. Rows have the ASK event
  shape, so the snapshot and append functions of `lib/requests.sh` work with this path. Compaction
  also needs `FORMATION_REQUEST_LOCK` and `FORMATION_REQUEST_DIR` switched; no slice offers it yet.
  A separate file is needed: the existing `ack` lets the row's `parent_id` close any request,
  `reparent` rewrites `parent_id`, and one malformed row would stop every ASK.
- **Number.** `ord-N` counts up in this log, one per recipient. With several recipients, each
  `--replaces` applies to the recipient that the old number was sent to. A number that fits none of
  them refuses the command.
- **Ledger first, then the doorbell.** The doorbell uses the mailbox's existing `msg_id` rule and cannot be
  written twice. An interrupted broadcast is completed by repeating the command.
- **An equal command never makes a second order silently.** Equal means sender, recipient, text, why,
  free, until as typed, stop, replaces, owner citation and tactic, judged per recipient.
  If the first is still OPEN, the same number comes back and a missing doorbell is added.
  If it was answered, that recipient is refused and the message prints the number to name
  with `--replaces` in order to give it again.
- **An order has at most one successor.** `--replaces` may name an order that was resolved or has
  expired, but not one that was already replaced. `cancel` may only name one that is not over.
- `--why` is required. `--until` defaults to 24 hours. A stop has no default end.
- `ack` branches on `ord-` before the existing default text "acknowledged" is filled in. Empty text and a
  copy of the order are refused. The reading stays in the ledger after `resolve`; a second, different
  reading is refused. A repeated answer prints the present state, so an `ack` of a void order fails.
- `formation msg` does not change. Information stays a message.

## 5. Who may do what

| Move | Allowed for |
|---|---|
| order | a registered local sender or a verified lead with a remote parent, to a registered local worker |
| ack, object, resolve | the locally registered recipient |
| replace, cancel | the sender, or the recipient's current parent |

`FORMATION_SELF` from the environment does not count. A locked pane without a local row may send,
replace, cancel and view orders only if the live remote spawn claim on that host matches the locked
id, spawn UUID, tmux server pid and pane (#917). This lead needs a local recipient row even for a
cancel. Locally registered senders may still cancel after the recipient's row disappears.

**The id is the actor.** A lead that registers again under its id keeps its orders and
duties, because its context may still hold them. `reap` ends what was addressed to the worker, so a
later worker with that id starts empty. It removes the registry row only after the ledger is written,
both under the orders lock. An id with open orders cannot be given to a worker that has no way to
answer; `remote_check_inherited_work` already does this for ASKs. Claude subagents are refused by a PreToolUse hook on
`agent_id`, Codex subagents by the existing identity gate and, on another host, by the client.

**Force is computed, not claimed.** An order *binds* when its sender is the recipient's parent in the
registry now, or when it is a stop. Everything else is a request, whatever its text says.

| | Binding order, stop | Request |
|---|---|---|
| Tracked, replaceable, reported back | yes | yes |
| Turn end while OPEN | blocked once per turn | the existing unread gate, once |
| `formation done` while OPEN | refused, exit 6 | allowed |

- **Stop** is open to everyone. The recipient stops at the next safe point and says where in the `ack`.
  The sender or the parent lifts it with `cancel`. A recipient that resumes on its own must `resolve`
  it with a reason.
- **After a change of parent** the old parent's open orders are requests. The sender in the ledger never
  changes. The new parent can replace them.
- **Orders outlive their sender.** Reaping a sender changes nothing for its recipients. The recipient's
  parent, or the recipient's own `resolve`, ends them.

## 6. What the recipient sees

- **Inbox.** A section above the mail, like UNRESOLVED ASK today, shows every OPEN order in full until it
  is answered: number, sender, `order`, `request` or `stop`, why, free, until, and the possible answers.
- **Tactic (#960).** A named tactic stays with its order and read-back across inbox pulls and
  SessionStart. `formation status` shows the headings of active orders with a tactic. The name has
  no effect on the order's force or any approval.
- **After a context cut.** SessionStart prints open orders and those in force, one line each, at most ten
  and a count. An order in force shows its read-back and "may be done already: check, then resolve".
- **At the end of a turn.** The Stop hook names the open numbers.

The hooks run for local Claude and Codex workers. No formation hook was found in the Kimi and Grok
configuration; there, the inbox section and the refusal of `done` are the gate. Tool calls are not
denied: a wrong refusal would stop all work. Qwen workers have no way to answer, so `order` to them is
refused.

## 7. Waking and telling the sender

`order` rings the recipient. `object` rings the sender, whose move it is, with the same `[ORDER ord-N]`.
Every CLI gets it the way it gets mail today: badge, unread hooks, `wait`, Monitor, mail-nudge. An
objection stays in the sender's inbox and SessionStart list until it is settled.
If the registry and the live pane both say `--exclusive-input`, Formation also sends a pull nudge.
Local Codex workers receive it through the spawn thread's native queue. A parent's order or
cancellation can also wake a shared Codex worker this way (#946). The sender checks for an idle
worker once per new doorbell, and that result is remembered per recipient. A wake already queued
for the worker does not suppress the objection wake for a different Codex recipient. If the queue
refuses, or the worker is mid-turn, that worker's mailbox relay queues one wake when its rollout
grows and the new tail is a `task_complete`. A refusal is retried once, at the next completed
turn, and then left alone. An unchanged rollout does not start that check. `formation-mail-nudge`
does not retry a Codex order wake. Nothing is typed into the pane.

**The rest comes to the sender from the ledger, as one list, without mail.** It covers cancels too. The
sender's `inbox` prints each pair of number and reason once and records the printed pairs in
`~/.formation/orders/seen.<id>`.

| Reason | Ends `wait`, printed by `--follow`, named by the Stop hook |
|---|---|
| overdue; recipient reaped by someone else | yes, until shown once |
| read back, resolved | `wait` and `--follow` for leads verified through the remote spawn claim only (#917) |
| replaced by the parent | no, waits for the next `inbox` |

**This changes the epic's order for shared panes.** It asks to wake first and then to tell the sender.
Nothing is typed into a pane where the owner may be writing, because the nudge would be pasted into a
half-written line and submitted. `formation wake` does not check for that, so it is not part of this flow.

**An idle lead running neither `wait` nor Monitor can still miss an objection on a shared pane.**
The sender learns it after 30 minutes. The remedy is on the recipient's side: keep one `wait` running.
30 minutes is a starting value: 148 of 730 mails would have passed it.

## 8. Invariants

1. An order exists only if the ledger has it. Text that looks like an order is a message.
2. No mail contains the text of an order, so none can present a void order as valid. An order has at
   most one successor.
3. OVER is final while the host's clock moves forward.
4. An accepted order ends for a living recipient by its own `resolve`, by the printed `until`, or by a
   newer order that it must answer.
5. Silence never frees the recipient and never hides from the sender.
6. Only the recipient's id answers. Only the sender's id or the current parent replaces.
7. Force comes from the registry at reading time, never from the text.
8. All moves are serialised by one lock, and the loser of a race is told why.
9. The side that owes is woken. The sender also gets the alerts in section 7.
10. The host that holds the ledger has the only clock.

## 9. Failure cases

| Case | What happens |
|---|---|
| Recipient without relay, or dead pane | The sender signals the pane directly; unanswered, it becomes overdue. |
| Context cut; lead restarted with the same id | SessionStart prints its orders. |
| Lead restarted, new id | Orders to the old id become overdue or stay in force there. The senders send again. |
| Row pruned, id given to a different agent without `reap` | It inherits the orders and sees whose read-back they carry. Accepted. |
| Other host | A worker spawned with `--host` reads and answers through its client. Hand-registered panes and clients without support are refused at `order`. |
| Two orders at once, same parent | Both stand. The recipient objects to one and names the other. |
| Two senders disagree | At most one is the parent. The recipient sees both and objects. |
| Cancel before the order was read | The inbox shows the cancel and the void number, not the old text. A late `ack` of the old number is refused and names the new one. |
| Crash or failed write while sending | Recipients written so far have a complete order; repeating the command does the rest. |
| Order races with `done` | A stop that arrives just after the check stays OPEN; its sender sees overdue or gone. |
| Handover (`reparent`) | Orders and doorbells do not move. |
| Clock steps back across `until` | An expired order can look valid for that time. Accepted. |

## 10. Threat model

Outsiders and theft are out of scope. In scope is an agent that misreports, by mistake or invention.

| Cheapest false move | What stands against it |
|---|---|
| "The lead ordered X" in a message | No number, so no order. `formation orders` settles it. |
| Claiming another sender | Proven pane with a matching local registry row or live remote spawn claim. |
| A subagent answers for its lead | Refused for Claude and Codex. Not for Kimi, Grok and agy. |
| Empty or copied read-back | Refused. |
| Careless or wrong read-back | Recorded and shown to the sender below the text. Not caught by machine, and not before the recipient starts. |
| Acting before the answer | Not prevented and not visible in the ledger. |
| Writing the ledger, the typing record or a witness row by hand | Not prevented and not detected. The agent's own transcript shows the command. |

## 11. Prototype and replay

A throwaway prototype uses the unmodified `lib/requests.sh` in a temporary `FORMATION_HOME`. 75 checks
pass: all transitions, races, crash and resend, reap of either side, id reuse, compaction under the
right lock, untouched ASKs, and the ledger counterexamples of all three review rounds. It handles one
recipient per command; broadcasts are tested in slice 1.

The Codex episode was replayed by number, time, sender and recipient (19 mails, 40891 to 41230), on the
assumption that each mail names its predecessor and every recipient answers. 11 of the 19 end void
and 8 hold; all 8 say "open". In the real inboxes all 19 look valid.

**What it does not solve:** for 13 minutes (41107 to 41157) one lead's "open" stood beside another
lead's "closed". Both are shown; the machine does not choose. The cause was relaying: a lead repeated
another lead's order under its own name. The documentation will say: name the number, do not relay.

**Cost.** Computing the view of 4,618 orders (5.7 MB, half of them replacements) took 0.4 to 0.5 s, so it
runs at most every 30 s in `wait` and `--follow`, and never after tool calls. Text per order beyond the
order itself is about 150 tokens, estimated as characters divided by four. The larger cost is a model
response: `ack` is one command, which can share a call with the next step, and a forgotten answer costs
one blocked stop. Slice 1 measures both on synthetic transcripts, with a limit of 250 tokens and one
extra response.

## 12. The owner's own words

Purpose: cite what the owner said by number instead of quoting it, and let hippocampus tell the owner's
words from agent text. This part is independent of sections 3 to 9.

**What the transcript knows.** In 744 Claude transcripts, harness notices carry their own `origin`, but 270
Formation bootstraps and 236 nudges are stored as `origin: human`, exactly like the owner. Input sent
while the agent works is often not a user row but an attachment of type `queued_command` (1,891 of them).

**What tmux knows.** On a private tmux 3.4 server, the hooks `after-send-keys` and `after-paste-buffer` fired
when a program typed into a pane, named the pane, and stayed silent for keys from an attached client.
The owner's mouse clicks and copy mode fire them too, with the flag `-M` or `-X`; such rows are ignored.

**One file of facts, one label on reading.** The tmux hooks append time, server, pane and flags, never the
text. Formation's UserPromptSubmit hook appends a witness row to the same file: time, server, pane,
session, digest, `prompt_id`, whether both tmux hooks were in effect, whether a pipe or
`synchronize-panes` was on, and whether the CLI was started with this prompt. One function joins them
with the transcript by `promptId` and digest.

| Label | Rule |
|---|---|
| `agent` | The whole input is one Formation nudge or bootstrap |
| `typed` | The transcript says human, the file holds clean witness rows of this input and of the previous one in the pane (a task notification between them is skipped: the CLI adds it, not the pane), no program row stands between them or within a few seconds after, and the file goes on past that |
| `unknown` | Everything else, including a trimmed or half-shipped file |

**`typed` is evidence, not proof.** It means "came through the terminal, and no program was seen typing".
Three ways around it are known: a program that writes into the terminal of an attached client, `send-keys`
inside another tmux hook, and a typing record that failed to write. No agent does the first two in normal work.

| Hole | Result |
|---|---|
| Hand-made `send-keys`, nudge merged into a half-written line, pasted text submitted later | `unknown` |
| First prompt passed as an argument, `/goal`, slash commands | `unknown` |
| Accepted suggestion (`suggestion_accepted`): the machine wrote the words | `unknown` |
| Agent text pasted by the owner | Text inside `<pasted_content>` is not citable. A short paste without that tag stays a hole |
| Input while the agent works; phone | Whether the hook fires is untested. No row, so `unknown` |
| Kimi, Grok, agy, and Codex until its format is checked; older sessions | `unknown` |

**The register.** `own-N` stores a pointer: host, session, row uuid, line index, time, digest and who cited
it. It stores no text. `formation own show own-N` reads the transcript, checks the digest, and prints the
text and its label. An order can carry `--own own-N`; the recipient sees the start of the text and the
label, or "not readable here" on another host; a remote recipient gets only the number, the host and
"not readable here", never the text. True words can still be cited for something they do not
say, so the text is shown, not only the label. Turns from folders excluded from hippocampus are refused.
The excluded folders live only in hippocampus's database, so Formation reads a hand-kept copy,
`$FORMATION_HOME/own/excluded_paths`; without it nothing can be cited. Pasted text is refused at `own add`.

**hippocampus.** Its stored text is stripped and scrubbed. On the recording host,
`formation own export` (#930) runs the same label function on the original Claude rows and appends
typed input metadata to `$FORMATION_HOME/own/typed.jsonl` (0600). The header gives the format
version and digest rule. Each row carries session, uuid, UTC timestamp, digest of the exact
UTF-8 input, line count and cwd. The register's exclusions apply. Matching the rows and
transport between hosts belong to the hippocampus repository.

## 13. Not built

- Ranks, a daemon, a second mailbox, periodic reports, denial of tool calls, or detecting by content
  that two orders contradict each other.
- Moving ASK, DONE and reviews into the new log, or treating the briefing as order number one. Both fit
  and can follow without a format change.

## 14. Slices, one PR each

| # | Slice | Done when |
|---|---|---|
| 1 | Log, commands, view, inbox section, list of what came back, `reap`, cost measurement. Also: verbs in SKILL.md, both command guards and the route lock; refusal of Claude subagents and of an id with open orders for Qwen or a hand-registered remote pane; `reparent` skips doorbells | The prototype's checks and a broadcast test are repository tests; ASK, DONE and reparent tests unchanged |
| 2 | Stop hook, SessionStart list, refusal of `done` | A cut context gets its orders back; a request never blocks `done` |
| 3 | `wait` and `--follow` report what came back; nudge for exclusive children | Each waking reason ends one wait, and the next wait sleeps |
| 4 | Other hosts: ledger view in the remote inbox, separate from the mail cursor; answer verb; `remote-close` ends orders like `reap`; refusal of `done` with a code the client accepts; refusal of Codex subagents | Remote tests pass; clients without support and hand-registered remote panes are refused at `order` |
| 5 | Briefing template (`why`, `free`, `until`) and documentation | Docs test passes |
| 6 | tmux typing record, witness row, label function | Every row of the hole table has a test; a failing record never breaks `send-keys` |
| 7 | Register `own-N` and `--own` | A changed or missing transcript is reported, never papered over |

Slices 2, 3 and 4 build on 1. Trial between the leads after 1, 2, 3 and 5, then release. 6 and 7 stand apart.

**Rollback.** Revert in reverse order. Old code never opens the orders log, and a doorbell is ordinary mail
to it. After a rollback nobody can read open orders with a command, so end them first; `formation
orders --all` lists them. Slice 6 is undone by removing the two tmux hooks.
