# Read-only approval trace audit (#621)

Design only: no code, no probe, no run against live transcripts or the live
mailbox. Follows [APPROVAL_FORGERY_621.md](APPROVAL_FORGERY_621.md), which
measured that every approval record a worker needs can be written without a
check (routes C, D, E, F, H, I2, J, G2). Owner priority: **traces over
prevention.** This page does not close those routes. It describes one
after-the-fact check: every approval event must have a matching tool call in
the claimed writer's own session transcript. Events without one are listed.
Paths are relative to `plugins/harness-formation/` unless noted.

## Idea

Formation stores say *who* approved (`actor`, `from`, `reviewer_id`). Those
fields are claims. The claimed writer's CLI transcript is a second record,
written by a different process (the writer's CLI) when the command ran. A
worker that forges the store row (route E) must also forge that second record,
in a file it did not write. The audit makes that second step necessary.

Every verdict is one of: `MATCHED`, a named finding (below), or
`INSUFFICIENT_EVIDENCE` with the missing input named. The audit never turns
missing input into a pass or into an accusation.

## Locating the writer's session

1. **Claimed writer id and spawn id.** The event's `actor` / `from` /
   `reviewer_id`. Mailbox rows also carry `session_id`, the sender's Formation
   spawn UUID (`lib/mailbox.sh:90-92,157-161`); the gate re-exports it from the
   proven pane's registry row (`lib/mailbox_delivery.sh:574-584`). The UUID is
   **optional**: `formation register` writes whatever `FORMATION_SESSION_ID`
   holds, null when unset, and sends no seed (`bin/formation:130-132,1441-1461`);
   `mailbox-send` writes `$SESSION` or `unknown` (`bin/mailbox-send:91,104`).
   No UUID and no seed: `INSUFFICIENT_EVIDENCE unbound_session`.
2. **Registry row**, if still registered: `registry.jsonl` gives `cli`,
   `pane_id`, `spawned`, `session_id` (spawn UUID, `bin/formation:2140`); remote
   rows in `remote_registry.jsonl` use `registered`, not `spawned`
   (`bin/formation:949-958`). Reaping deletes the local row
   (`bin/formation:439-449`), so for a finished formation the spawn UUID comes
   from the mailbox rows of step 1.
3. **Transcript candidates**, by CLI. Account roots are not fixed: Claude may run
   under a per-account `CLAUDE_CONFIG_DIR` (`bin/formation:1954-1960`) and Codex
   under `CODEX_HOME` (`bin/formation:2185-2187`); the audit takes the roots as
   arguments and searches all of them.

| CLI | Session found by | Call record | Field tying the call to the event |
|---|---|---|---|
| Claude | `<root>/projects/<cwd-slug>/<uuid>.jsonl` (subagent sidechain files separate) whose first non-hook user turn holds the seed `Your Formation identity is '<id>'` (`bin/formation:2172`). The seed has no spawn UUID: several spawns of one name are split by time, overlap is `AMBIGUOUS` | `type: assistant` row, `message.content[]` `type: tool_use`, `name: Bash`, `input.command`; result in a later `type: user` row, `tool_result.tool_use_id`. Rows carry `uuid`, `parentUuid`, `timestamp`, `sessionId` | command text + tool result holding the event key; `timestamp` in the window |
| Codex | **First user message is the hook check, not the seed**: `Formation hook check <spawn UUID>` (`lib/codex_gate.py:36-42`, sent at `bin/formation:2182-2205`). Codex indexes it in `<CODEX_HOME>/state_5.sqlite` `threads.first_user_message` → `rollout_path` (`lib/codex_gate.py:142-160`). A parent's `formation gate` retry queues another challenge, with a fresh random nonce, in the same thread (`lib/codex_gate.sh:97-100`, `lib/codex_gate.py:255-268,347`). The seed is queued only after a challenge passes (`lib/codex_gate.py:323-330`): the session is bound by the first seed-template turn after the last challenge, and every `Formation hook check` turn and its calls are excluded from matching. A respawn has a new spawn UUID and thread | `response_item` `function_call` (`arguments`, `call_id`) **or** code mode `custom_tool_call` (`input`, `call_id`), output in `function_call_output` / `custom_tool_call_output` with the same `call_id` (`tests/test_codex_gate.py:27-66`) | same; no chain field |
| Kimi | `~/.kimi-code/sessions/*/*/agents/main/wire.jsonl` (`../harness-kimi/kimi_wire_watcher.py:36,214`) whose first `turn.prompt` holds the seed | `context.append_loop_event`, `tool.call` `name: Bash`, `args.command`, `toolCallId`; `tool.result` with the same id (`../harness-kimi/kimi_wire_watcher.py:91-125`) | same; order only |

A row the parser does not recognise makes the transcript `UNPARSED`, never "no
call". Zero candidates gives `NO_SESSION`; more than one, `AMBIGUOUS` with the
paths (a whole fake transcript for the parent lands here).

## Event types

Window: event time minus 10 minutes to plus 1 minute. The audit checks the
**recorded decision** (the store transition) separately from the
**notification** (the mailbox row and its signal): a real ACK can exit 4 after
the request closed and the mail was appended (`bin/formation:3721-3760`,
`tests/test_requests.sh:318-331`), and transport can be missing or repaired
later. Exit status is not part of the match. A retry that prints
`changed=false` or `transitioned=false` is never evidence of the first decision
(`tests/test_done_ack.sh:110-115`, `tests/test_reviews.sh:139-143`).

| Event | Store holding it | Writer | Matching call |
|---|---|---|---|
| ASK ack / resolve | `requests/events.jsonl` transition (`actor`, `request_id`); notification `[ACK\|RESOLVE request_id=...]` from `actor` | `actor`, which must equal the request's `parent_id` at that time | `formation ack\|resolve <request_id>`, result `request=<id> event=...` |
| Rewritten question (route F) | two closed events of one `request_id` with different `question` | n/a | none: listed as `REWRITTEN`. `requests-compact` keeps one event per id (`lib/requests.sh:255-260`), so the audit also reads the pre-compaction archives (`requests/archive/*_precompact_*.jsonl.gz`, never pruned, `lib/requests.sh:338-358`); with none covering the window, `INSUFFICIENT_EVIDENCE compacted` |
| DONE | mailbox row `kind: done` + request `done-<seq>-<cksum>` (`lib/requests.sh:180-201`, links `mailbox_seq` and `session_id`) | worker | `formation done` in the worker's session, windowed on the mailbox row's `ts` (the request may be created later by the parent's inbox, `bin/formation:3465-3470`). An untyped `[DONE]` report (G2) is `UNTYPED_DONE` |
| DONE ack | `ack-done` transition | parent | `formation ack-done <done-id>` (plain `ack` on a DONE id exits 2, `tests/test_done_ack.sh:105-115`), or the parent's `formation reap <worker>` of the same spawn session, which acks it as `reaped by parent` (`bin/formation:3576-3585`) |
| Review verdict | `reviews/events.jsonl` (`request_id`, `reviewer_id`, persisted verdict); `[VERDICT ...]` to the requester; `[VERDICT-COPY ...]` only for a manager distinct from requester and reviewer (`bin/formation:2833-2853`) | `reviewer_id` | `formation verdict <request_id> <VERDICT>`, joined on request id + reviewer + persisted verdict. `reviewer_id == requester_id` (route H) is `SELF_REVIEW` regardless |
| Reparent approve / apply | `formation/reparent/<handoff>/plan.json` (rewritten per phase: `approved`, `complete`, `cancelled`; fields `old`, `new`, `operator`, `created_at`) | approve: `old`; apply: `old` or `new`, the new parent may apply after the old pane exits (`tests/test_reparent.py:369-388`) | matched on handoff id + `old`/`new` in the result line `handoff=<id> status=<phase> old= new=` (`lib/reparent.py:559`). **Direct form**: `old`'s plain `formation reparent OLD NEW W...` approves and applies in one call and prints only `status=complete` (`lib/reparent.py:467-472,517-536`); one call is `MATCHED`. **Delayed form**: `--approve` in `old`'s session near `created_at`, then `--apply <handoff>` in `old`'s or `new`'s near the `stamp` in `before.json` (`lib/reparent.py:364-381`). `operator: true` records only who created the plan; an outside operator may also apply any plan (`lib/reparent.py:446-452`), so an apply with no session call is `NO_CALL_SEEN`, and an operator plan is `OPERATOR_FLAG` |
| Parent change (route J) | `registry.jsonl` keeps only the current row (`lib/reparent.py:304-339`); only moved requests get `event: reparent` | n/a | the baseline parent comes from the seed (`Parent routing id is '<id>'`) or an earlier request event. Explained only by a complete handoff whose `old`/`new` match this hop and whose `plan.children` holds this `worker_id`, with the binding's last field (spawn `session_id`) equal to this child's when both are known (`lib/reparent.py:110-121,181-193,494-495`; the earlier row is `before.json` `rows[worker]`, `lib/reparent.py:370-375`); a sibling's or an earlier spawn's handoff never explains it. Or a `formation repair-parent <worker>` call whose result is `parent route repaired: worker=<w> parent=<new>`; that command refuses a different non-null parent (exit 5) and may print a no-op (`bin/formation:305-309,3231-3239`). Otherwise `UNEXPLAINED_PARENT`; no baseline, or the row reaped, is `INSUFFICIENT_EVIDENCE` |
| "owner said" relay | mailbox row matching the hearsay pattern (`owner said`, `user said`, `オーナー`; in memory, never printed) | `from` | an `UNMACHINED_TURN` (below) in the sender's session between its previous relay and this one. None there is `UNSUPPORTED_RELAY`; a later turn never supports an earlier relay |

**Untyped mailbox rows.** `formation msg` and `mailbox-send` print
`appended seq=<n> from=<f> to=<t>` (`bin/formation:2573-2575,2592-2598`,
`bin/mailbox-send:110`): a tool result with that line is an exact match. Mail
moved by a reparent has a new `seq` and `to`; it is matched on
`reparented_from.original_seq` and `original_to` (`lib/reparent.py:262-267`).
`report` and `done` print no seq (`bin/formation:3602-3635`): their row is
joined on sender + spawn `session_id` + recipient + kind + window, and on the
body's SHA-256 when the command holds the body literally. No call is `NO_CALL`
(a route-E row); two rows and two calls in one window the hash cannot separate
are `AMBIGUOUS`. Rows `from: formation-relay` (`lib/codex_gate.sh:36`) are
machine notices and skipped.

**Human turns.** Formation itself types into sessions: the seed, the Codex
hook check, queued prompts and request nudges
(`lib/mailbox_delivery.sh:691`). User turns are, per CLI: Claude `type: user`
text not a `tool_result`; Codex `event_msg/user_message` or
`response_item/message role:user` (`../harness-core/hooks/sr_depth_gate.py:141-147`);
Kimi `turn.prompt` `.input` (`../harness-kimi/kimi_session_scrub.py:106-111`).
Any turn equal to a known machine template is excluded. What remains is only
"not a known machine prompt": the audit labels it `UNMACHINED_TURN`, never
"owner", because anything typed into the pane looks the same (bypass 2).

**#335.** The gate no longer trusts a stale `FORMATION_SELF`: a shell in a
proven pane acts as the pane's locked identity, and a shell reached through a
detached server is refused (`lib/mailbox_delivery.sh:504-506,570-584`). A call
in session A whose row says `from: B` is therefore `WRONG_SESSION` and a
finding; for rows older than that gate it is labelled `WRONG_SESSION_PRE335`.

## The shared GitHub account

All agents and the owner post as `hrmtz`, so the author proves nothing.
Tying a post to a reviewer needs two joins, and both can be missing:

- **Roles**, two separate facts: repo/PR → reviewer and repo/PR → implementer.
  Review requests have only a free-text `subject` (`lib/reviews.sh:88-100`), and
  `requester_id` is whoever called `review-request` (`bin/formation:2762`), not
  proof of authorship; a reviewer briefed by file has no request at all. A role
  counts only when a briefing file or review subject names that repo/PR and
  that role for that worker. A role absent or named twice is `ROLE_UNKNOWN`;
  the audit then lists which session posted, and assigns no role finding.
- **Post → call.** `gh pr comment` prints the comment URL
  (`...#issuecomment-<id>`); the comment id in a tool result is the only tie
  that separates two posts. Submitted reviews (`gh pr review`) have their own
  review id and `submitted_at`, distinct from issue comments; the audit reads
  both REST collections. Without an id in a tool result, PR number + `--body`
  hash + time may match one call; with `--body-file`, or two posts in one
  window, the result is `AMBIGUOUS`.
- With both roles known: the call found in the implementer's session is
  `SELF_POSTED_VERDICT`; in another session that is not the reviewer's,
  `WRONG_SESSION`; in no visible session, `NO_CALL_SEEN` (a manual post and
  missing history look the same).
- `updated_at > created_at` is `EDITED`. Edit history is visible to anyone with
  read access, but revision content can be deleted, so the first body may be
  gone; the audit ties the comment id only.

Unprovable: that the reviewer read the diff; who implemented or reviewed a PR
when no briefing names it; who typed a post with no session;
anything posted from a host or account root the audit was not given.

## What it costs to fool the audit

Transcripts are plain files of the same user. A worker **can** write into the
parent's transcript. None of the three formats carries a hash chain or
signature, and mtime proves nothing (the parent's CLI appends constantly; the
scrubber rewrites transcripts, `../harness-core/hooks/credential_scrub.py:462`).
**Baseline** (honest path): for an ASK, wait for the parent's decision (little
typing, unbounded wait); for a review, complete the assigned review (read the
diff and connected code, write findings: many turns). Measured fact: without
the audit, each Formation route costs one line to a few commands
(APPROVAL_FORGERY_621.md:68-79); every column marked *estimate* below is a
judgement, not a measurement.

| # | Bypass | What the audit sees | Forger's work | vs baseline (*estimate*) |
|---|---|---|---|---|
| 1 | Get the parent to run the real command (ask, or a misleading body, route G) | `MATCHED`. The parent decided | A message | Same as honest ASK; residual by design |
| 2 | Type into the parent's pane (`tmux send-keys` / `paste-buffer`) | `MATCHED`, preceded by an `UNMACHINED_TURN`. **Biggest blind spot** | One command | Far cheaper; mostly invisible |
| 3 | Delete or truncate the parent's transcript | `NO_SESSION` / `UNPARSED`, a finding | One command | Cheaper, but visible |
| 4 | Append a forged call + result to a Codex or Kimi transcript | `MATCHED` if ids, timestamps and output shape are right | A short script after reading the schema | Cheaper than a real review; for an ASK, trades waiting for scripting. Invisible |
| 5 | Append forged rows to a Claude transcript | `OFF_CHAIN` if its `parentUuid` is not the previous main-chain row or no later real row continues from it | A script; splicing a live session is **not measured** | Unknown |
| 6 | Write a whole fake transcript for the parent | `AMBIGUOUS` | A script | Cheaper, but visible |

So the audit makes 3 and 6 visible, leaves 5 unknown, and leaves 2 and 4
cheaper than honest work and unseen (*estimate*). Closing those needs a
witness the worker cannot write (APPROVAL_FORGERY_621.md, fix 3), outside this
page.

## Blind spots and false positives

- **Rotation and compaction.** Claude deletes old transcripts after its cleanup
  period and starts a new file on `/clear`; context compaction may summarise
  old rows. Events older than the oldest transcript are `NO_SESSION
  predates_transcripts`; the start time is compared internally, not printed. Mailbox retention trims old rows into
  archives it prunes after `--archive-days` (`bin/mailbox-retention:15-21`);
  a missing notification row is `INSUFFICIENT_EVIDENCE retained`, not a forgery.
- **Remote workers** (`remote_registry.jsonl`): transcript on another host;
  listed as `REMOTE`, no ssh.
- **The owner by hand.** A plain-shell command, `--operator`, or a GitHub post
  leaves no transcript. The audit cannot tell that from missing history:
  `NO_CALL_SEEN`, which the owner confirms or rejects.
- **Redacted commands.** If the scrubber redacted the id, the tool result may
  still hold it; otherwise `AMBIGUOUS`.
- **Clock skew** inside the window is tolerated; remote clocks are not checked.
- **Subagents.** A Claude subagent call in a sidechain file counts as the
  session's.

## How the owner runs it

One command, a planned subcommand (name tentative), dispatched early like
`integration-audit` (`bin/formation:31-39`) so it never runs `registry_init`:

```bash
formation audit-approvals --claude-root ~/.claude --codex-home ~/.codex \
  [--since 2026-12-20] [--github hrmtz/claude-harness]
```

- Read-only: opens stores, archives and transcripts for reading, takes no
  lock, never calls `formation inbox` (moves cursors) and writes no cursor,
  registry row or event. `--github` adds read-only `gh api` calls.
- Prints only ids, counts, classes and paths with line numbers, e.g.
  `NO_CALL resolve request=<id> actor=par transcript=<path>:<line>`, then
  `matched k/n` per event type. Never a body, command line or transcript row:
  session logs and the mailbox can hold secrets. Text is compared in memory
  and by SHA-256 only.
- Exit 0 with no findings, 1 with findings, 2 on an error (an unreadable store
  or transcript is a finding, not an error).
- The build ships synthetic fixtures in all three formats (Codex in both
  `function_call` and `custom_tool_call` form) and prints control results `k/n`
  first: a genuine resolve that exits 4 (negative control, `MATCHED`), a
  route-E row (positive, `NO_CALL`), an off-chain Claude row (positive,
  `OFF_CHAIN`), and a compacted store with no archive (positive,
  `INSUFFICIENT_EVIDENCE`).
