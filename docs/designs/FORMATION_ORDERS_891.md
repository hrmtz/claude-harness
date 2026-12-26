# Formation orders (#891)

Status: revision 2, after review round 1. Design only; nothing here is built.

An order between agents arrives, is understood, and dies when it is cancelled, without the
owner carrying messages.

## 1. The idea

1. **At any moment at most one side owes the next move.** Read-back, objection, cancellation and
   expiry are moves in this one game. Only the side that owes is woken.
2. **The ledger holds the order. The mail is only the doorbell.** A mail row says `[ORDER ord-12]` and
   nothing else. The text is read from the ledger at the moment of reading. A void order therefore
   cannot be shown as valid by an inbox, a history view, an old client or a replay.
3. **The ledger stores what a named agent did. Time and registry are applied when someone looks.**
   Overdue, expired and "void because replaced" are computed, so no process has to run for them.
4. **Another agent ends an order in one way: with a newer order that names it.** A cancellation is
   such an order, and its text is "stop this".

## 2. What the mailbox shows

48 hours before 2026-12-26 11:51 JST, chichibu, read only. "Lead" = an id without a parent, or one
that is a parent or received an ASK or DONE. 770 lead-to-lead rows; 730 without 40 review copies.

| Measured | Result |
|---|---|
| Random sample of 120 (seed 891), classified by hand by one reader | 38 orders, 12 requests, 70 information |
| Orders in the sample whose sender is the recipient's registered parent | 8 of 38 (all 730: 50 mails) |
| Time to the recipient's next mail to anyone | median 4.4 min, p90 92 min, 7 never |
| Longer than 15 / 30 / 60 min | 223 / 148 / 93 |
| Same closing text to two or more leads within a minute | 223 mails in 69 groups |

- **"Only the direct parent can give an order" covers a fifth of the real orders.** Most leads are
  registered by hand and have no parent. The rule stays, but a request is tracked exactly like an
  order. Only its force differs (section 5).
- Broadcasts are normal, so one command addresses several recipients.
- Leads get many mails. A read-back must not wake its reader.

## 3. State machine

```mermaid
stateDiagram-v2
    [*] --> OPEN: order
    OPEN --> IN_FORCE: ack (read-back)
    OPEN --> RETURNED: object
    OPEN --> RETURNED: until passed*, recipient gone
    RETURNED --> IN_FORCE: ack (after own objection)
    IN_FORCE --> RETURNED: recipient gone
    IN_FORCE --> OVER: resolve, until passed*
    OPEN --> OVER: replaced*
    RETURNED --> OVER: replaced*
    IN_FORCE --> OVER: replaced*
    OVER --> [*]
```

`*` = computed on reading, not stored. "Recipient gone" is stored by `reap`, and computed when the
registry row is missing or belongs to a later registration (`spawned` differs).

| State | Who owes | Meaning |
|---|---|---|
| OPEN | recipient | Not answered. The recipient must not start on it. |
| IN_FORCE | nobody | Read back, valid until `until`. |
| RETURNED | sender | Objection, expired unanswered, or recipient gone. The sender replaces or cancels. |
| OVER | nobody | Done, replaced or expired. Final. |

- **Overdue is a mark on OPEN, not a state.** After `--answer-in` the sender is told, and the
  recipient still owes the answer. Ignoring an order never frees anyone from it.
- **A cancel is an order of kind `cancel`.** It has no expiry. Its `ack` says what was already done and
  ends it. When the recipient is gone, it ends by itself. A cancel cannot be cancelled; a new order
  that replaces it says what holds now. So a recipient that accepted something always learns that it
  is dead, even after several replacements in a row.
- The inbox names every accepted order that died through the new one.

ASK, DONE and review requests are the short form of the same rule: one side owes, one answer ends it
(OPEN to OVER). They need no read-back, objection or expiry, and they keep their code and files.

## 4. Commands and storage

New: `order`, `object`, `cancel`, `orders`. Reused for `ord-` numbers: `ack` and `resolve`.

```
formation order --why <purpose> [--free <what you may decide>] [--until 24h|<UTC time>]
                [--answer-in 30m] [--replaces ord-N]... [--stop] <id>[,<id>...] <text>
formation ack ord-N "<how I read it>"
formation object ord-N "<wait, because ...>"
formation resolve ord-N "<result>"           only after ack
formation cancel ord-N... "<why>"            sends the cancel order to each recipient
formation orders [--all]                     what I owe, what holds for me, what came back to me
```

- **Own log, same format.** `~/.formation/orders/events.jsonl` with its own lock. Rows have the ASK event
  shape, so the snapshot, append and compaction functions of `lib/requests.sh` work unchanged with
  another path. A separate file is needed: the existing `ack` lets the row's `parent_id` close any
  request, `reparent` rewrites `parent_id`, and one malformed row would stop every ASK.
- **Number.** `ord-N` counts up in this log. Compaction keeps every number. One number per recipient.
  With several recipients, each `--replaces` applies to the recipient that the old number was sent to.
  A number that fits none of them refuses the command.
- **Ledger first, then the doorbell.** After a crash in between the order exists and the sender sees it
  in `orders`. Sending the same command again returns the same number and adds the missing doorbell.
- **Same command** means equal sender, recipient, text, why, free, until as typed, stop and replaces, and
  an order that is OPEN or IN_FORCE. It is checked per recipient before `--replaces`, so an
  interrupted broadcast can be repeated.
- `--why` is required. `--until` defaults to 24 hours, except for a stop, which has no default end.
- `ack` branches on `ord-` before the existing default text "acknowledged" is filled in. Empty text and a
  copy of the order are refused.
- `formation msg` does not change. Information stays a message.

## 5. Who may do what

| Move | Allowed for |
|---|---|
| order | an agent whose pane lock or registry row is proven; the recipient must have a registry row |
| ack, object, resolve | the recipient |
| replace, cancel | the sender, or the recipient's current parent |

The actor is `MAILBOX_CALLER_WORKER`, as in `cmd_reparent`. `FORMATION_SELF` from the environment does not
count, so a pane without an identity lock can send messages but no orders. A Claude subagent shares its
lead's pane; the PreToolUse hook sees its `agent_id` and refuses these commands.

**Force is computed, not claimed.** An order *binds* when its sender is the recipient's parent in the
registry now, or when it is a stop. Everything else is a request, whatever its text says.

| | Binding order, stop | Request |
|---|---|---|
| Tracked, returned, replaceable | yes | yes |
| Turn end while OPEN | blocked once per turn | the existing unread gate, once |
| `formation done` while OPEN | refused, exit 6 | allowed |

- **Stop** is open to everyone. The recipient stops at the next safe point and says where in the `ack`.
  The sender or the parent lifts it with `cancel`. A recipient that resumes on its own must `resolve`
  it with a reason.
- **Whoever ends another agent's order tells its sender.** `resolve`, and a replacement by the parent,
  send ordinary mail to the sender. So does `object`.
- **After a change of parent** the old parent's open orders are requests. The sender in the ledger never
  changes. The new parent can replace them.

## 6. What the recipient sees

- **Inbox.** A section above the mail, like UNRESOLVED ASK today, shows every OPEN order in full until it
  is answered: number, sender, `order`, `request` or `stop`, why, free, until, and the possible answers.
- **After a context cut.** SessionStart prints open orders and those in force, one line each, at most ten
  and a count. An order in force shows its read-back and "may be done already: check, then resolve".
  This is the part a written rule cannot do: the ledger remembers, not the agent.
- **At the end of a turn.** The Stop hook names the open numbers.

The hooks run for local Claude and Codex workers. No formation hook was found in the Kimi and Grok
configuration; there, the inbox section and the refusal of `done` are the gate. Tool calls are not
denied: a wrong refusal would stop all work. Qwen workers have no way to answer, so `order` to them is
refused.

## 7. Waking and telling the sender

1. The doorbell is signalled like any mail. If the registry and the live pane both say
   `--exclusive-input`, the existing pull nudge is typed too.
2. An idle Claude lead is started by its own background `formation wait` or Monitor, as today.
3. The sender is told once about each order that became overdue, expired unanswered, or lost its
   recipient. `formation wait` ends with one line, `inbox --follow` prints one. Both report what came
   back after the time of the sender's last `inbox`, which prints the same list. So a later `wait` can sleep again.

**This changes the epic's order for shared panes.** It asks to wake first and then to tell the sender.
Nothing is typed into a pane where the owner may be writing, because the nudge would be pasted into a
half-written line and submitted. `formation wake` does not check for that, so it is not part of this flow.

**Not solved: an idle lead that runs neither `wait` nor Monitor.** Nobody can start it without typing.
The sender learns it after 30 minutes. The remedy is on the recipient's side: keep one `wait` running.

A read-back sends no mail. The sender's next `inbox` shows it once, below the text of the order, and
`orders` shows it at any time. 30 minutes is a starting value: 148 of 730 mails would have passed it.

## 8. Invariants

1. An order exists only if the ledger has it. Text that looks like an order is a message.
2. A void order's text is never presented as valid, because no mail contains it.
3. OVER is final while the host's clock moves forward.
4. An accepted order ends for its recipient by its own `resolve`, by the printed `until`, or by a newer
   order that it must answer.
5. Silence never frees the recipient and never hides from the sender.
6. Only the recipient answers. Only the sender or the current parent replaces.
7. Force comes from the registry at reading time, never from the text.
8. Moves are serialised by one lock, and the loser of a race is told why.
9. Only the side that owes is woken.
10. The host that holds the ledger has the only clock. Repeating the same move changes nothing.

## 9. Failure cases

| Case | What happens |
|---|---|
| Recipient without relay | The sender signals the pane directly; unanswered, it becomes overdue. |
| Dead pane | Overdue; after `reap` or removal of the row RETURNED. |
| Id used again | The new registration does not inherit orders; they are RETURNED. |
| Lead restarted under a new id | Same. The senders send again. |
| Other host | Refused with a clear text until slice 4. Then the remote client gets the ledger view and an answer verb. |
| Context cut | SessionStart prints what is open and in force. |
| Two orders at once, same parent | Both stand. The recipient objects to one and names the other. |
| Two senders disagree | At most one is the parent. The recipient sees both and objects. |
| Cancel before the order was read | The inbox shows the cancel and the void number, not the old text. |
| Late answer to a void order | Refused, with the number that replaced it. |
| Crash while sending | The order exists; see section 4. |
| Order races with `done` | A stop that arrives just after the check stays OPEN next to the DONE; the sender sees both. |
| Sender reaped | Its orders end as "sender gone". If its row only vanished, they run to `until`, and what is RETURNED goes to the recipient's parent. |
| Handover (`reparent`) | Orders and doorbells do not move. A request to the old lead returns to the child when that lead goes. |
| Clock steps back across `until` | An expired order can look valid for that time. Accepted. |

## 10. Threat model

Outsiders and theft are out of scope. In scope is an agent that misreports, by mistake or invention.

| Cheapest false move | What stands against it |
|---|---|
| "The lead ordered X" in a message | No number, so no order. `formation orders` settles it. |
| Claiming another sender, or answering as a subagent | Section 5: proven pane only, subagents refused. |
| Empty or copied read-back | Refused. |
| Careless or wrong read-back | Recorded and shown to the sender below the text. Not caught by machine, and not before the recipient starts. |
| "I never got it" | The doorbell row shows delivery. Only an answer shows that it was read. |
| Acting before the answer | Not prevented and not visible in the ledger. |
| Writing the ledger file by hand | Not prevented and not detected. The agent's own transcript shows the command. |

## 11. Prototype and replay

A throwaway prototype uses the unmodified `lib/requests.sh` and `lib/mailbox.sh` in a temporary
`FORMATION_HOME`. 49 checks pass: all transitions, ack against cancel at the same time, crash and
resend, id reuse, compaction, untouched ASKs, and the round 1 counterexamples that concern the ledger.

The Codex episode was replayed by number, time, sender and recipient (19 mails, 40891 to 41230). Two
things were added: each mail names its predecessor from the same sender, and every recipient answers.
11 of the 19 end void and 8 hold; all 8 say "open". In the real inboxes all 19 look valid.

**What it does not solve:** for 13 minutes (41107 to 41157) one lead's "open" stood beside another
lead's "closed". Both are shown; the machine does not choose. The cause was relaying: a lead repeated
another lead's order under its own name. The documentation will say: name the number, do not relay.

**Cost.** Computing the view on a log as large as today's ASK log (4,618 events, 5.6 MB) took 0.28 s. Hooks
after every tool call do not use it. Text per order beyond the order itself is about 150 tokens,
estimated as characters divided by four. The larger cost is a model response: `ack` is one command,
which can share a call with the next step, and a forgotten answer costs one blocked stop. Slice 1
measures both on real transcripts. Limits: 250 tokens and one extra response per order.

## 12. The owner's own words

Purpose: cite what the owner said by number instead of quoting it, and let hippocampus tell the owner's
words from agent text. This part is independent of sections 3 to 9.

**What the transcript knows.** In 744 Claude transcripts, harness notices carry their own `origin`, but 270
Formation bootstraps and 236 nudges are stored as `origin: human`, exactly like the owner. Input sent
while the agent works is often not a user row but an attachment of type `queued_command` (1,891 of them).

**What tmux knows.** On a private tmux 3.4 server, the hooks `after-send-keys` and `after-paste-buffer` fired
when a program typed into a pane, named the pane, and stayed silent for keys from an attached client.

**A witness row, written at the moment of input.** Formation's UserPromptSubmit hook writes time,
session, pane, digest and one label. Nothing is reconstructed later. No row means `unknown`.

| Label | Rule |
|---|---|
| `agent` | The whole input is one Formation nudge or bootstrap |
| `typed` | No program typed into the pane since the last witness row of human origin, both tmux hooks are in effect for the session, no pipe is attached, `synchronize-panes` is off, the CLI was not started with this prompt, and the transcript says human |
| `unknown` | Everything else |

`typed` means "came through the terminal, and no program was seen typing". **It is evidence, not proof**: a
program that writes into the terminal of an attached client looks like a person, also to tmux.

| Hole | Result |
|---|---|
| Hand-made `send-keys`, nudge merged into a half-written line | `unknown` |
| First prompt passed as an argument, `/goal`, slash commands | `unknown` |
| Accepted suggestion (`suggestion_accepted`): the machine wrote the words | `unknown` |
| Agent text pasted by the owner | Text inside `<pasted_content>` is not citable. A short paste without that tag stays a hole |
| Pasted text left in the box, submitted later by the owner | `unknown`: a notice in between does not restart the window |
| Input while the agent works; phone | Whether the hook fires is untested. No row, so `unknown` |
| Kimi, Grok, agy, and Codex until its format is checked; older sessions | `unknown` |

The tmux hooks write time, server and pane, never the text. They run in the foreground with a
self-contained command that cannot fail, because a failing hook makes `send-keys` itself return an error.
A row that arrives up to a second after the witness row still turns `typed` into `unknown`.

**The register.** `own-N` stores a pointer: host, session, row uuid, line index, time, digest and who cited
it. It stores no text. `formation own show own-N` reads the transcript, checks the digest, and prints the
text and its label. An order can carry `--own own-N`; the recipient sees the start of the text and the
label, or "not readable here" on another host. True words can still be cited for something they do not
say, so the text is shown, not only the label. A copied turn in a resumed session keeps its first number.
Turns from the folders excluded from hippocampus are refused.

**hippocampus.** Per its lead, from the code: it keys a Claude turn by file stem and line index, drops
`origin`, stores text stripped and scrubbed, has no label column and never rewrites old rows. So the
register keeps the line index, and the digest is only a check. hippocampus reads the witness rows on the
same host and stores `unknown` without one. The route that ships session files from other hosts must
ship these rows too. That work belongs to the hippocampus repository.

## 13. Not built

- Ranks, a daemon, a second mailbox, periodic reports, denial of tool calls, or detecting by content
  that two orders contradict each other.
- Moving ASK, DONE and reviews into the new log. Nothing here depends on it.
- The briefing as order number one. It fits, and can follow without a format change.

## 14. Slices, one PR each

| # | Slice | Done when |
|---|---|---|
| 1 | Log, commands, view, inbox section, `reap`, cost measurement. Also: the three verbs in both command guards and the route lock, and `reparent` skips doorbells | The prototype's checks are repository tests; ASK, DONE, reparent and compaction tests unchanged |
| 2 | Stop hook, SessionStart list, refusal of `done`, refusal of subagents | A cut context gets its orders back; a request never blocks `done` |
| 3 | `wait` and `--follow` report what came back; nudge for exclusive children | Each kind ends one wait, and the next wait sleeps |
| 4 | Other hosts: ledger view in the remote inbox, answer verb, refusal of `done` with a code the client accepts | Remote tests pass; clients without support and hand-registered remote panes are refused at `order` |
| 5 | Briefing template (`why`, `free`, `until`) and documentation | Docs test passes |
| 6 | tmux typing record and witness row | Every row of the hole table has a test |
| 7 | Register `own-N` and `--own` | A changed or missing transcript is reported, never papered over |

Slices 2, 3 and 4 build on 1. Trial between the leads after 1, 2, 3 and 5, then release. 6 and 7 stand
apart and can become their own issue.

**Rollback.** Revert in reverse order. Old code never opens the orders log, and a doorbell is ordinary mail
to it. After a rollback nobody can read open orders with a command, so end them first: `formation
orders --all` lists them. Slice 6 is undone by removing the two tmux hooks.
