# Harness lightening stage 7b: harness-check replaces bash_command_guard live

Stage 7a (PR #493) built `harness-check`, a Go port of the whole decision of
`plugins/harness-core/hooks/bash_command_guard.sh`, and a container gate that
compares it byte for byte with today's guard. The owner approved 7b: first
shadow, then an owner-decided cutover per CLI. This memo fixes the shape of
the 7b implementation PR and the live steps. Cost figures marked "yoichi"
were measured in the colima Linux container and on macOS on yoichi; chichibu
remeasures them at step 7 of section 7.

## 1. Threat model and what each check is for

Everything below runs as the user. The same uid can replace the binary,
`SHA256SUMS`, the conf, the guard script and `lib.sh`. No check here is a
boundary against that user or code acting as that user; the guard's own
header already scopes that out.

The checks exist for these failures:

- a stale, partial or wrong-architecture binary;
- a conf typo;
- a hung or crashed child;
- the shadow disturbing the live answer.

The binary's own hash of itself can only detect corruption or staleness,
because a replaced binary could simply skip that check. The trusted side is
the shell parent (section 3).

## 2. Shadow: never in the live path

`bash_command_guard.sh` keeps reading stdin, deciding, writing stdout and
stderr, and exiting exactly as today. The only change is in the inner guard's
EXIT trap, after the answer is written:

1. **Live capture.** Every answer path of the inner guard (`emit_deny`,
   `refuse_tool`, and the few direct `printf; exit` refusals) records the
   answer it prints in shell variables: exit code, stdout, stderr. This adds
   no write and no subprocess. Bash's own diagnostics (`cd:`, NUL warnings)
   are not captured, so they show as #493's pinned byte-only classes.
2. **Conf read.** If the conf (section 3) says `shadow=on`, the trap hands
   off and returns.
3. **Hand-off.** In the hand-off, `set -m` gives the child its own process
   group, so the watchdog's group kill and the host cannot take it down.
   The command is
   `{ printf '%s' "<frame>" | harness-check shadow-record; } </dev/null >/dev/null 2>&1 &`.
   - The frame carries: a header line with the lengths of the input, live
     stdout and live stderr; the live exit code; the CLI; the guard's sha256
     from the conf; and the bytes themselves.
   - `HOOK_INPUT` is already in memory and capped at 4 MiB + 1 by
     `read_guard_input`.
   - There is no heredoc, no here-string and no temp file.
   - The live process never reads the child's output and never waits for it.
4. **Hand-off cost (yoichi, bash 5.2)**: a fork of about 170 µs for a 2 KB
   input and 770 µs for 200 KB. The writer is the background subshell, so a
   stopped or hung child blocks only that subshell, never the live process.
   The bound to measure in the PR is p99 ≤ 1 ms at ≤ 200 KB, and ≤ 5 ms at
   4 MiB.
5. **The child.** `harness-check shadow-record` does all of the following,
   and nothing else in the call path does any of it:
   - lowers its own priority (`setpriority` +10; Linux `ioprio_set` IDLE);
   - sets a 2 s deadline for itself;
   - decides on the same input with `Decide`, and compares exit code, stdout
     and stderr byte for byte, plus the decision kind by the host's protocol;
   - appends one record (section 6).
6. **What a child failure can change**: a crash, hang, SIGSTOP, signal or
   huge output in the child changes nothing on the live side. Its stdout and
   stderr go to `/dev/null`, its stdin is a pipe from a background writer,
   and its process group is its own.
7. **Timeout calls.** The watchdog's timeout path in the outer shell knows no
   input. It hands off a record with `live=timeout` and no payload, so
   timeouts are counted, not lost.

**Proof required in the PR** (one test file):

- every #493 gate input and existing-test call is run with shadow off and
  with shadow on, under three child variants: normal, hung (`sleep 30`), and
  SIGSTOPped right after the fork;
- live stdout, stderr and exit must be byte-equal in every variant;
- the added wall time per call must stay within the hand-off bound above.

## 3. Conf and cutover mode: the shell parent owns the call

**Conf.** The path is fixed: `$HOME/.config/claude-harness/bash_guard.conf`,
with no environment override. The parent reads it with builtins only, at the
first step of the inner guard, under the existing 3 s watchdog.

- **Validity**: it must pass `[ -f ] && [ ! -L ] && [ -O ]`, and its mode
  must be readable only by its owner.
- **Format**: lines `key=value`, with keys `shadow=on|off`,
  `binary_clis=<comma list of claude,codex,kimi,grok,agy>` and
  `sha256=<64 hex>`.
- **Fallback to shell**: an unreadable file, a wrong owner, a symlink, an
  unknown key or value, or a missing file all mean `shadow=off` with an empty
  `binary_clis`. That is today's guard.
- **Atomic writes**: the conf is always written to a temp file in the same
  directory, then `mv`'d over the old one.

**Binary mode** (the call's CLI is in `binary_clis`). The parent is the inner
guard shell, under the existing watchdog, and it owns the whole call:

1. **CLI.** The parent determines the CLI before touching input. `agy` if
   `ANTIGRAVITY_CONVERSATION_ID` is set. `grok` if `GROK_SESSION_ID` or
   `GROK_HOOK_EVENT` is set. Otherwise it is decided after the read, by
   builtin substring tests matching `is_agy_hook`'s keys, and on a read
   failure it falls back to Claude-shape.
   - Real agy sets the env var; agy's registration already relies on it.
   - A payload-only agy call whose input cannot be read is the one case
     answered in the Claude shape. It is listed in section 4.
2. **Integrity.** The parent checks the binary's sha256 against the conf's
   `sha256` line and the committed `SHA256SUMS`, before running it. The tool
   is `sha256sum` on Linux (yoichi container p50 2.3 ms for 3.3 MB) and
   `/usr/bin/openssl dgst -sha256` on macOS (p50 3.2 ms; `shasum` would
   cost 15 ms). The PR measures it on each host. A missing binary, an
   unreadable one, a mismatch, or a missing `sha256` line all mean deny.
3. **Read.** `HOOK_INPUT` is read as `read_guard_input` reads it today, with
   NULs dropped the same way.
4. **Run.** `harness-check bash-guard --framed` gets the input through a
   pipe. Its stdout is captured, capped at 1 MiB with `head -c`, and stderr
   goes to `/dev/null`.
   - `--framed` prints `HC1 <exit> <len_out> <len_err>\n`, then the two
     byte strings, then `HC1-END\n`.
   - With `LC_ALL=C`, the parent accepts the answer only if all of these
     hold: the frame is complete; the lengths match; exit is 0 or 2; agy has
     exit 0 with an empty stdout or a JSON deny; the others have exit 0 with
     an empty stdout or the shape's deny, or exit 2 with an empty stdout.
5. **Write once.** The parent prints stdout, prints stderr to fd 2, and
   exits with the code.

Any other outcome makes the parent deny on its own in the CLI's protocol,
without jq: agy gets exit 0 and a fixed `{"decision":"deny","reason":"..."}`;
the others get one stderr line and exit 2. The 0 or 2 exit code is never
passed through from the child.

## 4. Fail-closed (binary mode)

| failure | answer |
|---|---|
| conf unreadable, symlink, wrong owner, unknown value | shell (today's guard), not binary |
| binary missing, not executable, sha256 mismatch, `sha256` line missing | parent deny |
| stdin unreadable (`head` fails) | parent deny (CLI from env; payload-only agy gets the Claude shape: residual) |
| harness-check exits 2 from a Go fatal error, or killed by a signal | malformed frame, so parent deny |
| partial output, a frame over 1 MiB, wrong lengths | parent deny |
| hang, deadlock, SIGSTOP of the child | the existing watchdog kills the group at 3 s and refuses (agy env: JSON deny) |
| timeout inside harness-check | its 3 s answer is a well-formed refuse frame, or the watchdog |
| jq or `lib.sh` broken | the parent's deny path uses neither |
| E2BIG | not reachable: input goes by pipe, not argv |

Each row gets one test per CLI shape, with and without the agy env var, in
`plugins/harness-core/tests/`, using a stand-in binary.

## 5. Placement, equivalence and drift

- **Placement**: move `prototypes/hook_runner/` to
  `plugins/harness-core/hook_runner/`. It holds `go.mod`, `vendor/`,
  `guard/`, `cmd/harness-check/`, `gen_catalog.sh`, `harness/` and
  `SHA256SUMS`.
- **Rebase and baseline**: the PR rebases on the current dev (537b0f3 or
  later). The gate's shell baseline is always that dev head, kept as a
  frozen, unmodified checkout (`git worktree add --detach <dev head>`)
  mounted read-only as the old side. The PR's own tree, with the move and
  the selector, is the new side, so `run_gates.sh` no longer requires
  `plugins/` to equal the merge base.
- **Gate scripts**: the PR updates the moved paths in `gen_catalog.sh` and in
  `in_container.sh`'s source list, and catalog generation failures are
  errors, not skips.
- **Drift hashes** add `lib/portable.sh` (sourced by `lib.sh`) and
  `hooks/grep_files.py`.
- **#499**: #499 changed `grep_files.py`, which the read guard runs on the
  Grep path (`credential_file_read_guard.sh:360`). The bash guard reaches the
  read guard only through `--classify-path`, which returns before any
  Includes enumeration (`:65-71`). So harness-check has nothing of #499 to
  port. The PR's agy `grep_search` comparison runs the read guard itself
  (unchanged by 7b) on the old frozen tree and on the PR tree, byte for
  byte, to prove the move and the selector leave it alone. The cases come
  from `test_audit0803_guard_holes.py:536-556`:
  - all 11 deny cases: `["*","!.env"]`, `["*","!*"]`, `["*.ENV"]` and
    `["./*"]`, then, with `.ignore`: `["*"]`, `["*.py","*"]`, `"*"`,
    `"*.py,*"`, `false`, `null` and `["*.py",1]`;
  - the allow controls: `["*.py"]`, `"*.py"`, `["* notes"]` and `[]`, and
    `["*.py"]` with `.ignore`.

## 6. Shadow log and cutover criteria

**One content-free record per call**, written by the child only. The fields:

- time;
- CLI;
- live kind and binary kind;
- decision match and byte match;
- guard sha256 and binary sha256;
- live wall time (from the frame), the binary's decide ms, and the
  hand-off µs;
- outcome: `ok`, `fault:<what>` or `live=timeout`;
- for a selector fallthrough, `fallthrough:<reason>`.

No command, stdout or stderr text goes in the log.

**Where and how it is written:**

- **Path**: `$HOME/.local/state/claude-harness/harness-check-shadow.jsonl`.
  The directory is created at install with mode 0700. The child checks that
  the directory and the file are owned by the user and are not symlinks;
  otherwise it writes nothing, and the gap shows as missing calls.
- **Append**: under `flock` on the file, as one `write`.
- **Cap**: 64 MiB. The child counts the line's length against the cap; a
  line that would cross it is replaced by one
  `{"sentinel":"cap-reached"}` line, and nothing is written after that.

`harness/shadow_report.py` prints all criteria per CLI from this log alone.
Cutover **fails** for a CLI on any of these:

| criterion | bound |
|---|---|
| shadow duration | ≥ 72 h after the last binary or guard change |
| calls in the log | ≥ 300 per CLI, absolute (no "all calls if fewer") |
| decision mismatches | 0 |
| byte-only mismatches | only #493's pinned classes |
| faults, `live=timeout` from shadow, any fallthrough | 0 |
| `cap-reached` sentinel, or a gap in the log | none |
| binary decide time | p50 ≤ 5 ms, p99 ≤ 25 ms, max ≤ 100 ms |
| hand-off cost | p99 ≤ 1 ms |

A CLI that fails stays off `binary_clis`. The owner decides each CLI after
seeing the report. #489 (per-CLI protection inventory) is not part of 7b
acceptance: 7b accepts equivalence with today's guard per CLI, not new
protections.

**Rollback**: remove the CLI from `binary_clis`, or write `binary_clis=`. It
takes effect on the next call. It does not need the Bash tool: if a broken
binary denies everything, the user edits the file in a terminal or an
editor, or deletes it (missing conf = today's guard).

## 7. Live steps on chichibu (the parent runs these)

yoichi builds the binary and hands the file and its sha256 to the parent;
yoichi never installs anything live.

1. **Back up** to `~/sanada_backup_persistent/stage7b_<ts>/`:
   - the live checkout's `HEAD` sha;
   - `~/.config/claude-harness/`;
   - `~/.local/libexec/claude-harness/`;
   - agy's installed plugin hook copies (`agy plugin list`, and the plugin
     directories).
2. **Assert no conf**: `~/.config/claude-harness/bash_guard.conf` must not
   exist. If it does, stop.
3. **Update the live checkout** to the merged dev commit. With no conf, the
   selector is inert.
4. **Install the binary**:
   - `mkdir -m 0700 -p ~/.local/libexec/claude-harness ~/.local/state/claude-harness ~/.config/claude-harness`;
   - copy the yoichi-built binary to a temp name in that directory, check
     its sha256 equals `SHA256SUMS` `linux/amd64`, `chmod 0555`, then `mv`
     it to `harness-check`.
5. **Reinstall agy**: `agy plugin install` for harness-core and
   harness-rails (docs/agy_hooks.md), then `python3
   scripts/check_agy_plugin_drift.py` shows no drift. Start a new agy
   conversation.
6. **Enable shadow**: write the conf through a temp file and `mv`, with
   `shadow=on`, `binary_clis=` and `sha256=<hash>`.
7. **Smoke each CLI's real path**: Claude, Codex, Kimi, Grok and agy each run
   one harmless command and one fake-credential command.
   - Live answers are unchanged.
   - The log shows exactly one record per call, with `ok` and decision
     match.
   - Remeasure the hand-off and the sha256 cost.
8. **Report**: after at least 72 h, run `shadow_report.py` and give it to the
   owner.
9. **Cutover, per CLI** on the owner's go: rewrite the conf with that CLI
   added to `binary_clis`, then smoke it as in step 7.
10. **Rollback check**, right after step 9: set `binary_clis=` and confirm
    the next call is today's guard. Then set it back.

**Full restore**: write `binary_clis=`, then `shadow=off`; or delete the
conf. Reset the live checkout to the backed-up `HEAD`, restore
`~/.local/libexec/claude-harness/` and `~/.config/claude-harness/` from the
backup, reinstall agy from the restored checkout, and start a new agy
conversation.
