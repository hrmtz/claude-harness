# Hand a running worker to a new parent (#538)

**Proposal only.** Use the [interim handoff procedure](../../skills/formation/remote.md#hand-off-a-lead-with-remote-children-538)
until the command ships. Source references below are relative to
`plugins/harness-formation/` at [c66de05](https://github.com/hrmtz/claude-harness/tree/c66de051d07737845559ebc351d488030f104833/plugins/harness-formation).

Move one direct child at a time on host 1. Repeat for each local or remote
child in the handoff. Each move has its own receipt and can be reversed
independently. A child spawned later, the successor's own parent and
grandchildren stay where they are. The [manual swap](https://github.com/hrmtz/claude-harness/issues/538#issuecomment-7984275187)
kept the old name on a different pane. Here both leads keep their names
and panes. Only the child's route and its pending decisions move.

## Command and authority

For a child `W`, old parent `O` in host-1 pane `P` and new parent `N` in
host-1 pane `Q`, use these proposed commands.

| Command | Who may run it | Effect |
| --- | --- | --- |
| `formation reparent --approve W O N` | O or the operator | Verify the exact move, persist consent and print a handoff id H. No route changes. |
| `formation reparent --apply W H` | O, the approved N or the operator | Apply or resume exactly that move. Print W, old and new routes, moved request ids and outcome. |
| `formation reparent --cancel W H` | O or the operator | Revoke an unused approval. A move already in progress must be recovered first. |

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
  a move when O is gone. The operator must apply an operator-issued
  approval. It still verifies W and a live locked N. Dropping
  `TMUX` or setting the flag in a pane grants no authority
  (`bin/formation:24-29`, `lib/mailbox_delivery.sh:328-383`,
  `lib/mailbox_delivery.sh:391-431`). As with #335 this prevents accidental
  misattribution. A user who can directly edit the stores is trusted
  (`lib/mailbox_delivery.sh:177-184`).
* New host-1 file `formation/reparent/W.json` under `$FORMATION_HOME`
  (directory 0700, file 0600) holds one current record. Bind H (a fresh
  UUID), approver, O/P, N/Q, W, host, pane, session id, local tmux server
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
| Closed ASKs, other workers, `DONE_UNACKED` and existing reviews | Unchanged. Old DONEs remain bound to their original recipient. Existing reviews retain their manager. Drain them with O. New DONEs and new local review requests use the new route. | `lib/requests.sh:172-208`, `bin/formation:2674-2696`, `bin/formation:3512-3528`, `bin/formation:3666-3686` |
| O, N and W identities | No row swaps. Preserve `id`, `pane_id`, `session_name`, `session_id`, `briefing`, `spawned`, `goal`, `account`, `task`, `cli`, `model_family`, `exclusive_input`. Keep `@formation_identity_locked`, `@formation_id`, chassis, titles, window names and both leads' parent options. | `bin/formation:124-142`, `bin/formation:1636-1639`, `bin/formation:2110-2116`, `bin/formation:2186-2206` |
| Relays and mail | Keep each id/pane relay, `relay_state`, `relay_pid`, `relay_reason`, `relay_log`, `relay_updated`, `.relay_pid`, `.relay_ready`, `.relay_starting_pid`, badges, `mailbox/log.jsonl`, its `.seq` and `mailbox/cursor/<id>.txt`. No replay or cursor transfer. | `bin/formation:449-478`, `bin/formation:1683-1706`, `lib/mailbox_relay.sh:29-36`, `lib/mailbox_relay.sh:133-159`, `lib/mailbox.sh:8-15`, `lib/mailbox.sh:169-198` |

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

Use one foreground owner for the transaction. Acquire exclusive
`formation/registry.lock`, then `requests/events.jsonl.lock`, in the
registration order (`bin/formation:871-905`, `lib/requests.sh:12-20`).
Bound each wait to ten seconds. Use `flock` semantics on both platforms
(`lib/portable.sh:103-121`). Do not relock via a helper. Use the unlocked
request snapshot. The move writes no mailbox rows and needs neither
`transport.lock` nor the mailbox writer lock.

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

1. **Prepare.** With the locks held revalidate the approved identities,
   route, graph and child generation. Reject a closed last remote row.
   Check W's local options against O/P. Snapshot all matching
   open request ids at apply time. ASKs currently have no session field
   (`lib/requests.sh:148-151`). Scope by W and O exactly and surface the
   ids. Resolve any known earlier incarnation's ASKs before reuse.
   Persist the target row, options including unset bits and affected
   request preimages in a fresh private directory under
   `~/sanada_backup_persistent/formation_reparent_<H>/`. Record its
   path, the request ids and a fixed update
   timestamp in the journal and change `approved → applying`. Before
   this durable step a crash leaves the routes untouched. Retry prepares
   fresh preimages. For `applying`, use the saved preimages from step 1
   and resume at the first incomplete step.
2. **Change W.** For a local child, recheck its lock and pane process,
   set both parent options and verify them with `pane_option_snapshot`
   (`bin/formation:218-266`, `bin/formation:381-405`). Replace just W's
   row in the local registry. For a remote child publish the new active
   snapshot in the remote registry. Never use the remote pane as a local
   tmux target. Registry publication determines which parent receives
   newly admitted reports. A crash between option writes leaves O
   authoritative. Retry repairs only the still-old fields on the same
   pane. After publication N is authoritative even if ASKs still need work.
3. **Move decisions.** Publish the request snapshots above. Re-read
   the route, live local options and each request. Persist
   `applying → complete`, then unlock in reverse order. A crash after
   either file replacement leaves that step visible. On the same
   `--apply W H`, compare actual values to the recorded before and after
   values. Skip completed steps, including a matching last remote row
   or request snapshot. Never reopen a closed request, rewrite unrelated
   changes or append duplicates. A completed H only returns its receipt.
4. **On drift** stop with 5 and the journal path. If W or Q died or
   changed identity, the operator must reconcile the specific preimages
   and live registration under the same locks. Never write to a reused
   pane or copy a whole old file over subsequent work. Keep failed moves
   visible by W and H. Defer reap, prune, close and id reuse for W until
   recovery. Lifecycle writers must check for an applying record under
   the registry lock. Serialize local reap with this check **before** it
   kills the pane (`bin/formation:2934-2978`, `bin/formation:3411-3470`).

### Concurrent commands

The current identity lookup and remote admission can precede a mailbox
append (`lib/mailbox_delivery.sh:557-567`, `bin/formation-remote-ingest:159-170`).
An already admitted report or DONE can still reach O. Drain both addresses.
For ASKs the implementation needs two additional checks.

* While holding the request writer lock, `request_create` must check W's
  current generation and parent again before creating state. Read the
  atomically published route without reacquiring the registry lock. Refuse
  a stale admission before appending an event. This covers local and
  remote creation (`bin/formation:3545-3562`,
  `bin/formation-remote-ingest:225-250`, `lib/requests.sh:101-162`).
* Recheck `actor == current.parent_id` **inside** `request_transition` under
  that same writer lock. The current CLI check precedes the lock. An ACK
  that wins first stays closed. One that loses returns 5 without a reply
  or nudge. While W's journal is `applying`, refuse new ASKs and ASK
  transitions for W until recovery. Other children continue
  (`bin/formation:3594-3616`, `lib/requests.sh:211-245`).

Do not forward historical mail. A delayed ASK envelope can reach O
after the semantic request moved. N sees the open decision on
`formation inbox` even without a new badge (`bin/formation:3353-3383`).
Keep the exact remote `(worker, msg_id)` lookup, question check and
recipient/body conflict check. A retry can repair a missing envelope for
an open ASK at N. An existing row to O conflicts with a retry to N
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
`formation reparent --approve W N O`, then an authorized actor applies
the **new** H. Only still-open decisions move back. History, cursors and
completed decisions stay intact. For a partial move resume H first.

## Acceptance tests for implementation

Use the worktree's `bin/formation`, private homes, `FORMATION_TEST_FIXTURE=1`,
unset inherited tmux variables and two private `tmux -S` sockets. Use the
fake SSH transports and real off-pane ingest from `tests/remote_fixture.sh:23-48`
and `tests/remote_fixture.sh:121-216`. Drive real pane callers as in
`tests/test_remote_inbox.sh:21-107`. No real model, remote host or live
registry. Count positive and negative cases separately as passed/total.

1. Move local and remote siblings one at a time. Assert pre-move delivery
   to O, post-move delivery to N only, unchanged sibling and grandchild,
   locks, window names, relay pids, history, cursors, floor and heartbeat.
   Match a fresh host-2 report sequence in N's inbox and verify Q's badge.
2. Exercise O, approved N after O exits, and the explicit outside operator.
   Refuse a third pane, stale approval, changed session, forged environment,
   in-pane operator flag, cycle, ambiguous or closed row and corrupt store.
   Compare preimages on refusal. Verify cancellation, repeat and reversal.
3. Move multiple open ASKs, keep closed, unrelated and DONE records intact,
   compact requests, reject O's ACK/resolve (5), accept N's and pull the
   single reply on host 2. Reject O's remote-close (8), accept N's last.
   Reject both lead `msg` targets, preserve eligible peer delivery and
   manual report/done. Reject wrong host, pane, digest and ineligible peer.
4. Pause an ASK after route lookup and an ACK after its first parent check.
   Exercise both lock orders, lost SSH receipts, same-id retries and a
   missing ASK envelope. Require one decision and no stale close or copy.
5. Interrupt after each durable step and each option write. Resume twice,
   compare event counts and verify no unrelated write was lost. Inject a
   failed rename and a recycled pane. A helper kept alive past its parent
   must hold no registry descriptor. Prove an independent exclusive lock
   fails during the transaction and succeeds immediately after exit or
   forced termination. Require remote status to remain readable afterwards.
