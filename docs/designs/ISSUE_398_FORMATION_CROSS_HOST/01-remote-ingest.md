# S1 — remote ingest: host-2 workers append report/done to host-1's mailbox (#398)

> **Status:** implemented (`bin/formation-remote-ingest`). Current behaviour: `plugins/harness-formation/skills/formation/remote.md`.

Status when written: draft r3 (r2 codex C01–C06) · Epic: #398 · Premises: `01-remote-ingest_REFINEMENT.md` (P1–P12)
Review: r1 = Claude×3 GO-WITH-REVISE, codex REJECT (`.dual-magi-01-remote-ingest/`). r2 narrows scope.

## 0. Scope

A worker in a tmux pane on host 2 runs `formation-remote report|done "<text>"`; the row lands
**once** in host 1's mailbox, `from` = that worker, `to` = its registered parent, and the parent is
signaled through the existing local signal path when that is safe.

**Out of S1** (moved by r2): `ask` and every reply path (needs inbox read → S3); proving which
host-2 pane sent a message (needs spawn-time delivery → S2); `authorized_keys` restriction, macOS
runtime CI (S5).

### Threat model

Same as the local gate (`lib/mailbox_delivery.sh:172-175`): stop **accidental** misattribution,
not a worker that sets out to evade it. In S1 the host-2 ssh key is an ordinary host-1 login; only
S5's forced command turns it into a boundary. The token is a **bearer token for (worker id, host
label)**: whoever holds it can send as that worker from that host label. The pane in the envelope
is recorded and compared, but it is a claim, not a proof, until S2.

### Invariants (local; epic E1–E5 inherited)

- **I1 single source.** Host 1's `log.jsonl` is the only mailbox; host 2 keeps no copy. (E1)
- **I2 exactly-once per send, within the replay horizon.** One client invocation produces at most
  one row however many attempts it makes, as long as the row has not been trimmed (§1.3); a client
  success exit means the row is in the log and visible to host-1 readers (no fsync claim). (E3)
- **I3 no accidental cross-attribution.** Accepted only if the token hash, worker id, host label
  and pane all match one **active** remote registration; otherwise exit 8 and no row. (Epic gate)
- **I4 local paths unchanged.** Local `report/done/ask/register/spawn` keep their current
  behavior and gate; the only local change is that a local id may not equal a remote id. (E4)
- **I5 host 1 never blocks on host 2.** Host 1 never connects to host 2 in S1. The ingest reads
  the whole frame under one deadline **before** taking any lock. (E2)
- **I6 no credentials cross hosts.** The token is minted on host 1, stored as a sha256 in the
  registry, never placed in argv, mailbox rows, logs or error text. S1 exception: the plaintext
  token is staged in one 0600 file on host 1 for the operator to carry (§1.4); S2 removes it. (E5)

## 1. Interfaces

### 1.1 `formation remote-ingest` — dispatched before any state initialization

`bin/formation` dispatches `remote-ingest` at the top, next to `integration-audit`
by `exec`ing a new script `bin/formation-remote-ingest`. This keeps local worker lookup,
`registry_init` and every env-derived path out of the remote branch (r1 F01/F02).

The script:

1. Clears inherited state: `FORMATION_SELF/PARENT/PARENT_PANE/SESSION_ID`,
   `MAILBOX_CALLER_*`, `MAILBOX_IDENTITY_NOTE`, `TMUX`, `TMUX_PANE`, and every
   `FORMATION_MAILBOX/REGISTRY/REQUEST_*/REFUSE_LOG` override. Derives the home by the canonical
   rule of `mailbox_identity_registry` (`lib/mailbox_delivery.sh:196-208`); the fixture escape
   (`FORMATION_TEST_FIXTURE=1`) is honored as it is there. Sets `LC_ALL=C`.
2. Reads the frame (§1.2) under one total deadline (`FORMATION_REMOTE_READ_TIMEOUT_S`, default
   10). Any framing error → reply `refused=2 reason=<key name>` (never a value), exit 2.
3. Host 2 sends directly over SSH. On host 1, sshd starts the receiver outside tmux.
   Reuse `mailbox_prove_caller_pane` (#400) to refuse a local pane or a failed proof with exit 8
   before checking the registration. The absence of a local pane grants no sender identity.
   Token gate against `remote_registry.jsonl` (§1.4): latest row for `worker` must be a JSON object
   with string `id/host/pane_id/parent_id/token_sha256`, `state == "active"`, and match host and
   pane; `sha256(token)` (token fed to `sha256sum` on stdin) must equal `token_sha256`. Else exit 8.
4. Credential check on the body (existing `is_credential_like`/`refuse_credential`, metadata only),
   plus refusal of a body that contains the presented token. → exit 3.
5. Calls `mailbox_append <from> <parent_id> <text> <session> 0 <msg_id>` (§1.3) — **not**
   `cmd_report/cmd_done`, so no `self_id` or `update_own_status`. `done` prefixes
   `[DONE] ` exactly as `cmd_done` does (`bin/formation:2285`).
6. On a fresh append: signal the parent via `mailbox_signal_durable_row` only if the registered
   `parent_pane` currently resolves to `parent_id` (`mailbox_resolve_formation_pane_identity`);
   otherwise `signal=unavailable` (row stays durable; the parent's pull rail and unread hooks key on
   `to`, not on a registry row for `from`). On a duplicate: no re-signal (avoids a stale badge).
   A live parent relay (`lib/mailbox_relay.sh:146-159`) independently badges its own pane for every
   row addressed to the parent, without re-checking pane ownership. That path is identical for
   local and remote senders and is not changed by S1 (I4); its pane-reuse exposure is pre-existing
   and tracked in #399 (r3 C05).
7. Writes exactly one reply line to stdout: `ok seq=<n> dup=<0|1> signal=<sent|unavailable|failed>`
   and exits 0, or 4 when the signal failed (row durable, do not resend — existing contract). All
   diagnostics go to stderr.

Exit codes from the ingest: 0/4 success with an `ok` line; 2/3/8 refused with a `refused=` line;
anything else is a defect.

### 1.2 Frame

```
FORMATION-REMOTE 1\n
verb=report|done\n
worker=<id>\n          ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$, not of the form pane-N
host=<label>\n         ^[a-z0-9][a-z0-9-]{0,62}$
pane=%<N>\n
msg_id=<id>\n          ^[A-Za-z0-9._-]{16,64}$
token=<hex>\n          ^[0-9a-f]{64}$
len=<bytes>\n          decimal, 1..65536
\n
<body: exactly len bytes, UTF-8 text, no NUL>
EOF
```

Header: at most 12 lines / 4 KiB, each key exactly once, unknown key → 2. Body read in C locale as
bytes (`read -r -d '' -n "$len" -t "$remaining"`, rc and byte count both checked; a NUL or short
read shows up as a count mismatch); trailing bytes before EOF → 2; no EOF within the deadline → 2.
The body is never passed through `$(...)` (keeps trailing newlines).

### 1.3 Idempotent append and replay horizon

- `mailbox_append` gains an optional **6th** argument `msg_id` (args 4 = session, 5 = force keep
  their meaning). Without it, behavior and stdout are byte-identical to today (I4).
- With it, inside `flock -x 200` (whose failure now aborts): repair a torn tail (append `\n` if the
  last byte is not one), scan rows with `fromjson? | objects | select(.from? == $f and .msg_id? ==
  $m)`; a jq failure aborts with no append (fail closed). A hit with the same `to` and body returns
  that seq; a hit with different content is a conflict → abort (exit 2 to the client). A miss
  appends the row with a `msg_id` field. Stdout for msg_id callers is `<seq> <dup>`; the only such
  caller is the ingest.
- Every write step in that path (`echo >> log`, state write, `mv`) is checked; the seq is printed
  only after they succeed.
- **Replay horizon.** `mailbox-retention` keeps any row that has `msg_id` and is younger than 24 h,
  regardless of `--keep-days/--keep-tail`. The client's total budget is far below that (§1.5).
- **Seq high-water survives trimming.** Before replacing the log, `mailbox-retention` (same lock)
  writes `max(seq state, max seq in the pre-trim log)` to the seq state file and aborts the trim if
  it cannot; `mailbox_append` treats an unreadable state file as an error, not 0 (r3 C02).

### 1.4 Remote registry, registration, closure

- File `$FORMATION_HOME/formation/remote_registry.jsonl`, written **under the existing
  `registry.lock`** (one lock for both registry files: no ordering problem, r1 F06). JSONL, last row
  per id wins. Row: `{id, host, pane_id, parent_id, parent_pane, session_id, cli, token_sha256,
  state: "active"|"closed", registered}`.
- Local readers of `registry.jsonl` never read this file (they act on the local tmux server, P4).
- Id uniqueness across both files is checked inside `registry.lock` by **every** writer:
  `registry_add_unique` (spawn), `cmd_register` (`bin/formation:823-835`), and `remote-register`.
  A closed remote id stays reserved (no reuse in S1).
- `remote-register` also refuses an id that is a reserved fixed sender (`formation-relay`,
  `mail-nudge`, ids of the form `pane-N`) or the locked identity of any live pane on the host-1 tmux
  server. A local pane named later, without registering, can still collide; within the
  accidental-only threat model this is accepted, and remote rows are recognizable by their
  `msg_id` field (r3 C04).
- `formation remote-register <id> --host <label> --pane %N --cli <cli>` — run from a host-1
  tmux pane. It first passes the local gate (`mailbox_require_identity`, as `cmd_spawn` does at
  `bin/formation:1252`; refusal → no token, no row), then derives `parent_pane` and `parent_id`
  exactly as `cmd_spawn` does (`bin/formation:1272-1284`: `mailbox_resolve_caller_pane`, then
  `mailbox_resolve_formation_pane_identity`; refuse if the proven pane has no locked/legacy
  identity). No `FORMATION_SELF` or `pane-N` fallback; refused outside tmux (r2 HIGH). Refuses an id
  that exists anywhere. Mints 32 random bytes as hex; writes the token to
  `$FORMATION_HOME/remote-tokens/<id>.token` with `umask 077` and noclobber (refuses an existing
  file); prints only the id and the path. It refuses when the caller's effective mailbox path
  (`FORMATION_MAILBOX` or its default) differs from the canonical one the ingest will write, so the
  parent cannot be pulling from a different log (r3 C03; fixture homes excepted as in the gate).
- `formation remote-close <id>` — same gate and caller rule, only by the row's `parent_id`;
  appends `state: "closed"`. Close is administrative, not a security cut-off: frames of that worker
  that passed the token gate before the close returned may still commit (as many as were in flight
  concurrently). Frames read after the close are refused (r3 C06).

### 1.5 Host-2 client `bin/formation-remote.sh`

Bash-3.2-only constructs, no `jq/flock/timeout/python`. Reads `FORMATION_REMOTE_TARGET`,
`FORMATION_REMOTE_TOKEN`, `FORMATION_SELF`, `FORMATION_HOST_LABEL`, `TMUX_PANE`, and
`FORMATION_REMOTE_INGEST_CMD` (absolute path of host 1's `formation`, because sshd's
non-interactive PATH lacks `~/.local/bin`). Writes the frame once to a 0600 temp file, generates
`msg_id` once (time + pid + `/dev/urandom`), then up to 3 attempts of
`ssh -T -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=2
<target> <ingest cmd> remote-ingest < frame`, each under a watchdog (default 30 s) that kills the
ssh child; the timer's descriptors are detached.

Outcome classification uses the **reply line**, not the exit code alone:

| observed | result |
|---|---|
| `ok …` line and exit 0 or 4 | success, print the line, exit 0 (or 4) |
| `refused=<2|3|8>` line | final, exit that code |
| no valid line (255, watchdog, 126/127, empty, garbled) | ambiguous → retry the same frame |
| ambiguous after the last attempt | exit 75, message names `msg_id`, "outcome unknown, do not resend; parent can check inbox" |

The fake transport for tests is `FORMATION_REMOTE_SSH` (replaces `ssh`).

## 2. Executable checks (the build must add these; test file listed in the CI workflow)

All on host 1, `FORMATION_TEST_FIXTURE=1`, private `FORMATION_HOME`, private `TMUX_TMPDIR`
socket, fake transport run with `env -i` and a minimal PATH (the sshd condition).

1. report / done happy path: one row each, `from`/`to` correct, parent badge on the fixture parent.
2. Lost reply after commit → retry → one row, `dup=1`, client exit 0.
3. Truncated body, one-byte trickle past the deadline, oversized header, NUL in body, trailing
   bytes, multibyte body under `LANG=C.UTF-8` in the transport → no row (or exactly one after a
   clean retry); the multibyte case succeeds.
4. Negative controls (I3): wrong token; right token with other pane; other host label; worker A's
   token claiming worker B; closed row; row with missing `state` → exit 8, zero rows.
5. I4: local `report` with `MAILBOX_CALLER_CONTEXT=remote_worker` and `FORMATION_SELF=<remote id>`
   exported, from an unregistered pane and from outside tmux → exit 8, zero rows. A registered
   local worker invoking ingest with `TMUX` stripped and a valid frame also gets exit 8, zero
   rows. The same frame from a receiver with no local tmux ancestor appends once.
6. Id reservation: `register` / spawn of a remote id and `remote-register` of a local id → refused;
   two racing registrations of one id → exactly one wins.
7. A hanging client does not hold the mailbox lock: a concurrent local append completes.
8. Retention with `--keep-days 0 --keep-tail 0` keeps a fresh `msg_id` row; a retry after it still
   dedups.
9. Token canary: the token never appears in ingest stdout/stderr, `refuse.log`, the mailbox, or
   `/proc/*/cmdline` sampled during ingest.
10. `test_docs_match_dispatch.py` passes (SKILL.md documents `remote-ingest`, `remote-register`,
    `remote-close`); `check_portable_idioms.sh` selects `bin/formation-remote.sh`; `bash -n` under
    `/bin/bash` 3.2 where available (real macOS run is S5).

## 3. Rollback

Revert the PR. Then: no client can be admitted (dispatch gone); delete `remote-tokens/` and
`remote_registry.jsonl`. Mailbox rows from remote workers stay as history. Remote ids remain
unusable for local workers only while the file exists; deleting it releases them.

## 4. Deferred

`ask` + inbox read + host-2 badge (S3); pane proof and token delivery without a staging file (S2);
heartbeat (S4); forced command, macOS CI (S5). MED/LOW review items: `.dual-magi-01-remote-ingest/DEFERRED.md`.
