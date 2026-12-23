# Harness lightening stage 7b: harness-check replaces bash_command_guard live

Stage 7a (PR #493) built `harness-check`, a Go port of the whole decision of
`plugins/harness-core/hooks/bash_command_guard.sh`, and a container gate that
compares it byte for byte with today's guard. The owner approved 7b: make
harness-check the live Bash guard, first in shadow, then by cutover. This memo
fixes the shape of the 7b implementation PR and of the live steps.

## 1. Placement

Move `prototypes/hook_runner/` to **`plugins/harness-core/hook_runner/`**,
beside the plugin's `bin/`, `hooks/`, `lib/` and `tests/`:

```
plugins/harness-core/hook_runner/
  go.mod  go.sum  vendor/        module deps vendored (gopkg.in/yaml.v3): no network to build
  guard/                         the library (Decide), catalog.json with the guard files' sha256
  cmd/harness-check/             the executable
  gen_catalog.sh                 regenerates guard/catalog.json from the live guard
  harness/                       container gate, pins, selftest (as in #493)
  SHA256SUMS                     expected sha256 of each release build (section 2)
```

The tiny Go/Rust bench (`bench/`) is not moved. No binary is committed.

The implementation PR rebases on the current `dev` (537b0f3 or later). The
gate's shell baseline is always the dev head the PR is rebased on:
`run_gates.sh` already records the merge base in `baseline.txt` and stops if
`plugins/` differs from it. Since 0e10124, #499 (#462, agy `grep_search`
Includes in the read guard's enumeration) and #501 merged. #499 changes
`grep_files.py`, which the read guard runs on the Grep path; the bash guard
reaches the read guard only through `credential_file_read_guard.sh
--classify-path`, which #499 did not change. The 7b PR still:

- adds `grep_files.py` to the drift hash list (`gen_catalog.sh` "sources"), so
  any later change to it fails `go test` and the gate until it is reviewed;
- ports #499's behaviour wherever harness-check's read-guard code path
  reaches it;
- adds #499's deny cases to the comparison corpus as agy `grep_search`
  payloads compared against today's read guard: Includes `["*","!x"]`,
  `["*.ENV"]`, `["./*"]` and `Includes: null`.

## 2. Builds and distribution

Hosts: chichibu `linux/amd64`; yoichi and laddie `darwin/arm64`.

- **Build** (the same command on every host):
  `CGO_ENABLED=0 GOTOOLCHAIN=local GOFLAGS=-mod=vendor go build -trimpath -buildvcs=false -ldflags='-s -w' -o harness-check ./cmd/harness-check`.
  The Go version is pinned in `go.mod` (`toolchain go1.27.5`). With `-trimpath`,
  no cgo, no VCS stamp and vendored deps, the output is reproducible: the same
  commit gives the same bytes on any build host.
- **Pin**: the 7b PR commits `SHA256SUMS` with one line per target. These are
  built on yoichi by cross-compiling both targets, and a second build in the
  colima Linux container must give the same `linux/amd64` hash.
- **Install**: each host builds from the merged commit and installs the
  binary with `install -m 0555` at
  `~/.local/libexec/claude-harness/harness-check`, but only if `shasum -a 256`
  equals that target's `SHA256SUMS` line. A host without Go 1.27.5 gets the
  yoichi-built file by `scp`, and the same hash check applies.
- **Verify on install**:
  - `harness-check sources` equals the sha256 of the checkout's guard files;
  - `harness-check rules` lists the expected ids;
  - `harness/smoke_live.sh`, a new script with fake payloads only, passes:
    one allow and one deny per CLI shape (Claude, Codex, Kimi, Grok, agy with
    and without the env var).
- **No network at hook time.** The hook runs only the installed file.
- **Per-call integrity check**: the hook passes the expected sha256
  (section 3), and harness-check hashes its own executable before deciding
  (about 2 ms for 3.3 MB; measure it in shadow). On a mismatch it refuses.

## 3. Registration

Today every CLI reaches the same script:

| CLI | how it reaches the guard |
|---|---|
| Claude, Codex | `hooks.json` runs `~/.local/bin/harness-hook harness-core hooks/bash_command_guard.sh`. The dispatcher (`plugins/harness-core/bin/harness-hook`) checks the plugin name and the relative path, sets `CLAUDE_PLUGIN_ROOT`, and does `exec bash <live checkout>/plugins/harness-core/hooks/bash_command_guard.sh`. |
| agy | With `ANTIGRAVITY_CONVERSATION_ID` set, it skips the dispatcher and runs `exec bash "${CLAUDE_PLUGIN_ROOT}/hooks/bash_command_guard.sh"`. |
| Grok, Kimi | Their installers derive the script path from `hooks.json`. |

**What changes:**

- The dispatcher does not change, and neither do `hooks.json`,
  `cross_cli_hooks.json` or any installed CLI config. Special-casing the guard
  in the dispatcher would miss agy, which bypasses it.
- The only change is a selector at the very top of `bash_command_guard.sh`. It
  runs before the watchdog and before `source lib.sh`, and it reads one host
  file: `${HARNESS_BASH_GUARD_CONF:-$HOME/.config/claude-harness/bash_guard.conf}`.

```
mode=shell|shadow|binary        # missing file, or any other value = shell
sha256=<64 hex>                 # expected harness-check hash for this host
```

The selector uses only bash builtins (`read` from the file, `case`, `[ -x ]`):
no subprocess, no here-string, no temp file. It is skipped in two cases: in
the guard's inner re-exec (`BASH_COMMAND_GUARD_INNER`), and in the shadow's
own child (`HARNESS_CHECK_SHADOW_CHILD=1`).

- `shell`: falls through. Today's guard, byte for byte.
- `shadow`: runs `harness-check shadow --guard "$0" --expect-sha256 <hex>` as
  a child, not with `exec` (section 4).
- `binary`: runs `harness-check bash-guard --expect-sha256 <hex>` as a child,
  not with `exec` (section 7).

Installing 7b with no conf file changes nothing live.

## 4. Shadow

The live decision stays with `bash_command_guard.sh`. `harness-check shadow`
is the parent process:

1. It streams stdin to a child `bash bash_command_guard.sh`, which starts at
   normal priority with `HARNESS_CHECK_SHADOW_CHILD=1`. On the way it tees the
   first 4 MiB + 1 bytes into memory, all that harness-check's own decision
   needs.
2. It forwards the child's stdout, stderr and exit code verbatim. **These
   are the hook's answer.**
3. After starting the child, it lowers its own priority: `setpriority` +10,
   and on Linux `ioprio_set` IDLE. The child keeps normal priority, since it
   was forked first.
4. It decides in process (the same `Decide` as `bash-guard`) and compares
   exit code, stdout and stderr, and the decision kind read by the host's
   protocol (agy blocks only on exit 0 with a JSON deny).
5. **The mismatch log is the only write.** It is written by the shadow
   parent itself, not via `lib.sh` (no `mkdir`, no `hooks.log`, no
   `$TMPDIR` files):
   - **Where**: `${HARNESS_CHECK_SHADOW_LOG:-$HOME/.local/state/claude-harness/harness-check-shadow.jsonl}`.
     The directory is created once at install, mode 0700. If it is missing,
     the shadow writes nothing.
   - **How**: `open(O_WRONLY|O_APPEND|O_CREAT, 0600)`, then one `write` of one
     line of at most 4 KiB.
   - **Cap**: if `fstat` shows the file at 16 MiB or more, nothing is written.
   - **What**: only on a byte or decision mismatch, or a shadow error.
   - **Record**: time; CLI; sha256 of the payload; for each side, exit code,
     sha256 of stdout and of stderr, kind and wall ms; harness-check's rule
     ids; and the binary's sha256.
   - **Never in the log**: command text, stdout text or stderr text. The log
     cannot hold a credential. A mismatch is investigated on chichibu from
     that session's own transcript, which stays on the host.
6. **Bounds:**
   - harness-check's decision normally finishes inside the old guard's run
     (1.4 ms vs 61–90 ms, #493 gate).
   - After the child exits, the parent waits at most **100 ms** for its own
     decision. Past that it records `shadow-timeout` and exits with the
     child's answer.
   - The hard added latency is therefore 100 ms plus one append. The
     expected p99 added latency is at most 10 ms; shadow measures it.
7. **A shadow failure never changes the live decision:**
   - If harness-check cannot start (missing, not executable, wrong
     architecture: exit 126/127 before it reads stdin), the selector falls
     through to today's guard on the untouched stdin.
   - If the hash is wrong, or harness-check's own decision panics or times
     out, harness-check still forwards the child's answer and records the
     failure.
   - Residual risk: a Go runtime fatal error after stdin was read and before
     the answer is forwarded. Then the selector sees an exit code that is not
     0 or 2 and refuses through `lib.sh` `refuse_tool`. That is a deny, never
     an allow.

This avoids each item of #480's cause P:

- `lib.sh`'s `mkdir -p ~/.claude/state` runs only inside the live child, as
  it does today. The shadow does not source `lib.sh`.
- The selector and the shadow use no heredoc or here-string, so bash 3.2
  writes no `$TMPDIR` files for them. The child guard writes what it writes
  today.
- No installed script needs to stay byte-identical: the selector is the 7b
  change itself, reviewed in its PR.
- Nothing on the shadow's path writes the live `hooks.log`.

## 5. Cutover criteria

Measured on chichibu in shadow; the owner decides cutover after seeing them.

| criterion | bound |
|---|---|
| shadow duration | ≥ 72 h continuous, after the last binary or guard change |
| calls per CLI, counted from each CLI's own session logs in the window | Claude ≥ 2,000; Codex ≥ 500; Kimi, Grok, agy ≥ 100 each (or every call in 7 days if fewer) |
| decision mismatches per CLI | **0** |
| shadow errors (hash, panic, `shadow-timeout`) | **0** |
| byte-only mismatches | only the pinned classes of #493 (bash's own `cd:` / NUL warning lines on stderr) |
| harness-check's own decision time | p50 ≤ 5 ms, p99 ≤ 25 ms (#493 gate: 1.4 ms typical, 10.9 ms for an 8 KiB command) |
| added hook latency in shadow | p50 ≤ 5 ms, p99 ≤ 20 ms, max ≤ 110 ms |

`harness/shadow_report.py` (new, read-only) prints these numbers from the
mismatch log and the session logs.

## 6. Rollback

One line in `~/.config/claude-harness/bash_guard.conf`:

```
mode=shell
```

This takes effect on the next hook call, with no restart, reinstall or
settings edit. Deleting the file has the same effect.

## 7. Fail-closed in `binary` mode

In `binary` mode the selector reads stdin once (`HOOK_INPUT=$(head -c
4194305)`, NULs dropped exactly as today's guard drops them) and pipes it to
harness-check. On anything but exit 0 or 2 it refuses through `lib.sh`
`refuse_tool`. That function denies in the host's shape: stderr plus exit 2
for Claude, Codex and Kimi; agy's JSON deny with exit 0; and for Grok,
stderr plus exit 2.

| failure | answer |
|---|---|
| binary missing or not executable | the selector refuses (`refuse_tool`) |
| wrong sha256 (self-hash ≠ `--expect-sha256`) | harness-check refuses in the host's protocol |
| crash: Go panic | recovered; harness-check refuses |
| crash: runtime fatal error or signal | exit not 0/2; the selector refuses |
| timeout | harness-check's 3 s deadline refuses (agy: JSON deny), 2 s before the hook's 5 s kill |
| unreadable or oversized input, invalid JSON | harness-check refuses, as today's guard does (#493 `TestFailClosed`) |

Each row gets one test in `plugins/harness-core/tests/` that runs the
selector with a stand-in binary.

## 8. Out of 7b acceptance

#489 (the per-CLI protection inventory) is not part of 7b acceptance. 7b
accepts equivalence with today's `bash_command_guard.sh` per CLI, not new
protections.

## 9. Live changes on chichibu (the parent runs these; yoichi never touches live)

1. Back up `~/.config/claude-harness/`, if it exists, to
   `~/sanada_backup_persistent/stage7b_<ts>/`.
2. Update the live checkout that `~/.local/bin/harness-hook` resolves to the
   merged `dev` commit. The selector is now present; with no conf file it is
   inert.
3. Build (section 2), check the hash against `SHA256SUMS` `linux/amd64`, and
   `install -m 0555` to `~/.local/libexec/claude-harness/harness-check`.
4. `mkdir -m 0700 -p ~/.local/state/claude-harness ~/.config/claude-harness`.
5. Run `harness/smoke_live.sh` against the installed binary (fake payloads
   only).
6. Write `~/.config/claude-harness/bash_guard.conf`: `mode=shadow` and
   `sha256=<linux/amd64 hash>`.
7. Check one real call of each CLI: the answer is unchanged, and the log stays
   empty or holds only expected records.
8. After at least 72 h, run `harness/shadow_report.py` and give the numbers to
   the owner.
9. On the owner's go: change the line to `mode=binary`. Rollback is
   `mode=shell` (section 6).
