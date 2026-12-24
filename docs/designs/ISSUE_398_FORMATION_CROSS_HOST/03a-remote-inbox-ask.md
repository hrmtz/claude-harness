# S3a — remote inbox and ask: pull paths for host-2 workers (#398)

> **Status:** implemented (`bin/formation-remote.sh`).

Status when written: draft r3 (r1: Claude×3 REVISE, codex REJECT; r2: sec GO-WITH-REVISE, ops REVISE, codex REJECT C03–C05/H09–H11) · Epic: #398
Builds on S1 (ingest) and S2 (spawn + proof, PR #412) · Premises: `03a-remote-inbox-ask_REFINEMENT.md` (R1–R12)

## 0. Scope

A worker spawned on host 2 (S2) can read its mail and ask its parent:

- `formation-remote.sh inbox` prints one page of the rows addressed to it, in the same
  untrusted-data envelope as a local `formation inbox`, and advances a read cursor kept **on host 2**.
- `formation-remote.sh ask "<question>"` creates one request and one `[ASK request_id=…]` row for
  its parent, as a local `formation ask` does, and prints the request id.
- On host 1, the parent's `formation msg <remote id>` appends a row instead of exiting 2, and
  `resolve`/`ack` for a remote worker exit 0 with `signal=unavailable` instead of 4, sending no
  keystrokes. The worker sees both on its next `inbox`.

**Out of S3a:** badges on host 2 pushed by host 1's relay (S3b); `inbox --follow`, `--count` and
the unread hooks on host 2 (S3b uses the badge); `ask --next-state`; inbox/ask from the S1 manual
path; heartbeat (S4).

### Threat model

Unchanged (accidental misattribution). Reads are a new capability: a frame admitted by the S1/S2
gate can now read that spawn's rows. No new credential; nothing new crosses hosts except mailbox
rows addressed to that worker.

### Invariants (local; S1 I1–I6, S2 I7–I11, epic E1–E5 inherited)

- **I12 host 1 is stateless for remote reads.** A remote `inbox` writes nothing on host 1 (no
  cursor, badge or lock file); repeating it changes nothing there.
- **I13 reads are scoped to this spawn.** Only rows with `.to ==` the proven worker id **and**
  `.seq > mail_floor`, where `mail_floor` is the log's max seq when this spawn's row was written
  (a reaped local id reused by a remote spawn must not replay the old holder's mail). No pane
  alias, no other id; integer seqs only.
- **I14 the host-2 cursor never skips an unprinted row and never moves back.** It advances only
  after the page was written to stdout and stdout closed successfully, under a host-2 lock that
  re-reads it and keeps the maximum.
- **I15 one ask per invocation**, even when the parent resolves between a lost reply and the retry:
  the key is `(worker, msg_id)` on the `[ASK …]` mailbox row.
- **I16 remote recipients get no keystrokes and no exit 4.** `msg` to an eligible remote id (§1.2)
  and `resolve`/`ack` for any remote id append durably, report `signal=unavailable`, and make no
  signal or mutation call for that recipient (identity reads of the caller's own pane are as today).
  `resolve`/`ack` never gain a live-pane fallback.
- **I4** local `inbox`/`ask`/`msg`/`resolve`/`ack` behave as today (unchanged suites; byte-identical
  render on golden rows, including the unresolved-ASK and `(empty)` cases).

## 1. Interfaces

### 1.1 Shared code (no local behavior change)

- The row renderer (the mailbox part of `cmd_inbox`, not its unresolved-ASK section) moves to
  `lib/mailbox.sh` as `MAILBOX_RENDER_JQ`; `cmd_inbox` uses it unchanged.
- The ingest sources `lib/requests.sh` only after it has fixed the canonical home (S1 §1.1), so the
  request log is the canonical one.

### 1.2 Spawn row and recipient rules (host 1)

- `spawn_remote` (S2) records `mail_floor`: inside its `registry.lock` section it also takes the
  mailbox writer lock (`flock -w 10` on `log.jsonl.lock`; order registry → mailbox, which no path
  reverses), reads the max integer seq and appends the row before releasing both (r3, codex C03:
  no append to the old id can land between the floor and the row). Before that, also bounded
  (`flock -w 10` on the request lock; failure refuses), it refuses an id that has unresolved
  requests or that is the `parent_id` of any local or active remote row (its children would report
  to the new holder), and requires the canonical request store, as for the mailbox.
  `remote-register` (manual) applies the same unresolved/parent refusal (codex H10).
- **Eligibility**: inbox/ask and remote `msg` require an active `origin:"spawn"` row with an integer
  `mail_floor`. S2-era rows without it stay report/done-only (codex C04, R2-SEC-1).
- `msg`: (1) local registry without the live-pane fallback (`mailbox_resolve_recipient … 0`);
  (2) an eligible remote row → remote path; (3) any other remote row for the id → exit 2;
  (4) otherwise the existing live-pane fallback. Remote path: `--inject` → exit 2 before appending;
  else `mailbox_append`, print `appended seq=…` and `signal=unavailable (remote worker reads it
  with inbox)`, exit 0.
- `resolve`/`ack` keep today's `registry_get` lookup (no live fallback, codex H09). When that finds
  no local row and **any** remote row exists for the worker (active, closed or manual): transition
  and append the row as today, no `@formation_status`, no signal, no nudge, print
  `signal=unavailable`, exit 0 — so a parent can always close an ask of a worker that died
  (OPS2-1). The remote path requires the canonical mailbox and request store.

### 1.3 Ingest verbs (`bin/formation-remote-ingest`)

`verb=report|done|inbox|ask`; header keys unchanged; the gate additionally requires
`origin == "spawn"` for `inbox`/`ask`.

- **`inbox`** — body exactly `after=<seq>` (`^after=(0|[1-9][0-9]{0,17})$`). Read the log once
  (read-only, tolerant per-line parse, integer seqs only), select `.to == worker and .seq >
  max(after, mail_floor)`, ascending. Page: always the first row, then further rows while the
  rendered page stays ≤ 32 KiB, at most 50 rows. A first row whose body exceeds 24 KiB is cut there
  with a fixed marker `… [truncated: <n> bytes total, seq <s>]`. Render with `MAILBOX_RENDER_JQ`.
  Reply one line `ok verb=inbox through=<seq> more=<0|1> bytes=<n> data=<base64>` using
  `encode_base64($text, "")` (no wrapping); `through` = last returned seq, or `max(after,
  mail_floor)` when none; exit 0. The text never passes through `$(...)`.
- **`ask`** — body = question (credential refusal 3). The idempotency key `(worker, msg_id)` is
  stored **in the request event** (r3, codex C05): `request_create` gains an optional 5th argument
  `msg_id`; with it, under the request lock (bounded), it first looks for any request of that worker
  with that `msg_id` in **any** state and returns it, else creates one carrying `msg_id`. Without
  the argument it is unchanged (I4). The ingest re-reads the request by id. If that read fails
  or the new event is missing, the outcome is ambiguous. The client retries with the same key (§5 B1).
  Then, under the transport lock, if no mailbox row `from == worker and .msg_id == msg_id` exists,
  append `[ASK request_id=…] <question>` with `mailbox_append … <session> 0 <msg_id>` (S1 checked
  path, 24 h retention). Signal the parent as `report` does on a fresh row, and on a duplicate only
  while the request is still open. Reply `ok verb=ask request_id=<id> seq=<n> dup=<0|1>
  signal=<…>`, exit 0 or 4.

### 1.4 Client (`bin/formation-remote.sh`)

- `inbox` (no argument) and `ask "<question>"`, proof mode only (else exit 2).
- `inbox` = **one page per call**: frame `after=<cursor>` (`D/s/<uuid>/cursor`, absent = 0);
  validate the reply (`through`, `more`, `bytes` integers; `data` strict base64, length a multiple
  of 4); decode with perl `MIME::Base64` straight to stdout; perl checks the decoded length equals
  `bytes` and that `close(STDOUT)` succeeded; then, under the helper's perl lock on `D/lock` with
  the claim re-checked, re-read the cursor and write `max(cursor, through)` (temp + `mv`).
  `more=1` → print `(more unread: run inbox again)`. No rows → `(empty)`. Ambiguous transport →
  exit 75 "nothing was marked read; retry is safe".
- `ask`: one frame, the S1 retry loop with the same msg_id; print the request id.

### 1.5 Seed

`spawn_remote`'s seed replaces "inbox/ask/msg are not available" with: read mail with
`<client> inbox` (after each report and while waiting), ask with `<client> ask "<question>"`.

## 2. Executable checks (new `tests/test_remote_inbox.sh` in CI, reusing the S2 two-server fixture)

1. Inbox: parent `msg`s the remote worker twice → one `inbox` prints both rows, byte-identical to
   `MAILBOX_RENDER_JQ` on the same rows (trailing newline kept); the next call prints `(empty)`.
2. Paging: 120 rows → `more=1` pages, each row printed exactly once across calls, in order.
3. Oversized: a 100 KiB `msg` followed by a RESOLVE → first call prints the truncated row with the
   marker, the next prints the RESOLVE; no call returns `more=1` without progress.
4. I14: stdout to `/dev/full` → non-zero, cursor unchanged; a reply cut mid-base64 or wrapped (fake
   transport) → rejected, cursor unchanged; two concurrent `inbox` with independent FIFOs → final
   cursor = max, never decreases.
5. I13: rows to another worker, to `pane-<N>` equal to the host-2 pane number, to the parent, and
   rows to the same id written **before** this spawn (local worker reaped, id reused) are never
   returned; wrong token/other pane → 8, no data; a manual (`remote-register`) row → inbox/ask
   refused.
6. I12: every file under host 1's `FORMATION_HOME` except the mailbox log and request log is
   unchanged (checksummed listing before/after) across remote inbox calls.
7. Ask: one ask → one request and one `[ASK …]` row; lost reply → parent `ack` → retry → still one
   request and one row (`dup=1`), same request id; credential-shaped question → 3; a parent with a
   non-canonical request store → spawn refused.
8. Parent → remote: `msg <remote id>` exit 0, `signal=unavailable`, no signal/mutation tmux call for
   any pane (caller identity reads allowed); `--inject` → 2, no row; `resolve` → 0, no nudge; the
   worker's next inbox shows `[RESOLVE …]`. A local pane locked with the remote id gets no badge.
   Closed or manual remote id → `msg` exit 2.
9. Spawn refuses an id with unresolved requests or that is some row's `parent_id`; manual
   `remote-register` refuses the same; the spawn row carries `mail_floor`; every row to the old id
   appended before the spawn row (test holds the mailbox lock across the boundary) is unreadable; an S2-era row without `mail_floor` → inbox/ask refused, `msg` exit 2;
   request lock held → spawn refused within the bound.
9b. Ask: process killed right after the request event and before the `[ASK]` row → parent `ack`s
   the request → retry returns the same request id, appends the missing row once, creates no second
   request; `request_create` write failure (`/dev/full`) → `refused=2`.
9c. `resolve`/`ack` for a closed or manual remote worker → exit 0, `signal=unavailable`; a local pane
   that later locks the same id receives no nudge or keystroke.
10. I4: existing suites unchanged; golden render for local inbox (rows, unresolved ASK, empty).
11. Docs and portability: SKILL.md, the seed-text test updated, `test_docs_match_dispatch.py`,
    `check_portable_idioms.sh`, `bash -n` (3.2 where available).

## 3. Rollback

Revert the PR. Host-2 cursor files are inert. Rows already exchanged stay in the mailbox; the
`mail_floor` field is ignored by older code.

## 4. Deferred

S3b (badge push), S4 (heartbeat, status), S5 (macOS CI); MED/LOW items in
`.dual-magi-03a-remote-inbox-ask/DEFERRED.md`.

## 5. r3.1 — post-budget fixes (altitude checkpoint (c))

Round 3 (10 of 12 launches) did not reach plateau: codex REJECT (H12, H13; C03/C01/H01/H03
residuals), Claude sec R3-SEC-1 (HIGH), ops OPS3-1 (HIGH). All are local; per ultramagi's altitude
checkpoint (c) they are fixed in code and each is pinned by a test; the implementation bug-hunt is
the gate in place of the missing design plateau.

| fix | finding | change | pinned by |
|---|---|---|---|
| F1 | R3-SEC-1 | spawn (and manual `remote-register`) also refuse an id that appears in any unresolved review, in any role (requester, manager, reviewer). | test: open review naming the old holder as requester → spawn refused |
| F2 | OPS3-1 | Inside the registry section the request snapshot uses its own fd (`flock -s -w` on fd 204), never fd 202. | test: registry.lock still held (a second spawn of the id is blocked) while the request check runs |
| F3 | codex H12 | `request_create`'s 5-argument path propagates a snapshot/lookup failure (no create on error) and creates only on a successful "not found". The ingest's existing-row check requires the row's request id, `to` and body to match, else `refused=2 reason=msg_id`. | tests: one injected snapshot failure on retry → no second request; mismatched existing row → refused |
| F4 | codex H13 | All registry, request, review and mailbox lock waits in `spawn_remote` share a 30 s budget. Each wait is capped at 10 s. | Three consecutive 9 s waits leave about 3 s for the final registry lock. |
| F5 | codex H03 | spawn refuses an id whose `<id>.relay_pid` names a live relay (`mailbox_relay_alive`). | test: live fixture relay for the id → spawn refused |
| F6 | codex C03 residual, R3-SEC-2 | Accepted and documented: a sender that resolved the old local holder **before** its reap and appends **after** the new spawn row reaches the new holder (needs reap + respawn during one `msg`). §2 check 9 asserts only that nothing appended before the row is readable. | §2 check 9 (as reworded by this row) |
| B1 | ASK event without transport | If delivery fails after creating an event, exit 1 without a receipt. A retry can append the missing row. A conflicting replay still returns `refused=2 reason=msg_id`. | Break the mailbox sequence file, restore it before the retry and verify one event and one ASK row. |
| B2 | Slow SSH | Charge only elapsed lock waits against F4. S2's SSH timeouts (I8 and the §5 F3 launch allowance) apply separately. | Open and launch take over 30 s without contention. Spawn succeeds with the full 10 s final wait available. |
| B3 | Split review store | Validate the canonical review directory and log before initializing stores for either registration path. | Override each path with an open review in the canonical store. Exit 8 leaves no new files. |
| B4 | Concurrent registry write | Read remote recipients under a bounded shared registry lock. Name a damaged registry on stderr and exit 2. | A local live-pane delivery waits for a writer. A torn row is diagnosed on `msg`, `ack` and `resolve`. |
| B5 | Relay startup | Check the starting pid before the ready pid so F5 also covers promotion. | Both registration paths refuse a live relay before and after it publishes readiness. |
| B6 | SSH banners and logout text | Use the last valid receipt at a token boundary. A refusal needs a reason and matching exit code. | Noisy `inbox`, `ask` and `report` replies, NUL padding and misleading refusal suffixes. |
| B7 | Request store override | Verify stores before looking up the request. An existing local request can still be read without initializing an alternate store. | Missing overrides stay absent after `ack` and `resolve`. A separate local ASK still closes. |
