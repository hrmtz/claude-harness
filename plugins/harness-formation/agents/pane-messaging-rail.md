# Formation pane messaging — mailbox-first rail

Canonical source for the cross-CLI instruction rail (gh #105 / #166). This text is
embedded in the always-loaded instruction surfaces (Kimi `AGENTS.md.template`,
and — via `bin/install-pane-messaging-rail.sh` — the Codex global
`~/AGENTS.md`). Durable delivery lives in `lib/mailbox.sh`; non-destructive
delivery policy and recipient resolution live in `lib/mailbox_delivery.sh`;
signaling primitives live in `lib/mailbox_notify.sh`; the exceptional
prompt-submit contract lives in `lib/wake.sh` (`tmux_send_submit`). Keep this
rail in sync with `skills/formation/SKILL.md`.

---

Messaging a Formation worker pane:

The mailbox-first contract is:

1. Use `formation msg <worker-id> <message>` for information. It appends an immutable
   mailbox row; the relay sets a badge/signal with **zero keystrokes** sent to
   the recipient prompt. `mailbox-send <pane> <body>` has the same safe
   default. Worker `formation report/done/ask` and parent ASK answers use the
   same relay-or-direct signaling policy after their durable append. The first
   answer also types a short pull nudge into the waiting local worker's prompt.
   A badge does not confirm that the recipient read the mail.
   Recipients run `formation inbox` at turn boundaries.
   Lifecycle senders return exit `4` only when the row/state is already durable
   but a known pane could not be signaled. Do not automatically retry
   `report`/`done` on that code; the retry would append a duplicate row. An
   absent or unverified route is pull-only exit `0` and says
   `signal=unavailable`.
2. Never paste a body into a normal pane to wake it. `formation wake <id>`
   sends only the fixed `read formation inbox` nudge after checking the pane
   and server. A parent can wake its child. After `inject=skipped`, a registered
   sender can wake a local peer once for unread mail from that sender.
   Only a parent can use `formation peek <id>`. It frames the
   capture as untrusted data. An idle agent is not proof
   that its prompt is empty, and paste alone can merge with a human draft.
   `tmux capture-pane` is rendered pixels, not an editor-buffer API. Visible
   prompt text may be an editable draft, a last-input ghost, or a
   chassis-generated auto-suggestion, so its prompt state is always
   **UNKNOWN**. Never diagnose "un-submitted" or "stuck", nor send `Enter`,
   `C-u`, or a character probe, from that appearance alone. `C-u` mutates a
   real draft and only separates editable text from non-buffer UI; it cannot
   distinguish a ghost from an auto-suggestion. Use durable mailbox cursors,
   ASK state, process liveness, and pane-hash change only as structural
   activity signals. Pane stability is not proof of prompt state.
3. Prompt injection is exceptional: only an explicitly exclusive worker may
   use `formation msg --inject <worker-id> <body>` or
   `mailbox-send <pane> <body> --inject`. Exclusivity is established only by
   `formation spawn --exclusive-input`, which records
   `@formation_exclusive_input=1`; apparent idleness is not enough. Output remains
   `receipt unconfirmed`; the body stays in the mailbox and only a short pull
   nudge is injected. On a Claude Code or Codex pane the nudge waits up to
   ~5 s while a turn is running and pastes nothing if it still is
   (`inject=skipped-busy`): input pasted during a turn is folded into that
   turn instead of starting one (#809). After the submit it watches the pane
   for ~3 s and pastes once more only when the nudge neither shows on screen
   nor starts a turn (`inject=not-landed` if that also fails).
4. If that exclusive direct injection is genuinely unavoidable, use the
   shared `tmux_send_submit` helper:
   - cancel copy-mode first (`send-keys -X cancel` when `#{pane_in_mode}` is 1);
   - inject via bracketed paste (`load-buffer` + `paste-buffer -p`), never
     `send-keys -l`;
   - a single `Enter` can remain visible-but-unsubmitted, so use delayed
     double-submit: `sleep ~0.4s` → `Enter` → `sleep ~0.5s` → `Enter`.
5. Shell-command launches (starting a CLI or running a command in a pane)
   stay single-`Enter`. The double-submit rail applies to pane MESSAGE
   textareas only — do not conflate the two.

Use `formation order --why "<purpose>" <id> "<text>"` for tracked local work
and `formation cancel ord-N "<why>"` to withdraw it. On `[ORDER ord-N]`, check
`formation orders`. Cite the number without relaying text. Before acting, run
`formation ack ord-N "<your reading>"` in your own words or
`formation object ord-N "<reason>"` and wait. Finish accepted work with
`formation resolve ord-N "<result>"`. Ack stops and cancellations with progress
at the next safe point. While OPEN, the current parent's orders and anyone's
stops block `formation done` (exit 6). Requests do not.

**Formation tactics** — If no tactic is named, use `みんながんばれ`.
Only the owner or the parent names a tactic, in an order.

| Tactic | Stance |
|---|---|
| ガンガンいこうぜ | Speed first. Proceed without asking and report afterward. Flag concerns in one line and keep going. |
| みんながんばれ | Review and run checks. Ask only before what cannot be undone. |
| いのちをだいじに | Protect quota and context. Claude judges and reviews. A cheaper model family builds. Avoid wide fan-out. |
| いろいろやろうぜ | Explore. Run small trials, measure results and discard trials freely. Nothing reaches production. |
| めいれいさせろ | The owner calls each move. The lead shows options and costs, waits, then does only the named move and returns. |

**Not a tactic** — Even under `ガンガンいこうぜ`, follow project rules, honor stops, protect secrets and get the named person's go-ahead before a production write.
**A tactic never loosens approvals for production, secrets, irreversible deletes or spending.**

`formation ask` is a semantic protocol above mailbox transport. It creates a
durable request id and `WAITING_PARENT` state in a separate request event
store. Transport receipt and semantic acknowledgement are not interchangeable:
only `formation ack <request-id>` or `formation resolve <request-id> <summary>`
closes an ASK. Ordinary reports and messages never clear it.

Review requests use their own durable ids. Send work with
`formation review-request <reviewer-id> <subject>` and return the decision with
`formation verdict <review-id> <PASS|BLOCK> <summary>`. A verdict is incomplete
until it carries the original id; Formation then copies it to both the
requester and the requester's manager. Use
`formation reviews --stale-minutes <N>` to detect unanswered review work.
