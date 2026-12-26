# Formation orders (#891)

Status: draft for review. Design only; nothing here is built.

An order between agents arrives, is understood, and dies when it is cancelled, without the
owner carrying messages.

## 1. The idea

**The ledger stores only what a named agent said. Everything nobody said is computed when
someone looks.** Silence, expiry, "void because replaced" and "recipient gone" are not events.
They follow from the stored rows, the clock and the registry. So nothing has to run in the
background, and no crash can lose them.

**At any moment at most one side owes the next move, and only that side is woken.** Read-back,
objection, escalation, cancellation and expiry are moves in this one game.

**The answer is the commit point.** Before the recipient answers, an order can be withdrawn
without a word. After the answer, undoing it is itself an order that needs an answer.

## 2. What the mailbox shows

Last 48 hours before 2026-12-26 11:51 JST, chichibu, read only. "Lead" = an id without a parent,
or one that is a parent or received an ASK or DONE. 770 lead-to-lead rows; 730 without the 40
review copies.

| Measured | Result |
|---|---|
| Random sample of 120 (seed 891), classified by hand by one reader | 38 orders, 12 requests, 70 information |
| Orders in the sample whose sender is the recipient's registered parent | 8 of 38 (all 730: 50 mails) |
| Time to the recipient's next mail to anyone | median 4.4 min, p90 92 min, 7 never |
| Longer than 15 / 30 / 60 min | 223 / 148 / 93 |
| Same closing text to two or more leads within a minute | 223 mails in 69 groups |

Consequences:

- **Rule 3 of the epic ("only the direct parent can give an order") covers a fifth of the real
  orders.** Most leads are registered by hand and have no parent. The rule stays, but a request
  gets the same tracking as an order. Only its force differs (section 5). A design that tracked
  parent orders alone would have missed the whole Codex episode.
- Broadcasts are normal, so one command must address several recipients.
- An answer to everything would wake busy leads all day. A read-back must not wake anyone.

## 3. State machine

```mermaid
stateDiagram-v2
    [*] --> OPEN: order
    OPEN --> IN_FORCE: ack (read-back)
    OPEN --> RETURNED: object
    OPEN --> RETURNED: no answer in time*
    RETURNED --> IN_FORCE: ack
    IN_FORCE --> OVER: until passed*
    IN_FORCE --> RETURNED: recipient gone*
    OPEN --> OVER: resolve, replaced*, cancel
    RETURNED --> OVER: resolve, replaced*, cancel
    IN_FORCE --> OVER: resolve, replaced*
    OVER --> [*]
```

`*` = computed on read, never written.

| State | Who owes | Meaning |
|---|---|---|
| OPEN | recipient | Not answered. The recipient must not start on it. |
| IN_FORCE | nobody | Read back and valid until `until`. |
| RETURNED | sender | Objection, no answer, expired unanswered, or recipient gone. The sender replaces or cancels. |
| OVER | nobody | Carried out, cancelled, replaced or expired. Final. |

Details that the diagram leaves out:

- "No answer" does not close the door: a late `ack` or `object` still counts until `until`.
  An order that expires unanswered goes to RETURNED, not to OVER, so it cannot vanish quietly.
- A replacement is one append: the new order carries `replaces`. The old order is void in the same
  instant, for every reader. Cancelling the new order does not bring the old one back.
- `cancel` looks at the state under the ledger lock. OPEN or RETURNED: the order closes and no mail
  is sent. IN_FORCE: the command sends an order of kind `cancel` that replaces the old one. Its
  `ack` says what was already done, and closes it at once.

The same machine describes what exists:

| Item | Opened by | Owed by | Answer | After the answer |
|---|---|---|---|---|
| ASK | worker | parent | `ack`, `resolve` | OVER |
| DONE | worker | parent | `ack-done` | OVER |
| Review request | requester | reviewer | `verdict` | OVER |
| Order, request, stop | anyone | recipient | `ack`, `object`, `resolve` | IN_FORCE after `ack` |
| Cancel of an answered order | sender | recipient | `ack` | OVER |

Orders are therefore the third resident of `requests/events.jsonl`, as DONE was the second (#274).
They use its lock, its append function, its snapshot function and its compaction. No row is migrated.

## 4. Commands

New: `order`, `object`, `cancel`, `orders`. Reused: `ack` and `resolve`, which already mean
"understood, carry on" and "finished, with this result". For an order they run in the other direction.

```
formation order --why <purpose> [--free <what you may decide>] [--until 24h|<UTC time>]
                [--answer-in 30m] [--replaces ord-N]... [--stop] <id>[,<id>...] <text>
formation ack ord-N "<how I read it>"        refused without a reading
formation object ord-N "<wait, because ...>"
formation resolve ord-N "<result>"
formation cancel ord-N... "<why>"
formation orders                             what I owe, what binds me, what came back to me
```

- `ord-N` is the mailbox sequence number. Leads already cite mails by that number.
- One number per recipient. With several recipients, each `--replaces` applies to the recipient
  that the old number was sent to. A number that fits none of them refuses the whole command, and
  the command names recipients of the same text for whom an old order still stands.
- `--why` is required. `--until` defaults to 24 hours and is always printed.
- The row gets `kind: "order"` and an `order` object with these fields. The ledger event is built
  from the row alone, so the recipient's `inbox` can repair a missing event before it moves the
  cursor. DONE works this way today.
- `formation msg` does not change. Information stays a message.

## 5. Who may do what

| Move | Allowed for |
|---|---|
| order | any proven Formation identity |
| ack, object, resolve | the recipient |
| replace, cancel | the sender, or the recipient's current parent |

**Force is computed, not claimed.** An order *binds* when its sender is the recipient's parent in
the registry now, or when it is a stop. Everything else is a request. The words in the text do not
matter, and after `reparent` the force follows the new parent without a write.

| | Binding order, stop | Request |
|---|---|---|
| Tracked, returned, cancelled | yes | yes |
| Turn end while OPEN | blocked once per turn | the existing unread gate, once |
| `formation done` while OPEN | refused, exit 6 | allowed |

A stop is open to everyone, as the epic asks. The recipient stops at the next safe point and says
where in the `ack`. The sender or the parent lifts it with `cancel`. A recipient that resumes on
its own must `resolve` it with a reason. That leaves a record under its name.

## 6. What the recipient sees

- **Inbox.** One line above the envelope: number, sender, `order` or `request`, `until`, and the
  three possible answers. For a void order the body is not shown, only
  `ord-N is void, replaced by ord-M`. This also holds when both arrive in one read.
- **After a context cut.** The SessionStart hook prints what the agent owes and what binds it, one
  line per order. This is the part a written rule cannot do: the ledger remembers, not the agent.
- **At the end of a turn.** The Stop hook names the open numbers.

The hooks run for Claude and Codex. No formation hook was found in the Kimi and Grok configuration.
For those, `inbox` and the refusal of `done` are the gate. An agent can still work on past an open
order between two commands. The design does not deny tool calls: a wrong refusal would stop all
work, and the ledger shows when work began before the answer.

## 7. Waking and telling the sender

1. The row is signalled like any mail. For a child with `--exclusive-input` the command also types
   the existing pull nudge.
2. The recipient's own background `formation wait` or Monitor starts an idle Claude lead, as today.
3. After `--answer-in` the order is RETURNED. The sender's `formation wait` ends with
   `wait: order ord-N returned (no answer) to=<id>`, and `inbox` lists it. The sender can run
   `formation wake <id>`, replace, or cancel.

**This changes the epic's order for shared panes.** It asks to wake first and then tell the sender.
A pane where the owner may be typing gets nothing typed automatically, because a pasted nudge would
join a half-written line. There the sender is told, and decides on `wake`.

30 minutes is a starting value: 148 of 730 mails would have passed it.

An objection is real mail and wakes the sender. A read-back is a row of kind `readback` that the
sender's next `inbox` shows. It does not count as unread, sets no badge and does not end `wait`.
Four places need that exception: `mailbox_read --count`, `cmd_wait`, `inbox --follow` and the
remote metadata page.

## 8. Invariants

1. An order exists only if the ledger has it. Text that looks like an order is a message.
2. OVER is final. No later row, clock value or cancellation revives an order.
3. Answer and cancel are serialised by the ledger lock. One of them wins, and the loser is told.
4. A replacement voids the old order in the same append.
5. Only the recipient answers. Only the sender or the current parent withdraws.
6. Force comes from the registry at reading time, never from the text.
7. Unanswered never ends silently. It returns to the sender.
8. Only the side that owes is woken.
9. The clock of the host that holds the ledger is the only clock.
10. Repeating the same answer changes nothing and succeeds.

## 9. Failure cases

| Case | What happens |
|---|---|
| Recipient without relay | Signal goes directly to the pane; if unread, RETURNED after `--answer-in`. |
| Dead pane | No answer, so RETURNED. If reaped, RETURNED at once ("recipient gone"). |
| Lead restarted under a new id | Orders to the old id return to their senders, who send again. Not carried over. |
| Other host | The ledger stays on the host of the registry row. A remote client answers with a new frame verb. A client without it cannot answer, so the sender is told. |
| Context cut | SessionStart prints open and valid orders again. |
| Two orders at once, same parent | Both stand. The recipient objects to one and names the other number. |
| Two senders disagree | At most one of them is the parent. Both are visible side by side; the recipient objects. |
| Cancel before the order was read | The body is never shown. An `ack` that is already on its way is refused with the reason. |
| Crash between mail and ledger | The recipient's inbox opens the order from the row. Until then a replaced order still looks valid, and the sender got a non-zero exit. |
| Same command sent twice | An OPEN order with the same sender, recipient and text is returned, not duplicated. |
| Sender gone | Orders in force run to `until`. A returned order with no registered sender closes as "sender gone". The recipient can always `resolve`. |
| Child is reaped | `reap` closes orders between the two. Other senders see "recipient gone". |
| Parent changes | `reparent` moves open and valid orders of the moved children with their ASKs. |
| Sequence state lost and number reused | An existing `ord-N` whose row differs refuses the new order. |

## 10. Threat model

Outsiders and theft are out of scope. In scope is an agent that misreports, by mistake or by
invention.

| Cheapest false move | What stands against it |
|---|---|
| "The lead ordered X" in a message | No number, so no order. `formation orders` settles it. |
| Claiming another sender | The existing pane proof sets the sender (`mailbox_require_identity`). |
| Empty or copied read-back | Empty is refused, an exact copy too. A thoughtless one is visible to the sender by name. |
| "I never got it" | The ledger has the row; the mailbox cursor shows whether it was read. |
| Acting before or against an order | Not prevented. The order, the answer and their times are recorded. |
| Writing the ledger file by hand | Not prevented. Each order event must match a mailbox row with the same number, sender and recipient; `orders` marks one that does not as `UNVERIFIED`. |
| Inventing owner speech | Section 12. |

## 11. Replay and prototype

A throwaway prototype replaced only `_request_snapshot_unlocked` in a copy of the real library and
ran in a temporary `FORMATION_HOME`: 30 checks passed. They cover every transition above, ack against
cancel in ten concurrent runs, a crash between the two writes, compaction, and unchanged ASKs.

The Codex episode was replayed by number, time, sender and recipient (19 mails, 40891 to 41230).
The replay adds two things the real mails did not have: each mail names its predecessor from the
same sender, and every recipient answers.

- Of 19 orders, 11 end void and 8 are valid. All 8 say "open". In the real inboxes all 19 look valid.
- **What it does not solve:** for 13 minutes (41107 to 41157) one lead's "open" stood beside another
  lead's "closed". The machine shows both and does not choose. The cause was relaying: a second lead
  repeated the first lead's order under its own name. The documentation will say: do not relay an
  order, name its number.

Cost of the view: 0.28 s on a copy of the live ledger (4,618 events, 5.6 MB), the same as the
snapshot today. Hooks that run after every tool call do not use it.

Token cost per order, from character counts divided by four, so an estimate: about 150 tokens on top
of the text itself (recipient line 33, answer 34, sender's view of it 33, rest 50). The recipient's
answer needs one command, which can share a call with the next step. Slice 1 must measure this on
real transcripts and stay under 250.

## 12. The owner's own words

Purpose: cite what the owner said by number, so that no agent has to quote it, and let hippocampus
tell the owner's words from agent text.

**Who typed a turn.** Measured in Claude transcripts: harness notices carry their own `origin`, but
270 Formation bootstraps and 236 nudges are stored as `origin: human, promptSource: typed`, exactly
like the owner. Formation's own record of what it typed would miss an agent that runs
`tmux send-keys` by hand. **tmux can record it instead.** On a private server (tmux 3.4) the hooks
`after-send-keys` and `after-paste-buffer` fired for both programs that typed into a pane and named
the target pane. They did not fire when bytes came from an attached client's keyboard. An existing
hook at another index kept working.

Formation sets both hooks and writes one row per event: time, server, pane, and whether it was a
copy-mode command. It never writes the text. A SessionStart row ties a session to its pane.

| Label | Rule |
|---|---|
| `harness` | The transcript marks the turn as not human, meta or compact summary |
| `agent` | A program typed into the pane since the previous user turn, and the turn is one Formation marker line or bootstrap |
| `human` | The transcript says human, tmux records cover the whole time since the previous user turn, and no program typed |
| `unknown` | Everything else |

| Hole | Result |
|---|---|
| Hand-made `send-keys` | `unknown`, because the text has no marker |
| Nudge merged into the owner's half-written line | `unknown` |
| First prompt passed as an argument (Grok, agy) | `unknown` |
| Slash commands and `/goal` | `harness` or `unknown`; not citable |
| Accepted suggestion (`suggestion_accepted`) | `unknown`: the machine wrote the words |
| Agent text pasted by the owner | `human`, but text inside `<pasted_content>` is not citable. A short paste without that tag stays a hole |
| Turn typed while the agent was busy | The time window ends when the turn was queued |
| Phone (remote control) | Not tested. Until it is, sessions with an active bridge give `unknown` |
| Codex, Kimi, Grok, agy | No `origin` field was confirmed. `unknown` until each format is checked |
| Older sessions, tmux restarted without hooks | `unknown`, no coverage |

**The register.** `own-N` stores a pointer: host, session, turn uuid, line index, time, label, digest
of the stripped text, and who cited it. It stores no text. `formation own show own-N` reads the
transcript again, checks the digest and prints the text with its label. An order can carry
`--own own-N`; the recipient sees `owner's words: own-N, human` and can read them without looking at
another pane. A turn that is not `human` can be cited, but the label is shown every time. Turns from
the folders excluded from hippocampus are refused.

**hippocampus.** Per its lead, from the code: it keys a Claude turn by file stem and line index, drops
`origin`, stores text stripped and scrubbed, has no label column, and never rewrites old rows. So the
register stores the line index as well as the uuid, and the digest is only a check. hippocampus reads
the tmux records on the same host, adds a nullable column, and stores `unknown` when the file is
missing. The route that ships session files from other hosts must ship the records too. That work
belongs to the hippocampus repository.

## 13. Not built

- Ranks, a daemon, a second mailbox, periodic reports, denial of tool calls, or detecting by content
  that two orders contradict each other.
- Moving the review ledger. Its rows already fit section 3. It has its own lock and 1,244 events, and
  nothing here depends on the move.
- Treating the briefing as order number one. It fits, and can follow without a format change.
- Carrying orders over to a renamed lead.

## 14. Slices, one PR each

| # | Slice | Done when |
|---|---|---|
| 1 | Ledger, commands, inbox view, `reap`, `reparent`, token measurement | The prototype's 30 checks pass as repository tests; ASK, DONE and compaction tests unchanged |
| 2 | Stop hook, SessionStart list, refusal of `done` | A cut context gets its orders back; a request never blocks `done` |
| 3 | `wait` ends on RETURNED; nudge for exclusive children | Silent, expired and gone recipients each end a wait |
| 4 | Answers from other hosts | Order, answer, objection and void order pass the remote tests; an old client leads to RETURNED |
| 5 | Briefing template (`why`, `free`, `until`) and documentation | Docs test passes |
| 6 | tmux typing record and turn label | Each row of the hole table has a test; phone tested or `unknown` |
| 7 | Register `own-N` and `--own` | A changed or missing transcript is reported, never papered over |

Trial between the leads after 1, 2, 3 and 5, then release. 6 and 7 do not depend on orders.

**Rollback.** Each slice reverts alone. Old code ignores order events: the ASK and DONE readers select
their own states, and `compact` keeps unknown ones. One exception, `remote-register`, refuses an id
with any unclosed item. After a rollback `formation cancel` is gone, so the slice 1 PR must include a
one-line command that closes all remaining orders. The mail rows stay readable as ordinary mail.
Slice 6 is undone by removing the two tmux hooks.
