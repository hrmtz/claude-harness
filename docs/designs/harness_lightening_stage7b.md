# Harness lightening stage 7b: harness-check replaces bash_command_guard live

Stage 7a (PR #493) built `harness-check`, a Go port of the whole decision of
`plugins/harness-core/hooks/bash_command_guard.sh`, and a container gate that
compares it byte for byte with today's guard. The owner approved 7b: first
shadow, then an owner-decided cutover per CLI. This memo fixes the shape of
the 7b implementation PR and the live steps.

Terms:

- "outer": the guard process the host starts.
- "job": the watched pipeline the outer runs.
- "inner": today's decision code (the guard's re-exec).
- "the CLI sees": what reaches the host.

Stage 3 (lighten-orch-b) may rewrite `bash_command_guard.sh` into one pass.
If it lands first, the 7b implementation rebases on that dev and regenerates
the drift hashes and the gate baseline. Shadow records carry the live guard's
hash, so periods before and after a guard change are counted separately.

## 1. Threat model

Everything runs as the user. The same uid can replace the binary,
`SHA256SUMS`, the conf, the guard and `lib.sh`, so no check is a boundary
against that user. The checks catch:

- stale, partial or wrong-architecture files;
- conf typos;
- hung, crashed or signalled children;
- shadow work disturbing the live answer.

A binary hashing itself only detects corruption. The trusted check is the
outer's `sha256sum` before exec (section 4).

## 2. CLI identity

The outer fixes the CLI from the environment before reading any input. It
takes the first match in this order:

| order | signal | CLI |
|---|---|---|
| 1 | `ANTIGRAVITY_CONVERSATION_ID` set | agy |
| 2 | `GROK_SESSION_ID` or `GROK_HOOK_EVENT` set | grok |
| 3 | `HARNESS_CHASSIS=kimi` (the existing stamp from `render_kimi_hooks.py`) | kimi |
| 4 | native `PLUGIN_ROOT` set, as in `tmux_self_name.sh:50`. Codex 0.179.0 sets `PLUGIN_ROOT` and `PLUGIN_DATA`, and `harness-hook` keeps them. | codex |
| 5 | `CLAUDE_PROJECT_DIR` set (Claude Code's hook env) and none of the above | claude |
| — | none of these, or two that conflict (for example `HARNESS_CHASSIS=kimi` together with `PLUGIN_ROOT`) | unknown: today's shell guard, unchanged |

No stamp is added anywhere. The `hooks.json:78` fallback (`exec bash
.../bash_command_guard.sh`) is shared by Claude, Codex and Kimi when the
dispatcher is missing, so it carries no CLI. Codex records also store the
payload's `turn_id` (Claude has none); a disagreement with the env is a
fault.

**Test**: with `harness-hook` absent, Claude, Codex and Kimi each reach the
fallback and each get their own deny protocol. agy and Grok get theirs.

## 3. Conf, read by the outer before the watchdog

The path is fixed: `$HOME/.config/claude-harness/bash_guard.conf`, with no
environment override.

- **Before the watchdog**: builtin tests `[ -f ] && [ ! -L ] && [ -O ]`, one
  `read` of a regular file (which does not block), and one
  `/usr/bin/stat -c %a` (Linux) or `/usr/bin/stat -f %Lp` (macOS), which
  must print `600`.
- **Fallback**: any failure, an unknown key or value, or an unknown CLI
  means today's guard, unchanged: today's outer, inner and watchdog, with the
  agy EXIT trap.
- **Keys**:
  - `shadow_clis=`;
  - `binary_clis=` (an empty value is valid);
  - `sha256=` (required when `binary_clis` is not empty; if missing, the
    binary CLIs deny).
- **Precedence**: a CLI in `binary_clis` runs the binary. The rest of
  `shadow_clis` run the shadow. Other CLIs run today's guard.
- **Writes**: always `umask 077`, write a temp file, then `mv`.

## 4. The call, for shadow and binary CLIs: only the outer writes

The outer starts today's 3 s watcher around one job in its own process group
(`set -m`). The watcher's output goes to `/dev/null`, and it holds no job
pipe. The job, inside `raw=$( ... )`, runs these steps:

1. **Read input**: `/usr/bin/head -c 4194305` from stdin. The raw bytes
   then go through `/usr/bin/od -An -v -tx1`, so the shell variable holds
   hex, with no NUL loss and no LF loss.
2. **Accept hand-off** (section 6), with a fork failure ignored.
3. **Decide**: the producer gets the input bytes on a pipe, with NULs
   dropped exactly as today's `HOOK_INPUT=$(head -c ...)` drops them.
   - In shadow mode the producer is the inner, run with
     `HARNESS_GUARD_FRAME=1`. In that mode `emit_deny`, `refuse_tool` and
     the inner's EXIT trap write one frame to the inner's stdout instead of
     the host's fds. The inner's stderr goes to `/dev/null`.
   - In binary mode the producer is `harness-check bash-guard --framed`,
     after the outer has run `/usr/bin/sha256sum` (Linux, p50 2.3 ms) or
     `/usr/bin/openssl dgst -sha256` (macOS, p50 3.2 ms) on the file and
     found it equal to `SHA256SUMS`.
   - Each producer reads stdin to EOF before it answers. That is part of the
     contract: the writer never gets SIGPIPE.
   - Each producer runs every child with the frame pipe closed or
     redirected, so the pipe reaches EOF when the producer exits.
4. **Capture the frame**: the producer's stdout goes through
   `/usr/bin/head -c 1048577 | /usr/bin/od -An -v -tx1`.
5. **Pipeline status**: the job prints `:` followed by every
   `${PIPESTATUS[@]}`, then exits.

**The frame** is `HC1 <exit> <n_out> <n_err>\n<out bytes><err bytes>HC1-END`,
with no trailing LF.

The outer validates the decoded hex, not a lossy variable. It accepts the
answer only if every one of these holds:

- the job finished before the watchdog;
- every status is exactly `0`;
- at most 1,048,576 bytes were captured (1,048,577 means over the limit);
- there is no `00` byte;
- the header parses, and exactly `n_out + n_err` bytes follow it;
- `HC1-END` is the last 7 bytes, then EOF;
- `<exit>` is exactly `0` or `2` (today's mapping, `bash_command_guard.sh:55-65`);
- stdout is empty or one deny JSON of the CLI's exact shape;
- stderr is empty on exit 0 and one refusal line on exit 2;
- agy has exit 0.

The outer then writes stdout and stderr once, and only then does any shadow
work (section 5).

Anything else discards every byte of the frame and makes the outer deny on
its own, without jq or `lib.sh`. Today's outer agy EXIT trap is not armed on
this path.

What the CLI sees:

| fault | agy | grok | claude, codex, kimi |
|---|---|---|---|
| EOF without a frame, a partial frame, an invalid exit value, a read failure mid-way | exit 0 + one `{"decision":"deny",...}` | stderr line + exit 2 | stderr line + exit 2 |
| any non-zero stage status: producer exit 2 from a Go fatal error, a signal after a complete allow frame, a `head` or `od` failure, writer SIGPIPE | same | same | same |
| a frame over 1 MiB, a NUL, wrong byte counts, a bad terminator | same | same | same |
| binary missing, sha256 mismatch, `sha256=` missing, exec E2BIG or ENOEXEC | same | same | same |
| watchdog at 3 s (hang, SIGSTOP, deadlock): the job's group is killed and partial output discarded | same | same | same |
| a valid frame | the frame's answer | the frame's answer | the frame's answer |

There is one test per row per CLI, including:

- a 4 MiB allow input (no SIGPIPE);
- a producer child that keeps the pipe open for 180 ms (EOF timing);
- a deadline racing a complete frame.

harness-check's internal deadline is 2.5 s, below the watchdog's 3 s.

**Known byte differences from today**: bash's own diagnostics from the
inner (the #493 pin classes `cd-error-text` and `bash-nul-warning`) no
longer reach the host on shadow and binary CLIs. Decisions are unchanged.

## 5. Shadow: after the answer, bounded, outside the watchdog

After the outer has written the answer and fixed its exit code, it hands off
once and then exits. A fork failure is ignored.

1. **Slot before fork**:
   - The outer tries `set -C; : > slots/<i>` for i = 1..4, in
     `~/.local/state/claude-harness/slots/`, created at install with mode
     0700. No `mkdir`, no `lib.sh`.
   - If no slot is free, there is no fork, and the call shows as missing.
2. **Fork**, run as `set -m` so the hand-off is one process group:
   `{ printf '%s' "<frame>" | harness-check shadow-record --slot <i>; } </dev/null >/dev/null 2>&1 &`.
   A sibling reaper, `( /bin/sleep 5; [ -e slots/<i> ] && kill -KILL -- -<pgid>; rm -f slots/<i> ) &`,
   runs in its own group.
3. **Normal end**: `shadow-record` kills its reaper and removes the slot, so
   a reused PGID is never killed.
4. **Priority**: `shadow-record` sets `setpriority` +10 and, on Linux,
   `ioprio_set` IDLE on itself at start. The `printf` writer is a plain
   subshell.
5. **Shadow frame** carries:
   - the nonce;
   - the CLI;
   - the input bytes;
   - the live answer's exit code, stdout and stderr: the exact bytes the
     outer wrote;
   - the startup cwd, `$PWD` before agy's `cd`;
   - the mode.
6. **What `shadow-record` does**:
   - re-hashes the binary at the same absolute path;
   - decides with `Decide`;
   - compares exit, stdout and stderr byte for byte, plus the decision kind
     by the CLI's protocol;
   - appends one record (section 6).

**What the CLI sees on a shadow fault** (crash, hang, SIGSTOP, huge output,
no slot, fork failure): nothing. The answer was written and the exit code
fixed before the fork, and the hand-off holds none of the host's fds.

**Watchdog-timeout calls**: the outer first writes its deny, then hands off
a `live=guard-timeout` record the same way, then exits.

**Tests**: every #493 gate input and existing-test call must give
byte-equal live output against the frozen old guard, apart from the pin
classes in section 4, under each of these:

- shadow off;
- shadow on;
- the child hung, or SIGSTOPped before taking a slot;
- the watchdog shortened to 150 ms, with a 250 ms delay before the
  hand-off.

Residual processes must be zero 6 s after one SIGSTOPped child and 50
following calls.

## 6. Counting with a known denominator

**Accept record** (step 2 of section 4):

- Before deciding, the outer hands the input and a per-call nonce
  (`$$`, start seconds, `$RANDOM`) to `harness-check shadow-accept`. That
  hand-off is forked the same way, with its own slot.
- `shadow-accept` writes one content-free record: CLI, `session_id`,
  `tool_use_id`, nonce, and a sequence number assigned under the log lock.
  The ids are parsed from the payload by Go.
- A fork failure or no slot means no accept record, which the transcript
  match below catches.

**Shadow record**: one per call, content-free. Fields:

- time, nonce, CLI, `session_id`, `tool_use_id`, `turn_id`;
- mode;
- the three version hashes: guard, dependency set, binary;
- sha256 of the live exit, stdout and stderr, and of harness-check's;
- decision match and byte match;
- the pin class of a byte-only difference;
- decide ms;
- outcome: `ok`, or `fault:<what>`.

`shadow-record` writes a `fault:deadline` record at 4 s, before the reaper.

**Matching**:

- accept and shadow records match one to one by nonce, in both directions;
- accept records match each CLI's transcripts by `tool_use_id`:
  - Claude: tool_use ids, including subagent sidechain transcripts;
  - Codex: the rollout's `call_id`;
  - Kimi, Grok and agy: their session logs' call ids.
- A missing or duplicate record, in either direction, fails.
- A path whose completeness cannot be proven is not eligible for cutover.
  Example: Codex `--ephemeral`, which has no transcript and no rollout. A
  Codex window containing an accept record with no rollout match is not
  eligible.

**Log**:

- **Path**: `${HARNESS_CHECK_SHADOW_LOG:-$HOME/.local/state/claude-harness/harness-check-shadow.jsonl}`.
  It must be a regular file, owned by the user, mode 0600, checked with
  `lstat`, created with umask 077.
- **Lock**: `flock` `LOCK_NB`, retried 20 times, 10 ms apart.
- **Cap**: 64 MiB, with the sentinel line's length reserved. A failed or
  skipped write is a missing record.

**Cutover criteria, per CLI** (all must hold; then the owner decides):

| criterion | bound |
|---|---|
| window | ≥ 72 h on one guard hash, one dependency hash and one binary hash |
| completed `mode=shadow` comparisons | ≥ 300 |
| accept ↔ shadow ↔ transcript matching | complete and one to one, no unproven path |
| decision mismatches | 0 |
| byte-only mismatches | only the pinned classes |
| binary or shadow faults | 0 |
| today's guard timeouts | counted separately; they do not block cutover |
| decide time | p50 ≤ 5 ms, p99 ≤ 25 ms, max ≤ 100 ms |
| hand-off and outer overhead (PR bench and step-7 smoke, not per call) | ≤ 1 ms at 200 KB, ≤ 5 ms at 4 MiB (yoichi: 170 µs at 2 KB, 770 µs at 200 KB) |

#489 is out of 7b acceptance.

## 7. Equivalence, drift and #499

- **Placement**: `plugins/harness-core/hook_runner/`, holding `go.mod`,
  `vendor/`, `guard/`, `cmd/harness-check/`, `gen_catalog.sh`, `harness/`
  and `SHA256SUMS`.
- **Baseline**: the old side of the gate is a frozen, unmodified worktree of
  the dev head the PR is rebased on (`git worktree add --detach`). The new
  side is the PR tree.
- **Gate scripts**: the PR updates the moved paths in `gen_catalog.sh` and
  `in_container.sh`. Drift hashes add `lib/portable.sh` and `grep_files.py`.
- **#499**: it changed `grep_files.py` on the read guard's Grep path
  (`credential_file_read_guard.sh:360`). `--classify-path` returns before
  that (`:65-71`), so harness-check has nothing of #499 to port. The agy
  `grep_search` comparison runs the read guard itself on the frozen and PR
  trees, byte for byte: all 11 deny cases and the allow controls of
  `test_audit0803_guard_holes.py:536-556`.
- **Before a CLI switches**: the gate stage `selector` runs the real PR
  guard, with a conf naming that CLI in `binary_clis`, against the frozen old
  guard on every case. The answers must be byte-equal or pinned.

## 8. Build and handover

- **Build**: yoichi builds both targets with
  `CGO_ENABLED=0 GOTOOLCHAIN=local GOFLAGS=-mod=vendor go build -trimpath -buildvcs=false -ldflags='-s -w'`,
  with Go pinned in `go.mod`. The colima Linux build must give the same
  `linux/amd64` sha256.
- **Pin**: both hashes go into `SHA256SUMS` in the PR.
- **Handover**: yoichi hands the `linux/amd64` file and its hash to the
  parent. yoichi installs nothing live.

## 9. Live steps on chichibu (the parent runs these)

1. **Back up** to `~/sanada_backup_persistent/stage7b_<ts>/`:
   - the live checkout's `HEAD` sha;
   - `~/.config/claude-harness/`;
   - `~/.local/libexec/claude-harness/`;
   - agy's installed plugin directories, with a sha256 list.
2. **Assert no conf**: `bash_guard.conf` must not exist, else stop.
3. **Update the checkout** to the merged dev commit. With no conf, it is
   today's guard.
4. **Install the binary**:
   - `mkdir -m 0700 -p ~/.local/libexec/claude-harness ~/.local/state/claude-harness/slots ~/.config/claude-harness`;
   - copy the yoichi file to a temp name there, check its sha256 equals
     `SHA256SUMS`, `chmod 0555`, then `mv` it into place.
5. **Reinstall agy**: `agy plugin install` for harness-core and
   harness-rails, check that `check_agy_plugin_drift.py` shows no drift, and
   start a new agy conversation.
6. **Enable shadow**: `umask 077`, write the conf through a temp file and
   `mv`, with `shadow_clis=<all>`, `binary_clis=` and `sha256=<hash>`.
7. **Smoke each CLI's real path**: one harmless command and one
   fake-credential command per CLI.
   - The answers are unchanged.
   - Each call has one accept record and one `ok` shadow record with the
     right CLI, and its `tool_use_id` matches the transcript.
   - Measure the hand-off and outer overhead.
8. **Report**: after at least 72 h, run `shadow_report.py` and give it to the
   owner.
9. **Cutover, per CLI** on the owner's go:
   - run the gate `selector` stage for that CLI;
   - rewrite the conf with only that CLI added to `binary_clis`;
   - smoke that CLI: it shows `mode=binary` records and its answers are
     unchanged;
   - check that every other CLI still shows its old mode.
   - On any failure, take that CLI back out, confirm a `mode=shadow`
     record, and stop.
10. **Rollback check**: remove that CLI only, confirm, then add it back.

**Rollback**: remove the CLI from `binary_clis`. This needs no Bash tool. If
the binary denies everything, edit or delete the conf in a terminal or
editor; a missing conf means today's guard.

**Full restore**:

- delete the conf;
- reset the checkout to the saved `HEAD`;
- restore `~/.local/libexec/claude-harness/` and `~/.config/claude-harness/`;
- reinstall agy;
- check agy's plugin directories against the saved sha256 list;
- start a new agy conversation.

## 10. Carry-over from #493

From its round-4 review
(https://github.com/hrmtz/claude-harness/pull/493#issuecomment-7975120542):

- The gate fails closed on any missing, duplicate, empty or unmatched
  artifact, and on a generator failure (no SKIP).
- Each result is bound by hash to its input, fault, environment and cwd.
- agy is judged only by agy's protocol.
- A timeout is never counted as a block.
- The 7b review includes a search for new bypass inputs.
