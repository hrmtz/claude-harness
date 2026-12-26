# Hand a running worker to a new parent (#538)

> **Status:** implemented (`formation reparent`, `lib/reparent.py`).

Use the [interim handoff procedure](../../skills/formation/remote.md#hand-off-a-lead-with-remote-children-538)
on installations without this command. Source references below describe
the original behavior relative to
`plugins/harness-formation/` at [c66de05](https://github.com/hrmtz/claude-harness/tree/c66de051d07737845559ebc351d488030f104833/plugins/harness-formation).

Move one or more named direct children in a single host-1 transaction.
Validate the whole list before changing any child. A child spawned later,
the successor's own parent and
grandchildren stay where they are. The [manual swap](https://github.com/hrmtz/claude-harness/issues/538#issuecomment-7984275187)
kept the old name on a different pane. Here both leads keep their names
and panes. The route, open ASKs and each selected child's unread mail move,
except for order notifications (#891).

## Command and authority

For children `W ...`, old parent `O` in host-1 pane `P` and new parent `N` in
host-1 pane `Q`, use the following commands.

| Command | Who may run it | Effect |
| --- | --- | --- |
| `formation reparent O N W ...` | O or the operator | Approve and apply the named set immediately. |
| `formation reparent --approve O N W ...` | O | Verify the exact move, persist consent and print a handoff id H. No route changes. |
| `formation reparent --apply H` | O, the approved N or the operator | Apply or resume exactly that move. Print the routes, counts and outcome. |
| `formation reparent --cancel H` | O or the operator | Revoke an unused approval. A move already in progress must be recovered first. |

Run `mailbox_require_identity` in the invoking shell and `remote_require_stores`
before creating state. Skip the default registry bootstrap for this verb
(`bin/formation:63-91`, `bin/formation:823-839`). Use the canonical mailbox,
registry, requests and reviews even for the operator.

* **O** needs the #335 ancestry proof, context `worker` or `pane`, lock
  `@formation_identity_locked=O` and pane P matching W's recorded route
  at approval. When **N** applies, require the corresponding proof for N
  and Q and O's consent to that exact destination. Resolve
  each live endpoint uniquely, require any registered id and pane to agree,
  and recheck under lock. Reject plain `lead`, a legacy alias alone, inherited
  environment claims as proof, and ambiguous or recycled panes
  (`lib/mailbox_delivery.sh:117-158`, `lib/mailbox_delivery.sh:255-306`,
  `lib/mailbox_delivery.sh:460-570`). N can finish after O exits if the
  recorded source still matches and neither O nor P has been reassigned.
* **Operator** requires both `context=operator` and the explicit global
  `formation --operator reparent ...` form. Only this path may originate
  a move when O's registry row and pane have disappeared. Use
  `formation --operator reparent O N W ...` from a terminal outside tmux.
  Read the old route from each child's own row. Never recreate O or
  signal its former pane. Still verify every W and a live locked N.
  Only the operator may resume an operator-initiated handoff. Dropping
  `TMUX` or setting the flag in a pane grants no authority
  (`bin/formation:24-29`, `lib/mailbox_delivery.sh:328-383`,
  `lib/mailbox_delivery.sh:391-431`). As with #335 this prevents accidental
  misattribution. A user who can directly edit the stores is trusted
  (`lib/mailbox_delivery.sh:177-184`).
* New host-1 file `formation/reparent/H/plan.json` under `$FORMATION_HOME`
  (directories 0700, files 0600) holds each record. Bind H (a fresh
  UUID), approver, O/P, N/Q, each W, host, pane, session id, local tmux server
  and pane process ids, creation time and phase. Include the lead session
  ids where registered. Bind a remote worker to its registration UUID
  and host label. No bearer, question or message body belongs here.
  H identifies the record. A mailbox message, a generic ASK acknowledgement
  or possession of H alone grants nothing. Repeating the same outstanding
  approval returns H. Cancel before replacing a different approval.
  Cancellation marks the record `cancelled`. A new approval after
  cancellation or completion gets a new H. An old
  receipt cannot repeat a move after a reversal.

**Exit contract.** Return 0 for success, including an exact completed retry.
Return 2 for syntax, malformed or reserved ids, unknown worker or equal
endpoints. Return 8 for failed proof, wrong actor, noncanonical stores,
absent or revoked consent, or a mismatched H. Return 5 for conflicting
state, including duplicate rows, a local/remote collision, closed or
changed registration, stale pane, different parent, self-parenting or a
cycle (walk N's parent chain). Leave null local routes to `repair-parent`
(`bin/formation:283-312`, `bin/formation:3110-3139`). Return 7 for an I/O,
journal or verification failure and 75 for bounded lock contention.
On interruption after the journal is durable, name W, H and the recovery
path. Never imply a partial move was rolled back.

## State before and after

Both registries, the mailbox and the request log are on **host 1**.
Paths below start at `$FORMATION_HOME`. Distinguish W's own pane from P
and Q even if a host-2 pane happens to have the same number.

| Object | Before → after | Evidence |
| --- | --- | --- |
| Local `formation/registry.jsonl`, unique row `.id=W` | `parent_id: O → N`, `parent_pane: P → Q`, `parent_route_state` stays `ROUTABLE`, `parent_route_reason` stays null. Keep other fields, including any prior repair provenance. | `bin/formation:112-142`, `bin/formation:364-376` |
| W's local tmux pane | `@formation_parent_id: O → N`, `@formation_parent_pane: P → Q`. Read back both. Relay approval checks and mail nudge compare both to the row. | `bin/formation:2194-2202`, `lib/mailbox_relay.sh:111-130`, `bin/formation-mail-nudge:283-307` |
| Remote `formation/remote_registry.jsonl` | Require W's **last row** to be active. Append a full copy with `parent_id: O → N` and `parent_pane: P → Q`. Preserve `id`, `host`, `pane_id`, `session_id`, `token_sha256`, `state`, `registered`, `origin`, `mail_floor`, `heartbeat_interval_s`, `cli`, `account`, `model_family` and absent fields. No local W row. | `bin/formation:931-955`, `lib/mailbox_delivery.sh:190-195`, `bin/formation-remote-ingest:172-195` |
| `requests/events.jsonl` | Take the latest valid snapshot per `request_id`. For every `worker_id=W`, `parent_id=O`, `closed=false`, `state=WAITING_PARENT`, append a full snapshot with `parent_id=N`, `event=reparent`, fresh `updated_at`. Keep request id, worker, question, `next_state`, state, closed flag, `created_at` and any `msg_id`. Preserve prior events. | `lib/requests.sh:34-54`, `lib/requests.sh:92-99`, `lib/requests.sh:142-169`, `bin/formation:3596-3616` |
| `DONE_UNACKED` | If an unread typed DONE moves, update its pending event's `parent_id` and `mailbox_seq`. Keep the original DONE id across moves. Already read DONEs, closed ASKs, unrelated requests and existing review managers stay put. | `lib/requests.sh:172-208`, `bin/formation:2674-2696`, `bin/formation:3512-3528`, `bin/formation:3666-3686` |
| O, N and W identities | No row swaps. Preserve `id`, `pane_id`, `session_name`, `session_id`, `briefing`, `spawned`, `goal`, `account`, `task`, `cli`, `model_family`, `exclusive_input`. Keep `@formation_identity_locked`, `@formation_id`, chassis, titles, window names and both leads' parent options. | `bin/formation:124-142`, `bin/formation:1636-1639`, `bin/formation:2110-2116`, `bin/formation:2186-2206` |
| Relays and cursors | Keep each id/pane relay, `relay_state`, `relay_pid`, `relay_reason`, `relay_log`, `relay_updated`, `.relay_pid`, `.relay_ready`, `.relay_starting_pid`, and each `mailbox/cursor/<id>.txt`. No cursor transfer. A running relay observes fresh sequences as usual. | `bin/formation:449-478`, `bin/formation:1683-1706`, `lib/mailbox_relay.sh:29-36`, `lib/mailbox_relay.sh:133-159`, `lib/mailbox.sh:8-15`, `lib/mailbox.sh:169-198` |

### Unread mail

Freeze O's cursor and the mailbox snapshot under lock. A missing cursor
means zero, including after a reap (`bin/formation:3466-3470`). Reject
corrupt counters. Move rows with `from=W`, `to=O` and `seq > cursor[O]`.
Skip `kind=order` in either direction. The order ledger keeps its original parties.
Do not cross a known worker session mismatch. Recheck each candidate
with `is_credential_like` (`lib/redact.sh:11-36`) before saving preimages.
Leave a matching row at O. Record only its sequence in the receipt's
`skipped_credential_seqs`. Leave all other rows and both cursors intact.
An open ASK moves even if its envelope was read.

Replace `mailbox/log.jsonl` atomically. Remove the selected rows and
append each once in original sequence order with `to=N`, a new `seq`
above the log maximum, `mailbox/log.jsonl.seq` and N's cursor, and
`reparented_from` recording H, the old recipient and sequence. Advance
the sequence counter. Preserve the decoded body byte for byte, including
trailing newlines, plus the timestamp, sender, session, kind, row id and
any `msg_id`. Keeping only one live row per message preserves ingest
deduplication (`lib/mailbox.sh:107-152`). For DONE identity carry the
original sequence and recipient through reversals (`lib/requests.sh:175-185`).

For example, O has read through 99 and N through 120. W sent 99 and
100 to O. A sibling sent 101 to O. With no higher sequence, only 100
moves, becoming 121 for N. O can still read 101. Resume uses H and
the source sequence to recognize 121, even after another sender appends.

### What host 2 sees

No SSH, host-2 write, respawn or credential rotation is needed. The
launcher's `FORMATION_PARENT` and bootstrap text still name O. Keep
`@formation_identity_locked`, `@formation_spawn_id`, `$FORMATION_REMOTE_DIR/w/W`,
`s/<uuid>/{pane,token,cursor}`, the CLI and heartbeat loop intact
(`bin/formation:1196-1222`, `bin/formation-remote-pane.sh:198-228`,
`bin/formation-remote.sh:51-112`, `bin/formation-remote.sh:124-154`).

* The v1 client sends `to` only for `msg`. Ingest checks framing, off-pane
  origin, W's latest active row, host label, worker pane, token digest
  and valid parent id. Keep body and credential checks. For `report`,
  `done` and `ask`, recipient O becomes N. **`parent_pane` matters**.
  Ingest checks the identity at Q before signaling. If that fails the row
  stays addressed to N for pull (`bin/formation-remote.sh:42-49`,
  `bin/formation-remote.sh:233-243`, `bin/formation-remote-ingest:123-196`,
  `bin/formation-remote-ingest:210-215`, `bin/formation-remote-ingest:271-284`).
* `inbox`, `ask` and both ends of `msg` require `state=active`,
  `origin=spawn` and a valid integer `mail_floor`. For `msg` the recipient
  must also share the sender's host label. Both `msg O` and `msg N` fail
  with 2 (`reason=recipient` for ids valid in the frame). Host-2
  `formation msg` also has a separate direct-local-child path. Use the
  remote client for parent reports. Manual and old registrations without
  spawn eligibility retain report/done only. Keep the inbox floor,
  heartbeat interval, UUID and tick checks and the host-1 receipt file
  `formation/remote-heartbeat.<uuid>`
  (`lib/mailbox.sh:53-58`, `bin/formation-remote-ingest:31-35`,
  `bin/formation-remote-ingest:68-80`, `bin/formation-remote-ingest:177-208`,
  `bin/formation:2393-2458`).
* On host 1, `remote-close W` authority moves from O to N. Monitoring
  follows the latest parent. For an eligible W, ordinary host-1 `msg W`
  stays available to other verified senders including O (`bin/formation:1103-1138`,
  `bin/formation:2476-2494`, `bin/formation:3240-3249`).

## Commit and recovery

The short-lived host-1 commands that admit parent traffic, read a local
inbox, close decisions or retire a child hold a shared `flock` on the
`formation/` directory across lookup and use. Remote ingest joins before
looking up a report, ASK or DONE. A follower only reads metadata. Never
hold this lock across the follow loop, SSH or relay startup.

For a handoff, a single foreground owner takes that directory lock
exclusively, then `formation/registry.lock`, `requests/events.jsonl.lock`
and `mailbox/log.jsonl.lock`, each bounded to ten seconds. Keep the
registration order (`bin/formation:871-905`, `bin/formation:1142-1164`,
`lib/requests.sh:12-20`, `lib/mailbox.sh:89-105`). Use `flock` on both
platforms (`lib/portable.sh:103-121`). Never reacquire an owned lock.

**Keep lock descriptors private.** Open them non-inheritable in the
foreground owner (Python 3 `fcntl.flock`, `close_fds=True` for bounded
tmux or parser calls). No child inherits `registry.lock`. Start no daemon
and send no notification inside the transaction. The current
`start_mailbox_relay` backgrounds `nohup` with optional `setsid` and
redirects only standard streams. It would pass an open fd 202 through and
then try to take the same lock in `registry_set_relay_state`. The spawn path
calls it **after** the `registry_add_unique` subshell releases 202
(`bin/formation:196-211`, `bin/formation:458-478`, `bin/formation:1693-1706`,
`bin/formation:2296-2303`, `bin/formation:2349-2352`). Reparent never calls it.

For each write, stage a complete file beside its destination, keep its
permissions, flush and fsync, atomically replace it and fsync the directory.
For logical appends retain the original bytes, terminate a missing final
newline and add the new snapshots together. A torn remote line would
invalidate every registration. Use the durable replacement pattern in
`lib/requests.sh:279-351`. There is no atomic rename across the three stores.

1. **Prepare.** Check the whole set under lock. Verify W's old route
   and both local options. A closed latest remote row is final. Reduce
   ASKs by request id and match W and O, even when O has no row. The
   ASK schema has no session field (`lib/requests.sh:148-151`). Snapshot
   the selected rows, options, decisions and unread mail privately under
   `$FORMATION_HOME/formation/reparent/H/`. A crash before publishing
   `formation/reparent/pending` leaves all routes untouched.
2. **Apply.** Publish H and its participants in the pending marker.
   Recheck each local pane's identity, set and read back its two parent
   options (`bin/formation:218-266`, `bin/formation:381-405`). Never use
   a host-2 pane as a local target. Publish the registry changes, then
   the mailbox and sequence counter, then the full decision snapshots.
   An interrupted operation keeps its marker. Affected senders, readers,
   lifecycle commands and decision writers must wait for recovery. Other
   workers can keep sending. Skip mailbox retention while pending.
3. **Complete.** Verify the result, store the receipt and remove the
   marker before releasing the locks in reverse order. The whole batch
   becomes usable together. Ordinary write failures restore preimages
   under lock. An unsuccessful rollback keeps the marker.
4. **Resume.** Run `formation reparent --apply H` as an authorized actor.
   Use the saved selection. Accept only the bound before or after values.
   Repair a half-written pair of pane options. Skip a registry update
   already visible, find transferred mail by (H, old seq), repair a
   lagging counter and skip each already moved request. Recheck saved
   bodies against the mailbox policy before any replay. Keep unrelated
   changes. Never reopen a closed request. After a crash between receipt
   and marker removal only the marker needs clearing. A completed H
   returns the receipt without delivery. Refuse drift with 5. Reconcile
   changed identities against the private preimages before resuming.
   Never target a reused pane or restore a whole stale store.

### Concurrent commands

The shared lock covers local parent resolution through append and remote
admission through request and mailbox writes. The old lookup alone would
allow stale delivery (`lib/mailbox_delivery.sh:557-567`,
`bin/formation-remote-ingest:159-170`, `bin/formation:3545-3562`).
An inbox pull must finish marking its cursor before unread selection.
An ACK that wins first stays closed. If the handoff wins, O's ACK returns
5 without a reply or nudge (`bin/formation:3594-3616`,
`lib/requests.sh:211-245`). N sees open decisions even without a new
badge (`bin/formation:3353-3383`).

Keep the remote `(worker, msg_id)` lookup and body and recipient checks.
A retry finds a moved envelope at N or repairs a missing one. An already
read envelope remains addressed to O and conflicts with a retry to N
(ingest 2, client 75 after a lost reply). Reconcile by message or request
id without resending (`lib/mailbox.sh:107-124`,
`bin/formation-remote-ingest:216-263`, `bin/formation-remote.sh:301-304`,
`bin/formation-remote.sh:340-346`).

## Live handoff and rollback

Keep W running. Tell W who took over. Use `report`, `ask` and `done`
for the current parent. Local commands refresh inherited launch values
from the registry. A local `msg` to a stale inherited parent can exit 8
(`bin/formation:2460-2470`, `bin/formation:3497-3565`). N pulls its inbox
immediately and arms `inbox --follow`. O drains late mail and hands off
outstanding approvals. The relay may already have marked a visible
dialog as announced (`lib/mailbox_relay.sh:99-109`). Verify a fresh report
at N and check all moved request ids before retiring O.

To undo a completed move, verify O is live again. N or the operator runs
`formation reparent N O W ...` with the same worker list. Only still-open
ASKs and currently unread mail move back. Read history, cursors and
completed decisions stay intact. For a partial move resume H first.

## Acceptance tests for implementation

Use the worktree's `bin/formation`, private homes, `FORMATION_TEST_FIXTURE=1`,
unset inherited tmux variables and two private `tmux -S` sockets. Use the
fake SSH transports and real off-pane ingest from `tests/remote_fixture.sh:23-48`
and `tests/remote_fixture.sh:121-216`. Drive real pane callers as in
`tests/test_remote_inbox.sh:21-107`. No real model, remote host or live
registry. Count positive and negative cases separately as passed/total.

1. Move local and remote siblings together. Assert pre-move delivery
   to O, post-move delivery to N only, unchanged unselected child,
   grandchild, locks, window names, relay pids, cursors, floor and heartbeat.
   Match a fresh host-2 report sequence in N's inbox and verify Q's badge.
2. Exercise O, approved N after O exits, and the explicit outside operator
   with both O's registry row and pane gone.
   Refuse a third pane, stale approval, changed session, forged environment,
   in-pane operator flag, cycle, ambiguous or closed row and corrupt store.
   Compare preimages on refusal. Verify cancellation, repeat and reversal.
3. Move multiple open ASKs, preserve closed and unrelated requests,
   compact requests, reject O's ACK/resolve (5), accept N's and pull the
   single reply on host 2. Reject O's remote-close (8), accept N's last.
   Reject both lead `msg` targets, preserve eligible peer delivery and
   manual report/done. Reject wrong host, pane, digest and ineligible peer.
4. With cursors 99 and 120, move only W's unread 100, preserving the
   sibling's 101 and the original read 99. Check byte equality, exactly
   one delivery after an interrupted resume, remote retry and DONE identity.
5. Pause an ASK after route lookup and an ACK after its first parent check.
   Exercise both lock orders, lost SSH receipts, same-id retries and a
   missing ASK envelope. Require one decision and no stale close or copy.
6. Interrupt after each durable step and each option write. Resume twice,
   compare event counts and verify no unrelated write was lost. Inject a
   failed rename and a recycled pane. A helper kept alive past its parent
   must hold no registry descriptor. Prove an independent exclusive lock
   fails during the transaction and succeeds immediately after exit or
   forced termination. Require remote status to remain readable afterwards.
