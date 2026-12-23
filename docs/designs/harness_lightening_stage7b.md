# Harness lightening stage 7b: harness-check replaces bash_command_guard live

Stage 7a (PR #493) built `harness-check`, a Go port of the whole decision of
`plugins/harness-core/hooks/bash_command_guard.sh`, and a container gate that
compares it byte for byte with today's guard. The owner approved 7b: first
shadow, then an owner-decided cutover per CLI. This memo fixes the shape of
the 7b implementation PR and of the live steps.

Terms:

- "outer" is the guard's watchdog process (`bash_command_guard.sh:25-66`).
- "inner" is its re-exec, which decides.
- "the CLI sees" is what reaches the host.

## 1. Threat model

Everything runs as the user. The same uid can replace the binary,
`SHA256SUMS`, the conf, the guard and `lib.sh`, so no check here is a boundary
against that user.

The checks exist to catch:

- stale, partial or wrong-architecture files;
- conf typos;
- hung, crashed or signalled children;
- shadow work disturbing the live answer.

A binary hashing itself only detects corruption; the trusted check is the
shell's (section 4).

## 2. CLI identity, fixed before input

The CLI comes from the registration path, never from payload substrings. It
is fixed by the outer before the inner reads input, and it is used for both
the answer protocol and the counts.

| CLI | how it is identified | its protocol |
|---|---|---|
| agy | `ANTIGRAVITY_CONVERSATION_ID` set. The 7b PR also stamps `export HARNESS_CHASSIS=agy;` in the `hooks.json` agy branch (the `exec bash ...bash_command_guard.sh` fallback). | deny = exit 0 + one `{"decision":"deny",...}` |
| grok | `HARNESS_CHASSIS=grok`, stamped by `install-grok-hooks.sh` via `chassis_stamp.stamp`; also `GROK_SESSION_ID` / `GROK_HOOK_EVENT`, as `lib.sh` decides today | JSON deny; refuse = stderr + exit 2 (as today) |
| kimi | `HARNESS_CHASSIS=kimi` (`render_kimi_hooks.py`) | hookSpecificOutput deny; refuse = stderr + exit 2 |
| claude, codex | Both read the same `hooks.json` natively, so a stamp cannot tell them apart. The PR adds a Codex stamp at Codex's install step if Codex permits one. Otherwise the two are one group, `hso`: same protocol, switched together, counted against both session logs. | hookSpecificOutput deny; refuse = stderr + exit 2 |

An unknown or missing identity gets the Claude shape and is never in
`binary_clis`. Payload-only agy (toolCall keys, no env var) is not a live
registration path. The gate keeps #493's payload-only cases to compare today's
guard. In binary mode such a call gets the Claude shape, which is a listed
difference from today's guard.

## 3. Shadow: outside everything the watchdog waits on

**Completion signal.** Today the outer waits for the inner's exit. In 7b the
outer's completion condition becomes a status fd: whichever of these comes
first ends the wait.

- The inner writes its exit code (`0\n` or `2\n`) on the status fd right
  after the answer is written. Every answer path ends in `emit_deny`,
  `refuse_tool` or a final `exit`; the EXIT trap writes the status.
- Then the inner closes the status fd and its stdout and stderr
  (`exec 3>&- >&- 2>&-`).
- The status fd reaching EOF without a status, or the 3 s watchdog, also
  ends the wait.

The outer then exits with that code and does no shadow work.

**Hand-off.** Only after closing its fds does the inner hand off, if the
conf (section 5) puts this CLI in shadow:

- one `fork`, run as `set -m` so the child has its own process group;
- `{ printf '%s' "<frame>" | <abs path>/harness-check shadow-record; } </dev/null >/dev/null 2>/dev/null &`;
- a fork failure is ignored (`|| :`).

At that point nobody waits for the inner, and it holds no fd the host reads.

**The frame** holds:

- the input, exactly as `read_guard_input` read it;
- the CLI;
- the live answer's exit code, which is the status written;
- live stdout and stderr, as captured by the answer paths;
- the startup cwd, `$PWD` before agy's `cd` at `bash_command_guard.sh:1726`;
- the chosen mode.

**What the CLI sees:**

- **Child fault** (crash, hang, SIGSTOP, huge output): no effect. The answer,
  its exit code and the host's EOF all came before the fork.
- **Inner killed by the watchdog before it wrote status**: the outer refuses
  in the CLI's protocol (agy: exit 0 + JSON deny), as today. No record from
  the inner, so the outer writes a `live=guard-timeout` record through the
  same hand-off after it has written its refusal.

**Required tests** (PR):

- Every #493 gate input and existing-test call, run under each of these
  variants, gives live stdout, stderr and exit byte-equal to the frozen old
  guard (section 7):
  - shadow off;
  - shadow on;
  - the child hung (`sleep 30`) or SIGSTOPped right after the fork;
  - a 250 ms delay injected before the hand-off;
  - the watchdog shortened to 150 ms. That variant reproduces codex's
    0→2 and double agy JSON case against the old trap design, and it must
    pass with this one.
- The captured live stdout and stderr equal the real bytes the host
  received, for every gate input and existing test. Bash's own diagnostic
  lines (#493 pin classes `cd-error-text` and `bash-nul-warning`) are the only
  allowed gap, and the record names the pin class.

## 4. Same binary in both modes, verified by the trusted side

- **One absolute path**, `$HOME/.local/libexec/claude-harness/harness-check`,
  and the approved `SHA256SUMS` committed in the PR.
- **Binary mode**: the parent checks the file with `/usr/bin/sha256sum`
  (Linux; yoichi container p50 2.3 ms) or `/usr/bin/openssl dgst -sha256`
  (macOS; p50 3.2 ms) against `SHA256SUMS` before every exec.
- **Shadow**: `shadow-record` hashes the same file asynchronously, then
  records a mismatch and compares nothing.
- **Versions** recorded separately:
  - the guard's sha256 (`bash_command_guard.sh`, hashed by the child);
  - the dependency set's sha256 (`lib.sh`, `lib/portable.sh`,
    `guard_heredocs.py`, `credential_patterns.sh`,
    `credential_file_read_guard.sh`, `grep_files.py`; the catalog's
    `sources` list);
  - the binary's sha256.
- **Deadlines**: harness-check's internal deadline is 2.5 s, below the
  watchdog's 3 s.

## 5. Conf and mode precedence

The path is fixed: `$HOME/.config/claude-harness/bash_guard.conf`, with no
environment override. It is read by the inner as its first step, under the
watchdog.

- **Validity check**: `[ -f ] && [ ! -L ] && [ -O ]`, then the real mode,
  read with `/usr/bin/stat -c %a` (Linux) or `/usr/bin/stat -f %Lp`
  (macOS), must be `600`. The PR measures that call's cost.
- **Fallback**: a failed check, an unknown key or value, or a missing file
  means shell for every CLI: today's guard, no shadow.
- **Keys**:
  - `shadow_clis=<list>`;
  - `binary_clis=<list>`: an empty value is valid and means none;
  - `sha256=<64 hex>`: the binary's hash, required when `binary_clis` is not
    empty, else every binary-mode call denies.
- **Precedence**: a CLI in `binary_clis` runs the binary and is not shadowed.
  It still hands off a `mode=binary` record, which proves the path and is
  excluded from shadow counts. Shadow applies only to `shadow_clis` minus
  `binary_clis`.
- **Writes**: always `umask 077`, write `bash_guard.conf.tmp`, then `mv`.

## 6. Binary mode: the parent owns the call

The inner is the parent, under the watchdog from its first step. CLI is
fixed (section 2). It runs, with `LC_ALL=C`:

```
frame=$( { printf '%s' "$HOOK_INPUT" | "$HC" bash-guard --framed | /usr/bin/head -c 1048577; } 2>/dev/null
         printf '\n:%s:%s:%s' "${PIPESTATUS[@]}" )
```

It accepts the answer only if every one of these holds:

- the trailer is `:0:0:0`: writer, harness-check process and `head` all
  succeeded. The process exit is separate from the in-frame decision.
- the frame (trailer removed) is at most 1,048,576 bytes;
- it starts `HC1 <exit> <n_out> <n_err>\n`, carries exactly `n_out` and
  `n_err` bytes, and ends with `HC1-END\n`, followed immediately by the
  trailer. The trailing `printf` keeps every final LF. A NUL dropped by
  `$(...)` breaks the byte count.
- the in-frame exit is 0 or 2;
- stdout is empty or exactly one deny JSON of the CLI's shape (a builtin
  `[[ =~ ]]` on the exact Go encoding);
- stderr is empty on exit 0 and one refusal line on exit 2;
- agy has exit 0.

Then the parent writes stdout, stderr and the exit code once. Anything else
makes the parent deny on its own, without jq, in the CLI's protocol.

What the CLI sees, per fault:

| fault | agy sees | other CLIs see |
|---|---|---|
| binary missing, wrong sha256, `sha256` line missing | exit 0 + one JSON deny | stderr line + exit 2 |
| exec fails (E2BIG from a large environment, ENOEXEC) | same | same |
| harness-check exit 2 from a Go fatal error, or a signal, even after a complete allow frame | same | same |
| partial frame, over 1 MiB, wrong byte count, missing terminator | same | same |
| input read fails mid-way | same | same |
| hang, deadlock, SIGSTOP | the watchdog at 3 s: exit 0 + JSON deny (from `HARNESS_CHASSIS`, not only the env var) | stderr line + exit 2 |
| jq or `lib.sh` broken | the parent's deny path uses neither | same |
| a well-formed frame | the frame's answer | the frame's answer |

Each row gets one test per CLI, with a stand-in binary.

## 7. Equivalence, drift and #499

- **Placement**: `plugins/harness-core/hook_runner/`, holding `go.mod`,
  `vendor/`, `guard/`, `cmd/harness-check/`, `gen_catalog.sh`, `harness/` and
  `SHA256SUMS`. Building, pinning and install are as in section 9.
- **Baseline**: the PR rebases on the current dev. The gate's old side is a
  frozen, unmodified worktree of that dev head (`git worktree add --detach`),
  mounted read-only. The new side is the PR tree, which contains the move,
  the selector and the status fd.
- **Gate scripts**: the PR updates the moved paths in `gen_catalog.sh` and
  `in_container.sh`. Drift hashes add `lib/portable.sh` and `grep_files.py`.
- **#499**: it changed `grep_files.py` on the read guard's Grep path
  (`credential_file_read_guard.sh:360`). `--classify-path`, the only way the
  bash guard reaches the read guard, returns before that (`:65-71`), so
  harness-check has nothing of #499 to port.
  - The agy `grep_search` comparison runs the read guard itself on the
    frozen tree and on the PR tree, byte for byte. It proves the PR leaves
    the read guard alone.
  - Cases (`test_audit0803_guard_holes.py:536-556`): all 11 deny cases (four
    without `.ignore`, seven with it) and every allow control.
- **Before a CLI switches**: the gate stage `selector` runs the real PR
  `bash_command_guard.sh`, with a conf naming that CLI in `binary_clis` and
  the `--framed` binary, against the frozen old guard on every case. The
  answers must be byte-equal or pinned.

## 8. Shadow log, bounds and cutover criteria

**Bound** (independent of the child's own deadline):

- The hand-off job is one process group: writer plus `shadow-record`. A
  sibling reaper forked in the same hand-off, run as
  `( /bin/sleep 5; kill -KILL -- -<pgid> ) &` in its own group, kills it at
  5 s, stopped or not.
- At most 4 concurrent records: `shadow-record` takes one of 4 slot locks
  with `LOCK_NB` and exits at once if none is free. A dropped call shows as
  missing.
- The log lock is `flock` with `LOCK_NB`, retried at most 20 times, 10 ms
  apart; then it gives up, and the call shows as missing.
- `shadow-record` writes a `fault:deadline` record at 4 s, before the
  reaper's kill.
- **Test**: one SIGSTOPped child followed by 50 calls leaves zero residual
  processes after 6 s.

**Log**:

- **Path**: `${HARNESS_CHECK_SHADOW_LOG:-$HOME/.local/state/claude-harness/harness-check-shadow.jsonl}`.
  The child checks, with `lstat`, that it is a regular file owned by the
  user with mode 0600, in a directory owned by the user with mode 0700, and
  creates it with umask 077. Otherwise it writes nothing, and the call
  counts as missing.
- **One content-free record per call**:
  - time and CLI;
  - mode (shadow, binary, or `live=guard-timeout`);
  - the three version hashes;
  - a payload digest;
  - sha256 of the live exit/stdout/stderr and of harness-check's;
  - decision match and byte match;
  - the pin class of a byte-only difference;
  - decide ms;
  - outcome (`ok`, or `fault:<what>`).
- **Cap**: 64 MiB, with the sentinel line's length reserved. Under the
  lock, a line is written only if size + line + sentinel ≤ cap. Otherwise
  the child writes the sentinel once and stops. A failed write is a missing
  call.

**Denominator**: each CLI's session log (Claude/Codex/Kimi/Grok/agy
transcripts on chichibu). Bash tool calls are matched to records by payload
digest and time, per hour. `shadow_report.py` prints everything from the log
plus these counts.

**Live latency** is not measured per call. The PR bench and the step-7 smoke
measure the hand-off and the parent's added time on chichibu.

Cutover **fails** for a CLI on any of these:

| criterion | bound |
|---|---|
| shadow window | ≥ 72 h on one guard, dependency and binary version |
| completed records | ≥ 300 per CLI, absolute |
| records per session-log call, every hour | exactly 1; a missing or duplicate record, or an hour with calls and no records, fails |
| decision mismatches | 0 |
| byte-only mismatches | only #493's pinned classes |
| binary faults (hash, crash, deadline, lock give-up, cap) | 0 |
| today's guard timeouts (`live=guard-timeout`) | counted separately; they do not block cutover |
| decide time | p50 ≤ 5 ms, p99 ≤ 25 ms, max ≤ 100 ms |
| hand-off (bench and smoke) | ≤ 1 ms at 200 KB, ≤ 5 ms at 4 MiB (yoichi: 170 µs at 2 KB, 770 µs at 200 KB) |

The owner decides each CLI after all criteria hold. #489 is out of 7b
acceptance.

## 9. Build and handover

- **Build**: yoichi builds both targets with
  `CGO_ENABLED=0 GOTOOLCHAIN=local GOFLAGS=-mod=vendor go build -trimpath -buildvcs=false -ldflags='-s -w'`,
  with Go pinned in `go.mod`. The colima Linux build must give the same
  `linux/amd64` sha256.
- **Pin**: both hashes go into `SHA256SUMS` in the PR.
- **Handover**: yoichi hands the `linux/amd64` file and its hash to the
  parent and installs nothing live.

## 10. Live steps on chichibu (the parent runs these)

1. **Back up** to `~/sanada_backup_persistent/stage7b_<ts>/`:
   - the live checkout's `HEAD` sha;
   - `~/.config/claude-harness/`;
   - `~/.local/libexec/claude-harness/`;
   - agy's installed plugin directories, with their sha256 list.
2. **Assert no conf**: `bash_guard.conf` must not exist, else stop.
3. **Update the checkout** to the merged dev commit. With no conf, it is
   today's guard.
4. **Install the binary**:
   - `mkdir -m 0700 -p ~/.local/libexec/claude-harness ~/.local/state/claude-harness ~/.config/claude-harness`;
   - copy the yoichi file to a temp name there, check its sha256 equals
     `SHA256SUMS` `linux/amd64`, `chmod 0555`, then `mv` it to
     `harness-check`.
5. **Reinstall agy**: `agy plugin install` for harness-core and
   harness-rails, check that `scripts/check_agy_plugin_drift.py` shows no
   drift, and start a new agy conversation.
6. **Enable shadow**: `umask 077`, write the conf through a temp file and
   `mv`, with `shadow_clis=<all>`, `binary_clis=` and `sha256=<hash>`.
7. **Smoke each CLI's real path**: one harmless command and one
   fake-credential command per CLI.
   - The answers are unchanged.
   - The log holds exactly one `ok` record per call, with the expected CLI
     and `mode=shadow`.
   - Measure the hand-off and parent cost.
8. **Report**: after at least 72 h, run `shadow_report.py` and give it to the
   owner.
9. **Cutover, per CLI** on the owner's go:
   - run the gate `selector` stage for that CLI;
   - rewrite the conf with only that CLI added to `binary_clis`;
   - smoke that CLI: the record shows `mode=binary` and the answers are
     unchanged;
   - check that every other CLI still shows its old mode.
   - On any failure, take that CLI back out of `binary_clis`, confirm a
     `mode=shadow` record, and stop.
10. **Rollback check**, right after step 9: remove that CLI only, confirm a
    `mode=shadow` record, then add it back.

**Rollback**: remove the CLI from `binary_clis`; it takes effect on the next
call. This needs no Bash tool. If the binary denies everything, edit or
delete the conf in a terminal or editor; a missing conf means today's guard.

**Full restore**:

- delete the conf;
- reset the checkout to the saved `HEAD`;
- restore `~/.local/libexec/claude-harness/` and `~/.config/claude-harness/`;
- reinstall agy;
- check agy's plugin directories against the saved sha256 list;
- start a new agy conversation.

## 11. Carry-over from #493

From its round-4 review
(https://github.com/hrmtz/claude-harness/pull/493#issuecomment-7975120542):

- The gate fails closed on any missing, duplicate, empty or unmatched
  artifact, and on a generator failure (no SKIP).
- Each result is bound by hash to its input, fault, environment and cwd.
- agy is judged only by agy's protocol.
- A timeout is never counted as a block.
- The 7b review includes a search for new bypass inputs, which 7a did not
  do.
