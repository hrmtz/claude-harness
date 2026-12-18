# S3a remote inbox + ask — Phase 0 premise memo (#398)

Paths relative to `plugins/harness-formation/` on `feat/formation-cross-host-s2` (`aea3e68`, S2 PR
#412 open). Host 1 owns the mailbox; host 2 runs spawned workers (S2). Investigation: read-only
Explore pass + lead greps.

| premise_id | premise | receipt | status |
|---|---|---|---|
| R1 | `cmd_inbox` gates on `mailbox_require_identity` before any mode; over ssh with no pane the caller is `operator` and `inbox` cannot name a remote worker. | `bin/formation:2502-2503`; `lib/mailbox_delivery.sh:390-450` | verified |
| R2 | The read cursor is `$MAILBOX_DIR/cursor/<self>.txt`, one integer, written by temp + `mv` without a lock. Its only reader/writer is `cmd_inbox` (`mailbox_read`/`mailbox_mark_read`). | `lib/mailbox.sh:105-134`; `grep -n cursor bin/formation lib/*.sh bin/formation-* hooks/*.sh` → only cmd_inbox (`bin/formation:2665-2668`) and follow comments | verified |
| R3 | `mailbox_read` selects `.to == $self or .to == "pane-N"` with `.seq > cursor`; a remote read must pass no pane alias or it would read a host-1 pane's mail. | `lib/mailbox.sh:113-116` | verified |
| R4 | Inbox rendering (untrusted-data envelope, `ch`/`cb` control-char sanitizers, #37) is an inline jq program in `cmd_inbox`; it is not shared. | `bin/formation:2690-2700` | verified |
| R5 | `ask` = `require_worker_parent` → `request_create` (dedup open request with same worker/parent/question/next_state, flock 202) → `ensure_request_mailbox_message` (dedup by `[ASK request_id=` marker, flock 203) → signal parent → `update_own_status`; prints the request id. `ensure_request_mailbox_message` lives in `bin/formation`, not in a lib, so the ingest cannot call it without a move. | `sed -n '/^cmd_ask()/,/^}/p' bin/formation`; `lib/requests.sh:72-104`; `grep -n '^ensure_request_mailbox_message' bin/formation lib/*.sh` → bin/formation only | verified |
| R6 | `resolve`/`ack` for a worker not in the local registry: pane empty → `mailbox_signal_durable_row` and `mailbox_inject_waiting_request_nudge` → exit 4; for a local worker the nudge types keystrokes (`tmux_send_nudge`). A remote worker always gets exit 4 today. | `bin/formation:2878-2898`; Explore P9 | verified |
| R7 | `msg <remote id>` exits 2 "no such worker": `mailbox_resolve_recipient` only consults the local `registry.jsonl`. | `sed -n '/^cmd_msg()/,/^}/p' bin/formation` → `mailbox_resolve_recipient "$worker_id" "$REGISTRY" 0 \|\| { echo "no such worker" ; exit 2; }` | verified |
| R8 | The S1 ingest admits only `verb=report\|done`, 7 fixed header keys, one reply line; the S1/S2 client extracts the last line matching `^.*(ok …\|refused=…)$` to survive login-shell noise. A multi-line reply would lose that tolerance. | `bin/formation-remote-ingest:57,66,138`; `bin/formation-remote.sh` reply regex | verified |
| R9 | The ingest already proves the sender (active row + host + pane + token sha256) and resolves `parent`, `parent_pane`, `session`; it unsets `FORMATION_REQUEST_*`, so the default request dir is used. | `bin/formation-remote-ingest:6-9,98-112` | verified |
| R10 | Spawned panes have a UUID-named state dir `D/s/<uuid>/` on host 2 (S2), reachable from proof mode; a host-2 cursor can live there. | `02-remote-spawn.md` §1.2; `bin/formation-remote.sh` proof mode | verified |
| R11 | perl with core `MIME::Base64` is on stock macOS and on host 1; bash 3.2 has no portable base64 flag (`-d` vs `-D`). | host 1: `perl -MMIME::Base64 -e 1` → rc 0; macOS ships perl 5 with core modules | host-2 run UNVERIFIED (S5) |
| R12 | The unread hooks (#232/#273) run `formation inbox --count`; on host 2 they fail open (silent). S3a leaves them so; S3b's badge is the host-2 signal. | `hooks/mailbox_unread_advisor.sh:57-67`, `hooks/mailbox_unread_stop_gate.sh:28-35` | verified |

Decisions taken by default (owner: do not stop for these):
1. Split S3: **S3a** = pull paths (inbox, ask, parent → remote worker msg/resolve without exit 4); **S3b** = host 1 relay pushes the badge to host 2.
2. The remote read cursor lives on **host 2** (R2, R10): host 1 stays stateless for remote reads, retries are free, no new host-1 lock.
3. Inbox/ask are proof-mode only (spawned panes); the S1 manual path keeps report/done only.
