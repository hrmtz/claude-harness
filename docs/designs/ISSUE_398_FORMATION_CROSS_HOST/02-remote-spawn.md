# S2 — remote spawn: host 1 starts a worker pane on host 2 and binds it (#398)

> **Status:** implemented, by now also for Kimi, Grok and agy (`bin/formation-remote-pane.sh`).

Status when written: r3.1 (plateau NOT reached; altitude (c), see §5) (r1: codex REJECT; r2: Claude×3 GO-WITH-REVISE, codex REJECT C03–C05/H01–H14)
Epic: #398 · Builds on S1 (`01-remote-ingest.md`, PR #403) · Premises: `02-remote-spawn_REFINEMENT.md`
(Q1–Q16) · Review ledger: `.dual-magi-02-remote-spawn/` (round files, `DEFERRED.md`)

## 0. Scope

`formation spawn --host <label> [--cli claude|codex] <briefing> <id>`, run by a lead in a host-1
pane: claims `<id>` on host 2, starts a tmux session there whose pane runs a **waiting launcher**,
delivers the token and a copy of the briefing over ssh stdin, registers the pane in
`remote_registry.jsonl`, then releases the launcher, which runs the CLI. **No keystrokes are sent to
host 2.** The worker's `formation-remote.sh report|done` proves its pane, its tmux server, its
spawn and its process sessions on host 2 before it reads its token.

**Out of S2:** `ask`, `inbox`, `msg`, relay badges on host 2 (S3); heartbeat, remote rows in
`formation status`, detecting a CLI that dies after the launch grace (S4); macOS CI, forced
command, CLI login and first-run trust (S5); kimi/grok on host 2; memory limits on host 2 (Q6);
retiring the manual `remote-register` path; a sweep for host-2 leftovers.

### Threat model

Unchanged from S1 and the local gate (`lib/mailbox_delivery.sh:172-175`): stop **accidental**
misattribution, not a worker that sets out to evade it. The token is a bearer credential for
(worker id, host label, pane). The host-2 proof (§1.4) refuses, before any ssh, a process that is
not inside the pane this spawn created, on the tmux server it used, without a shared-daemon hop. A
deliberate host-2 process of the same user can still read another worker's token file; accepted,
as on host 1.

### Invariants (local; S1 I1–I6 and epic E1–E5 inherited)

- **I7 token placement.** On host 1 the token exists only in a shell variable of the spawning
  process (`set +x +a`, export attribute removed, unset right after the open call); it reaches
  host 2 only on ssh stdin through a pipe (process substitution). On host 2 it is persisted in
  exactly one 0600 file; a spawned pane's client streams each frame through a pipe and writes no
  token-bearing file. It never appears in argv, any environment, a tmux option, a mailbox row,
  the seed, or a log. (The S1 manual path is unchanged.)
- **I8 bounded waits.** Every host-1 → host-2 call runs under `timeout -k 2 <T>`,
  `T = FORMATION_REMOTE_SPAWN_TIMEOUT_S`, an integer 1..300 (default 20). Every `registry.lock`
  acquisition in spawn_remote and remote-close uses `flock -w 10`. A spawn makes at most three
  host-2 calls and three lock acquisitions: bounded by 3·(T+2) + 30 s. No lock is held across a
  host-2 call; ssh runs with `ControlMaster=no ControlPath=none`.
- **I9 register before launch.** The launcher runs the CLI only after the `active` row is durable
  and launch has delivered the command. A pane whose registration failed never runs a CLI.
- **I10 one outcome per spawn**, decided after the launch call **and** a re-read of the row under
  `registry.lock`: (a) exit 0 — the latest row for `<id>` is active with this spawn's
  `session_id`, and the CLI was still running after the launch grace; (b) exit 2 — no active row
  with this spawn's `session_id`, and this spawn's host-2 state removed or `host_cleanup=pending`
  printed; (c) exit 75 — the outcome is unknown (registration write unconfirmed, launch reply
  lost, closing append failed); the message names `formation remote-close <id>`.
- **I11 ownership.** Host-2 mutations (claim, launch, close, rollback, launcher start) run under
  one host-2 helper lock and are fenced by the spawn UUID; per-spawn files are named by the UUID.
  A spawn never removes host-2 state it did not create (no cleanup after a definite `refused=…`
  from open), and host 1 only closes a registry row whose `session_id` is its own.
- **I4 (restated)** `spawn` without `--host` behaves as today, proven by the unchanged suites.

## 1. Interfaces

### 1.1 Host config — `$FORMATION_HOME/formation/remote_hosts.json`

Operator-written (S5 documents it), read-only to formation. One object per label:

```json
{"<label>": {"ssh": "<host-1 ssh destination for host 2>",
             "back": "<host-2 ssh destination for host 1>",
             "helper": "/abs/host2/formation-remote-pane.sh",
             "client": "/abs/host2/formation-remote.sh",
             "tmux": "/abs/host2/tmux",
             "ingest": "/abs/host1/formation",
             "cwd": "/abs/host2/dir (optional)"}}
```

jq validation before any ssh, else exit 2: label `^[a-z0-9][a-z0-9-]{0,62}$`; `ssh`/`back`
`^[A-Za-z0-9][A-Za-z0-9._@-]{0,252}$`; paths `^/[A-Za-z0-9._/@+-]{1,1023}$`. `tmux` is required
because sshd's non-interactive PATH on macOS lacks Homebrew (Q14). No secret belongs here.

### 1.2 Host-2 helper `bin/formation-remote-pane.sh`

Bash 3.2, no jq/flock/timeout/associative arrays. Invoked as `/bin/bash <helper> <tmux> <verb> …`
(remote words `%q`-quoted on host 1). State `D=${FORMATION_REMOTE_DIR:-$HOME/.formation-remote}`
(`umask 077`): `D/w/<id>` = the claim, a file holding the owning UUID; `D/s/<uuid>/` = that
spawn's `token`, `pane` (`server_pid pane_id`), `run.sh`, and status files; `D/b/<uuid>.md` = the
briefing copy (outside the token directory). The helper prints only fixed strings, key names,
UUIDs, pane ids and paths it created — never an input value. Reply = one stdout line carrying the
verb: `ok verb=<verb> …` with exit 0, or `refused=2 verb=<verb> reason=<key>` with exit 2.

**Helper lock.** Every verb except `run`'s waiting loop runs its whole body under one exclusive
lock on `D/lock`, taken with `perl -MFcntl=:flock` (perl ships with macOS and Linux; no flock(1) or
lockf(1) difference to absorb). This serializes claim, verify and delete, so a UUID check is never
separated from the action it guards (codex C04).

- **`open`** — stdin frame `FORMATION-PANE 1\n` + one `key=value` per line (`id parent host cli
  back ingest client tmux cwd spawn token blen`) + `\n` + exactly `blen` briefing **bytes**.
  Validation: id `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` (no `.`/`:`, Q13); `spawn` a lowercase UUID;
  token `^[0-9a-f]{64}$`; `blen` 1..262144 and `[ "$(wc -c <file)" -eq "$blen" ]` (BSD `wc` pads).
  Under the lock:
  1. `D/w/<id>` exists → `refused=2 verb=open reason=exists`; nothing else is touched.
  2. Write `D/w/<id>` (= uuid, `set -C`), `D/s/<uuid>/token` (0600), `D/b/<uuid>.md`.
  3. `<tmux> new-session -d -s formation-<id> -n <cli>-<id> [-c cwd] -P -F '#{pid} #{pane_id}'`
     with `-e` for `FORMATION_SELF`, `FORMATION_PARENT`, `FORMATION_HOST_LABEL`,
     `FORMATION_REMOTE_TARGET=<back>`, `FORMATION_REMOTE_INGEST_CMD`, `FORMATION_REMOTE_CLIENT`,
     `FORMATION_REMOTE_TMUX=<tmux>`, `FORMATION_REMOTE_DIR=$D`, `FORMATION_REMOTE_TOKEN=` (empty),
     running `/bin/bash <helper> <tmux> run <id> <uuid>` (multi-word command: tmux execs it
     directly). Write `D/s/<uuid>/pane`; set pane options `@formation_identity_locked=<id>`,
     `@formation_spawn_id=<uuid>`, `@harness_chassis=<cli>`.
  4. Reply `ok verb=open spawn=<uuid> pane=<%N> briefing=<D/b/<uuid>.md>`.
  Any failure after step 2, or a failed reply write, runs `close`'s body for this UUID (the pane id
  from step 3's output when known) before replying `refused=2 … reason=io`.
- **`run <id> <uuid>`** — the pane's process. Polls ≤ 120 s, without the lock, for
  `D/s/<uuid>/go`. Then takes the lock once: `D/w/<id>` must still name `<uuid>`; else exit. Found
  `go` → release, `exec /bin/zsh -l D/s/<uuid>/run.sh` (zsh: the login PATH on macOS; `/bin/bash
  -l` when `/bin/zsh` is absent). No `go` after 120 s → `touch D/s/<uuid>/expired` under the lock,
  print one notice, `exec "${SHELL:-/bin/zsh}" -l`. The pane pid is the launcher's pid throughout.
- **`launch <id> <uuid>`** — stdin `FORMATION-LAUNCH 1\nlen=<n>\n\n<cmd>` (≤ 65536 bytes, no
  NUL/newline, exact byte length). Under the lock: `D/w/<id>` names `<uuid>`, `expired` and `go`
  absent; write `run.sh` via temp + `mv`, then `go`:
  ```
  : > D/s/<uuid>/started
  <cmd>
  echo "$?" > D/s/<uuid>/exited
  exec "${SHELL:-/bin/zsh}" -l
  ```
  Release the lock, poll ≤ 10 s for `started`, then wait a fixed grace of 3 s. `exited` present →
  `refused=2 verb=launch reason=cli_exited`; `started` present and `exited` absent →
  `ok verb=launch started=1`; `started` absent → `ok verb=launch started=unknown`.
- **`close <id> <uuid>`** — under the lock: if `D/s/<uuid>/pane` exists and the server answering
  `<tmux>` has that `#{pid}`, and the stored pane still has `@formation_spawn_id=<uuid>`, then
  `kill-pane -t <pane>` (only that pane; a session that held only it ends with it). A stored pane
  that exists with our UUID but cannot be killed → `refused=2 verb=close reason=busy` (state kept).
  Then remove `D/s/<uuid>`, `D/b/<uuid>.md`, and `D/w/<id>` only if it names `<uuid>`. Reply `ok
  verb=close`. Idempotent; a UUID that owns nothing is `ok`.

### 1.3 `formation spawn --host <label>` (host 1)

Option parsing: `host` joins the requires-a-value guard; the loop records `host`, and
`memory_mib_given=1` when `--memory-mib` appears. After the existing codex/grok `--sandbox`
refusals and before `worker_memory.sh`/`codex_cache_preflight`, `--host` diverts to `spawn_remote`
and returns its status. With `--host`, refused (exit 2, before any ssh): `--cli kimi|grok`,
`--split`, `--memory-mib`, `--orchestrator`, `--exclusive-input`, `--task`. Claude `--sandbox`
drops the bypass flag, as locally.

`spawn_remote` (`set +x +a`; the token variable is `local` with `declare +x`):
1. `registry_init`; `remote_require_parent`; canonical-mailbox check (as `cmd_remote_register`).
2. Briefing: `realpath`, regular file, ≤ 262144 bytes, read once with `IFS= read -r -d ''` (NUL →
   exit 2); `blen` counted in bytes (`LC_ALL=C`). Credential check
   `(set +o pipefail; is_credential_like "$content")` → exit 3 (Q15). That `$content` is sent.
3. Id: required; one shared validator `remote_id_valid` (extracted from `cmd_remote_register`'s
   regex **and** reserved-name rule, then narrowed for spawn to §1.2's id regex);
   `remote_id_available <id>` (extracted from `cmd_remote_register`: `registry_check_available` +
   live-pane-lock scan) under `registry.lock`.
4. Host entry (§1.1); `T` validated.
5. `spawn` from `/proc/sys/kernel/random/uuid` (as `cmd_remote_register`); token minted as there;
   sha256.
6. **open** via `remote_host_call` = `timeout -k 2 "$T" "${FORMATION_REMOTE_SSH:-ssh}" -T -o
   BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o
   ControlMaster=no -o ControlPath=none -- "$ssh" /bin/bash <helper_q> <tmux_q> <verb> <args_q…>`,
   stdin `< <(printf …frame…)`, stderr captured and printed only after dropping lines that contain
   the token (bash pattern match, never an external command with the token in argv). Reply parse
   reuses S1's tolerant pattern (last `^.*(ok verb=…|refused=2 verb=…)$` match), and requires the
   verb to match and the exit code to agree (0 / 2). `unset token` right after this call:
   - `ok verb=open spawn=<ours> pane=%N briefing=<valid path>` → continue.
   - `refused=2 verb=open …` → exit 2, **no cleanup** (I11).
   - anything else → `close <id> <uuid>`; exit 2 (`host_cleanup=pending` when that close is not
     `ok`).
7. **register** under `registry.lock` (`flock -w 10`): `remote_id_available` again, and no active
   remote row with the same (host, pane_id); append `{id, host, pane_id, parent_id, parent_pane,
   session_id:<uuid>, cli, token_sha256, state:"active", registered, origin:"spawn"}` with
   `formation_jsonl_end_line` first. A refused check → close, exit 2. A failed write → re-read
   under the same lock: our row absent → close, exit 2; present or unreadable → exit 75 (I10c).
8. **launch** with the command words `%q`-quoted (bash 5 `%q` round-trips through zsh, Q9):
   - codex: `codex $(codex_isolation_flags) --dangerously-bypass-approvals-and-sandbox [-m M]
     [-c model_reasoning_effort=E] <seed>`
   - claude: `claude --name formation-<id> [--permission-mode bypassPermissions] [--model M]
     <seed>`
   Seed: the local identity/parent sentences; the host label; the host-2 briefing path from step 6
   (copy of the host-1 path); `<client> report "<status>"` / `<client> done "<summary>"`; exit 4
   = durable, exit 75 = outcome unknown, do not resend; `formation inbox/ask/msg` are not available
   on host 2 yet. An INT/TERM trap from here on prints the exit-75 hint.
9. **settle** — re-read the latest row for `<id>` under `registry.lock`, **row first**:
   - latest row is not active with our `session_id` (closed by the parent, or replaced) → after the
     lock, `close <id> <uuid>`; exit 2 `closed during spawn`.
   - ours and active, launch `started=1` → exit 0, print
     `spawned remote worker '<id>' host=<label> pane=<%N> session=formation-<id>`.
   - ours and active, launch `refused=…` → append `closed` (same lock), then `close`, exit 2; a
     failed append → exit 75.
   - ours and active, `started=unknown` or no reply → exit 75 (row stays active).
10. No relay (S3).

**`remote-close <id>`** keeps its exit codes for S1 rows. Its lock subshell (now `flock -w 10`)
prints the closed row's `host session_id origin` on stdout; for an already-closed `origin:"spawn"`
row of this parent it appends nothing and prints the same fields (other closed rows: exit 8 as
today). After the subshell, for `origin:"spawn"` rows with a configured host: one bounded `close
<id> <session_id>`; not `ok` → print `host_cleanup=pending`, exit 0. Re-running retries.

### 1.4 Client — `bin/formation-remote.sh`

- `FORMATION_REMOTE_DIR` **non-empty** ⇒ spawned pane ⇒ **proof mode**; `FORMATION_REMOTE_TOKEN`
  is ignored there. Otherwise the S1 manual path is unchanged. `set +x +a` first.
- Proof mode, before any frame or ssh (each failure → exit 8, zero rows, no transport call), using
  `$FORMATION_REMOTE_TMUX` (absolute path, required) with explicit `-t` on every read:
  1. Walk from `$$` with `ps -o ppid= -p <pid>` (≤ 64 steps) to a pid equal to a live `pane_pid`
     in `list-panes -a -F '#{pane_id} #{pane_pid} #{pane_dead}'`. Read each chain pid's session
     with `getsid` via Linux `ps -o sid= -p` or Darwin `/usr/bin/perl -e 'print syscall(310, 0+$ARGV[0])'` (Q10,
     Q16); any non-positive or non-numeric result → refuse. Refuse when the processes between
     caller and pane span 2+ sessions other than the pane's (the local gate's rule,
     `lib/mailbox_delivery.sh:349-353,416-418`).
  2. Pane-only options (`show-options -p -q -v -t <pane>`): `@formation_identity_locked` (id regex;
     equals `FORMATION_SELF` if set) and `@formation_spawn_id`; server `#{pid}`.
  3. `D/w/<lock>` must name the pane's spawn id; `D/s/<uuid>/pane` must name this server pid and
     pane. Token = `D/s/<uuid>/token` (regular file, regex-valid).
  4. Frame uses `<lock>` and the proven pane. Each attempt streams the frame through a pipe (`<
     <(printf …)`) from the in-memory token, msg_id and body (same bytes every attempt); no frame
     file. The token variable is never exported.

## 2. Executable checks (new `tests/test_remote_spawn.sh`, listed in the CI workflow; the
workflow installs zsh)

Host 1 only, `FORMATION_TEST_FIXTURE=1`. Host 1 = private `FORMATION_HOME` + `TMUX_TMPDIR` A.
Pseudo host 2 = private `HOME` (with an empty `.zshrc`) + `TMUX_TMPDIR` B, and a hand-built bin
dir (stub `claude`/`codex`, an `ssh` stub; no tmux) as its PATH. S2 has its own fakes (Q11):
- A→B fake: joins the remote words as sshd does and re-parses them with `zsh -fc` under `env -i`
  with B's HOME/TMUX_TMPDIR/PATH, so the helper must use the configured tmux path.
- B→A fake (host-2 `ssh` stub): passes the frame and gets reply + exit code back through a relay
  the test starts outside tmux B (fifo loop), which runs the ingest with A's fixture env and
  `FORMATION_TEST_OPERATOR=1` and asserts `FORMATION_HOME` is not the canonical home.

1. Happy path, codex and claude: exit 0; one active row (`host`, `pane_id`, `origin`,
   `session_id` = spawn UUID); the stub CLI runs `$FORMATION_REMOTE_CLIENT report ack` and stays
   alive past the grace → exactly one mailbox row `from=<id> to=<lead>`.
2. I7 canary: the token never appears under A's `FORMATION_HOME` (other than as sha256), in any B
   pane environment or option, the seed, `run.sh`, the briefing copy, spawn stdout/stderr, B's
   `TMPDIR`, the environment of the stub CLI and its children, or `/proc/*/cmdline` sampled during
   spawn and a report (also with `SHELLOPTS=allexport` in the caller); exactly one file under B
   holds it.
3. Proof negatives (exit 8, zero rows, transport log empty): another B pane; lock of another id;
   `FORMATION_SELF` ≠ lock; outside tmux; token file removed; a pane on a **second** B server with
   the same pane number, lock and env; a caller behind **two** nested `setsid -w` (and a positive
   control with one); a getsid shim that returns 0; `FORMATION_REMOTE_TOKEN` set to the valid
   token in a pane without spawn proof.
4. I11 (helper level, F6): two `open` of one id racing → one `ok`, one `exists`, the winner's
   state intact; concurrent duplicate `close` of one UUID interleaved with a new `open` of the id →
   the new state intact; a session with an extra operator pane → close kills only the worker pane;
   a close with an old UUID is a no-op. Through host 1: re-spawn of a closed id → exit 2.
5. I8: A→B fake sleeping on `open` → exit 2 within bound, no row; on `launch` → exit 75, row
   active, message names `remote-close`; `T=0` → exit 2, no ssh; `registry.lock` held by the test
   → spawn gives up within the bound.
6. I9/I10: stub CLI exiting at once (and a missing CLI) → `cli_exited`, row closed, B state gone;
   registration lost to a concurrent `remote-register` → no row of ours, B state gone, stub never
   ran; parent `remote-close` between register and launch → exit 2 and B state gone; settle with a
   fixture row of another `session_id` for the id appended in between → that row is not closed.
7. Option and config refusals with `--host` (kimi, grok, `--split`, `--memory-mib 8192`, `--task`,
   missing `--host` value, reserved ids `pane-12`/`formation-relay`/`unknown`, an id with `.`,
   unknown label, leading `-`, relative path, missing `tmux`) → exit 2, no ssh. A 250 KB briefing
   with a credential-shaped string at the top → exit 3. A Japanese briefing → exit 0.
8. `remote-close` of a spawned worker removes B state; with B unreachable it closes the row and
   prints `host_cleanup=pending`; a second run after B returns removes B state; S1 closed-row exit
   codes unchanged.
9. Noisy transport (banner and terminal title around the reply, mismatched exit code) → classified
   as in S1, never as a definite refusal.
10. I4: existing spawn suites and `test_remote_ingest.sh` pass unchanged; SKILL.md mentions
    `spawn --host` (grep here); `check_portable_idioms.sh` covers the helper; `bash -n` under 3.2
    where available.

## 3. Rollback

Revert the PR. Spawned rows stay in `remote_registry.jsonl`; S1 `remote-close` still closes them.
Host-2 leftovers: `~/.formation-remote/` and `formation-*` sessions, removed by hand.
`remote_hosts.json` is inert without the code.

## 4. Deferred

S3–S5 as above; MED/LOW review items in `.dual-magi-02-remote-spawn/DEFERRED.md`.

## 5. r3.1 — post-budget fixes (altitude checkpoint (c))

Round 3 used the last of the 12-launch design budget and did **not** reach plateau: codex REJECT
(C06, H15–H17, and H01/H09/H11/H13 still open), Claude ops R3-OPS-C1, ground R3-G1–G3, sec
R3-SEC-1. None of them changes the architecture; each is a local fix. Per ultramagi's altitude
checkpoint, option (c): stop revising prose, implement these, and pin each with an executable
check. The [4] bug-hunt (cross-family, on the implementation) is the gate that replaces the
missing design plateau; the PR states that plateau was not claimed.

| fix | finding | change | pinned by |
|---|---|---|---|
| F1 | R3-OPS-C1, R3-G1 | Helper lock: `perl -MFcntl=:flock` opens `D/lock` (perl fds are close-on-exec), waits ≤ 20 s with `LOCK_NB` polling, then runs the locked body as a **child** (`system`, the helper re-invoked as `_locked <verb> …`, stdin passed through) and exits with its status. No lock fd ever reaches tmux or the CLI. Lock timeout → `refused=2 reason=lock_timeout`. `run`'s re-check is a `_locked run-check` call; `launch`'s poll and grace run after the locked part returns. | test: a tmux server started by `open` holds no fd on `D/lock` (`/proc/<server>/fd`); launch and close after open complete |
| F2 | C06, R3-SEC-1 | Darwin validates the pid against `^[1-9][0-9]*$` and uses `/usr/bin/perl -e 'print syscall(310, 0+$ARGV[0])'` for getsid. Homebrew Perl can lack `syscall` (#929). | test: the same perl form with Linux x86_64 number 124 equals `ps -o sid=` for 3 sessions (skipped off x86_64 Linux) |
| F3 | R3-G3 | launch call timeout is `T + 15` (10 s poll + 3 s grace + slack). | test: T=1 happy path exits 0 |
| F4 | H15 | settle: lock timeout, read failure or parse failure → exit 75 (state kept, `remote-close` hint). | test: test holds `registry.lock` only during settle → 75 |
| F5 | H16, H11 | open sets `@formation_spawn_id` immediately after `new-session` (before any other option). Rollback kills the pane id printed by its own `new-session`. A rollback that cannot finish replies `refused=2 verb=open reason=rollback_pending spawn=<uuid>`; host 1 then prints `host_cleanup=pending spawn=<uuid>` and exits 2. | test: fault-injected option failure → pane gone, or `rollback_pending` printed |
| F6 | H17, R3-G2 | Remote ids stay single-use (S1 reservation kept). Re-spawn of a closed id → exit 2. UUID-fencing races are tested at helper level and with fixture rows, not by re-spawning through host 1. | §2 check 4/6 rewritten accordingly |
| F7 | H01 | launch success also needs the stored pane alive (`#{pane_dead}`=0) and its pid alive after the grace; otherwise `cli_exited` (exited file) or `started=unknown`. | test: pane killed during grace → not exit 0 |
| F8 | H09 | helper starts with `set +x +a`; the token variable is never exported (`declare +x`). | test: `SHELLOPTS=allexport` around the helper; tmux server env and child env lack the token |
| F9 | H13 | lock-held tmux calls on host 1 (`remote_id_available`'s live-pane scan) run under `timeout 5`. | code-review |
| A1 | zsh expanded leading `=` and login options could abort the command before `exited` | Keep the login PATH. Reset zsh options with `emulate -R zsh`, disable equals expansion and aliases, and clear errexit before running the CLI. | Literal `=sh`, `=nonexistent`, `tier#1` and effort `=high` under `ERR_EXIT EXTENDED_GLOB MAGIC_EQUAL_SUBST`. CLI exit 1 yields `cli_exited` and spawn exit 2. |
| A2 | Helper exported `LC_ALL=C` into tmux | Scope the byte locale to validation and frame parsing so tmux and the launcher inherit the original locale. | Japanese briefing and UTF-8 CLI environment with unset `LC_ALL` on both new and pre-started servers. |
| A3 | A recycled server pid blocked close | Compare the server and pane on the configured socket. A missing server or a different pid allows removal. Reserve `busy` for a failed kill of the matching pane. | Stop the private server, substitute a live pid, then `remote-close` removes all state. Foreign UUID and failed kill cases retain the pane. |
| A4 | A late `started` could consume the grace period | Return `started=unknown` immediately if the 10 s poll expires. Begin the full 3 s grace only after observing `started`. | A 12 s login profile followed by a CLI exiting after 1 s gives spawn exit 75 before `started`. |
| A5 | Interrupts and unconfirmed registration gave unusable cleanup advice | Trap INT/TERM from mint through cleanup. Print the UUID on failure after attempting open. For an unknown outcome without a confirmed registration print `host_cleanup=pending spawn=<uuid>` and omit the close command. | INT during open, registration and cleanup, TERM during launch, torn and complete writes, and UUID checks on failures. |
| A6 | Lock and tmux waits could outlast the transport | Pass `max(1, min(20, T-3))` seconds between the tmux path and verb. Use `timeout -k 1 5` for the host-1 scan. Give each host-2 tmux client a 5 s Perl alarm and private output file so a stopped server cannot hold the reply pipe open. Keep state on an ambiguous timeout. | Held helper and registry locks, T=1/5/20/300, TERM-resistant scan, a real server under SIGSTOP, and stalled create, option and kill operations. |
| A7 | The expired launcher's shell retained a usable token file | Remove the token under the helper lock before handing the pane to the login shell. | Shortened launcher wait, expiry notice and marker, absent token, and late launch refused with `expired`. |
