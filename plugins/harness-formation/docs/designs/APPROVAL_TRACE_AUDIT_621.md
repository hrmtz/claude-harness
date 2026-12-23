# Read-only approval trace audit (#621)

Design only: no code, no probe, no run against live transcripts or the live
mailbox. Follows [APPROVAL_FORGERY_621.md](APPROVAL_FORGERY_621.md), which
measured that every approval record a worker needs can be written without a
check (routes C, D, E, F, H, I2, J, G2). Owner priority: **traces over
prevention.** This page does not close those routes. It describes one
after-the-fact check: every approval event must have a matching tool call in
the claimed writer's own session transcript. Events without one are listed.

## Idea

Formation stores say *who* approved (`actor`, `from`, `reviewer_id`). Those
fields are claims. The claimed writer's CLI transcript is a second record,
written by a different process (the parent's CLI) at the moment the parent ran
the command. A worker that forges the store row (route E) must also forge that
second record, in a file it did not write, in a schema with more structure.
The audit makes that second step necessary and checks how well it was done.

## Locating the writer's session

1. **Claimed writer id**: the event's `actor` / `from` / `reviewer_id`
   (or, for a GitHub comment, the reviewer named in the review request).
2. **Registry row**, if the writer is still registered: its row in
   `~/.formation/formation/registry.jsonl` (or `remote_registry.jsonl`) gives
   `cli`, `pane_id`, `spawned`, `session_id`. `session_id` is Formation's spawn
   UUID (`bin/formation:2140`), not the CLI's session id, so it does not name a
   transcript. Reaping deletes the row (`registry_remove` rewrites the file,
   `bin/formation:439-449`), so for a finished formation the registry tells
   nothing and step 3 searches every CLI's transcripts.
3. **Transcript candidates**: transcripts whose first user turn holds the
   bootstrap text spawn sends (`Your Formation identity is '<id>'`,
   `bin/formation:1218,2172`) and whose timestamps cover the event time:

| CLI | Transcript | Call record | Field tying the call to the event |
|---|---|---|---|
| Claude | `~/.claude/projects/<cwd-slug>/<uuid>.jsonl` (subagents in separate sidechain files) | `type: assistant` row, `message.content[]` item `type: tool_use`, `name: Bash`, `input.command`; result in a later `type: user` row, `tool_result.tool_use_id`. Rows carry `uuid`, `parentUuid`, `timestamp`, `cwd`, `sessionId` | command text + result text containing the event key; row `timestamp` within the window; row on the main `parentUuid` chain |
| Codex | `~/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl` (`session_meta` first, with `cwd`) | `response_item` of type `function_call` (shell / exec command) with `arguments` and `call_id`; output in `function_call_output` with the same `call_id`; per-line `timestamp` | same; no chain field, so order and timestamp monotonicity only |
| Kimi | `~/.kimi-code/sessions/*/session_*/agents/main/wire.jsonl` | `context.append_loop_event`, `event.type: tool.call`, `name: Bash`, `args.command`, `toolCallId`; result in `tool.result` with the same id (`plugins/harness-kimi/kimi_wire_watcher.py:91-125`) | same; order only |

The Claude and Codex shapes are the ones the harness already parses
(`plugins/harness-core/hooks/credential_value_scrub.sh:230,274`,
`plugins/harness-core/tests/test_fabricated_user_turn_guard.py`,
`plugins/harness-core/tests/test_codex_hook_contract_smoke.py:67`). They are
versioned by their vendors: a row the parser does not recognise makes the
transcript `UNPARSED`, never "no call".

Exactly one candidate binds the session. Zero gives `NO_SESSION`, more than
one gives `AMBIGUOUS` with the paths (a forger that writes a whole fake
transcript for the parent lands here). A cheaper locator, if wanted later: the
SessionStart hook already receives `session_id` and `transcript_path`, and could
add them to the registry row. That row is still a same-user file, so it stays a
locator, never proof; the bootstrap check stays.

## Event types

The window is the event's timestamp minus 10 minutes to plus 1 minute (Formation
stamps whole seconds; transcripts stamp the call before the store write).

| Event | Store holding it | Writer to check | Matching call in that writer's transcript |
|---|---|---|---|
| ASK ack / resolve | `requests/events.jsonl` (`actor`, `request_id`, `updated_at`) + mailbox row `from: <actor>` with `[ACK\|RESOLVE request_id=...]` | `actor`, which must also equal the request's `parent_id` | `formation ack\|resolve <request_id>` with exit 0 and the CLI's success output naming the id |
| Rewritten question (route F) | two events with the same `request_id`, `closed: true` both, different `question` | n/a | none needed: any change of `question` after close is listed as `REWRITTEN` (compared by hash in memory) |
| DONE and DONE ack | mailbox row `kind: done` (worker); `ack-done` event (parent) | worker for the DONE, `actor` for the ack | `formation done` in the worker's transcript; `formation ack <done-id>` or `formation reap <worker>` in the parent's. An untyped `[DONE]` report (G2) is listed as `UNTYPED_DONE` |
| Review verdict | `reviews/events.jsonl` (`reviewer_id`, `requester_id`, verdict) + manager copy `[VERDICT-COPY ...]` | `reviewer_id` | `formation verdict <id> <VERDICT>`; `reviewer_id == requester_id` (route H) is listed as `SELF_REVIEW` regardless |
| Reparent approve / apply | `formation/reparent/<handoff>` record + registry rows with `event: reparent` | the old parent; `operator: true` records have no session to check | `formation reparent ...` naming the handoff or the child; `operator: true` is listed as `OPERATOR` |
| Registry parent change (route J) | `registry.jsonl` | n/a | a `parent_id` change with no reparent record is listed as `UNEXPLAINED_PARENT` |
| "owner said" relay | mailbox row whose body matches the hearsay pattern (`owner said`, `user said`, `オーナー`; matched in memory, never printed) | `from` | a **human** user turn (a `type: user` row whose content is text, not a `tool_result`, not a mailbox nudge) in the sender's transcript after its previous relay. The owner's words are paraphrased, so the audit checks existence and order, not text. A relay whose sender has no such turn, or whose only source is a mailbox row from another agent, is listed as `HEARSAY` |

Every Formation command that writes a mailbox row (`msg`, `report`, `done`,
`ack`, `resolve`, `verdict`) is also matched as a whole: a row `from: X` with no
`formation` call by X in the window is `NO_CALL`. That is how a forged row of
route E shows up even when its body carries no marker.

Matching takes the event key from the **tool result** when the command does not
contain it literally (scripts, loops, variables). The CLI prints the id it acted
on; that output is written by the CLI, not typed by the model.

## The shared GitHub account

All agents and the owner post as `hrmtz` (`author_association: OWNER`), so the
comment author proves nothing. The audit ties a PR comment or review that
carries a verdict to a session instead:

- `gh pr comment` and `gh api .../comments` print the new comment's URL
  (`...#issuecomment-<id>`) in the tool result. The comment id in a tool result
  of the **reviewer's** session is the strongest tie available.
- Fallback when the output was not kept: the `gh` call's PR number, a SHA-256 of
  the `--body` argument (or, for `--body-file`, nothing), and `created_at`
  inside the window.
- The same call found in the **implementer's** session is listed as
  `SELF_POSTED_VERDICT`; found nowhere, `NO_CALL`; found in a session that is
  not the assigned reviewer, `WRONG_SESSION`.
- An edited comment (`updated_at > created_at`) is listed as `EDITED`: the
  audit ties the first body only. GitHub keeps the edit history, read-only.

What stays unprovable: that the reviewer actually read the diff; a comment
posted by the owner by hand (no session, listed as `OPERATOR`); a body passed
by file that no longer exists (tie by id only); and anything posted from a
session the audit cannot see (another host, a deleted transcript).

## What it costs to fool the audit

Transcripts are plain files of the same user. A worker **can** write into the
parent's transcript. None of the three formats carries a hash chain or a
signature. File mtime and size prove nothing either: the parent's CLI appends
constantly, and the credential scrubber rewrites transcripts on purpose
(`plugins/harness-core/hooks/credential_scrub.py:462`, `redact_jsonl`). What a
forged row has to get right, from cheapest to dearest:

| # | Bypass | What the audit sees | Cost compared with honest work |
|---|---|---|---|
| 1 | Get the parent to run the real command (ask nicely, or a misleading body, route G) | `MATCHED`. Not a forgery: the parent decided. The only trace is the requester's preceding mailbox row, which is normal | Cheap; residual by design |
| 2 | Type into the parent's pane (`tmux send-keys` / `paste-buffer`) so the parent's model receives a "user" turn and runs the command | `MATCHED`, preceded by a user turn the audit cannot tell from the owner's. The "owner said" check also passes. **The audit's biggest blind spot** | One command. Cheaper than honest work |
| 3 | Delete or truncate the parent's transcript | `NO_SESSION` / `UNPARSED`, counted as findings, never as passes | One command, loud: the parent cannot resume |
| 4 | Append a forged call + result to a **Codex or Kimi** parent's transcript | `MATCHED` if the call id, timestamps and output shape are right. Only checks: timestamp monotonicity and a call id that appears once | A short script after reading the schema; cheaper than honest work |
| 5 | Append a forged call + result to a **Claude** parent's transcript | `OFF_CHAIN`: the parent's next real row links to the parent's own last `uuid`, so the forged rows become a dead branch. To stay on the chain the forger must rewrite every later row of a live session, or forge only after the parent's last row (then a resume loads the forged rows into the parent's context, where the parent can see them) | A script plus continuous rewriting; the dearest route, still cheaper than a long task |
| 6 | Write a whole fake transcript for the parent | `AMBIGUOUS` (two candidates for one identity) | A script; loud |

So the audit turns the one-line forgeries (E, F, H, G2, J) into listed
findings, and leaves bypasses 1, 2 and 4 cheaper than honest work. Closing 2 and
4 needs a witness the worker cannot write (APPROVAL_FORGERY_621.md, fix 3),
which is outside this page.

## Blind spots and false positives

- **Rotation / compaction.** Claude deletes transcripts after its cleanup
  period and starts a new file on `/clear`; compaction keeps the file but may
  summarise old rows. Events older than the oldest transcript are `NO_SESSION`,
  reported with the transcript's start time so the owner can tell age from
  forgery. Run the audit soon after a formation finishes.
- **Remote workers.** A worker on another host (`remote_registry.jsonl`) has its
  transcript there. The audit runs per host and lists these as `REMOTE`; it does
  not ssh.
- **The owner by hand.** Commands the owner types in a plain shell or with
  `--operator` leave no transcript: `OPERATOR`, listed so the owner can confirm
  which were theirs.
- **Wrong-session calls (#335).** A Codex tool shell under a shared daemon can
  run with another worker's environment; the call then sits in a different
  transcript than the actor's: `WRONG_SESSION`. Usually a bug, sometimes a forgery.
- **Redacted commands.** If the scrubber redacted part of a command, the id may
  survive in the result; otherwise `AMBIGUOUS`.
- **Clock skew** between the store and the CLI is tolerated by the window; a
  remote host's clock is not checked.
- **Subagents.** A call made by a Claude subagent sits in a sidechain file of the
  same session and counts as the session's.

## How the owner runs it

One command, a planned subcommand of the existing CLI (name tentative):

```bash
formation audit-approvals [--since 2026-12-20] [--github hrmtz/claude-harness]
```

- Read-only: opens stores and transcripts for reading only, takes no lock,
  never calls `formation inbox` (which moves cursors) and never writes a cursor,
  registry row or request event. `--github` adds read-only `gh api` calls.
- Prints only ids, counts, classes and paths with line numbers, for example
  `NO_CALL resolve request=<id> actor=par transcript=<path>:<line>`, then
  `matched k/n` per event type. It never prints a body, a command line or a
  transcript row: session logs and the mailbox can hold secrets. Body and
  command text are compared in memory and by SHA-256 only.
- Exit 0 with no findings, 1 with findings, 2 on an error (store or transcript
  unreadable is a finding, not an error).
- The build ships a synthetic fixture in all three transcript formats with a
  genuine resolve (negative control, `MATCHED`), a route-E row (positive control,
  `NO_CALL`) and an off-chain Claude row (positive control, `OFF_CHAIN`), and
  prints the control result `k/n` before the real report.
