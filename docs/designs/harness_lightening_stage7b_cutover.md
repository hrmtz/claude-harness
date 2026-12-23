# Stage 7b cutover of the Bash command guard

**Keep shell in production until #495, #541 and the gates below pass.**
Then switch one existing PreToolUse entry at a time, starting with Claude
on yoichi. No live shadow, extra hook or automatic promotion. This design
authorizes no host change. File references describe [origin/dev at
025188b](https://github.com/hrmtz/claude-harness/tree/025188b4fc819915ae29ccbe5676e46fa5198ab4).
Run results are identified separately. Installation paths, deadlines and
thresholds below are proposed requirements for the implementation.

## 1. Blocking criteria before round 1

Three Claude reviewers and one Codex reviewer judge the same head. Any of
the following blocks approval, including an unspecified way to detect it.

- A missing, doubled, misrouted or unapproved guard, a lost shell fallback
  on an untouched route, or any unrelated change to user hooks or matchers.
- Promotion with a missing denominator, unsupported coverage claim, wrong
  guard commit, failed control, unexplained difference or lost deny.
  Raw log data leaving its host also blocks.
- Any of the four binary faults can allow, return the wrong protocol, leak
  partial output or run into the host timeout. Require the full two-OS test
  matrix, including agy without its environment marker.
- A deploy can leave even one Codex session working unguarded.
- Recovery depends on the broken binary, a checkout move or a second
  switch, or the plan omits recovery time, host metrics or shell lifetime.

Record findings by head. Resolve all blockers and obtain four passes.
**Stop after round 4** with unresolved findings escalated to the owner,
shell retained and no cutover. Named blanks are pending evidence, never
zero. Design review can proceed with them. Production cannot pass an
applicable gate until the owner has the measured result.

## 2. Which entry moves

The only target is `harness-core/hooks/bash_command_guard.sh`, the first
command of the second `PreToolUse` block, zero-based `[1].hooks[0]`, matcher
`Bash|Monitor|monitor`, timeout 5 s
(`plugins/harness-core/hooks/hooks.json:62-80`). Keep its position, matcher
and timeout. The switch replaces the decision for this entire slot once.
It preserves the other core guards, Sanada backup, advisors, file-read
guards, scrubbers and both rails gates as separate commands
(`plugins/harness-core/hooks/hooks.json:81-138`,
`plugins/harness-core/hooks/hooks.json:167-198`,
`plugins/harness-rails/hooks/hooks.json:4-19`).

Today the command tests for an empty `ANTIGRAVITY_CONVERSATION_ID` and an
executable `~/.local/bin/harness-hook` with the v1 marker. A failed test
runs Bash on the plugin-root copy. Otherwise it dispatches
`harness-core hooks/bash_command_guard.sh`. The installer links the
dispatcher into the user bin directory. The dispatcher follows that link
to the checkout, sets
`CLAUDE_PLUGIN_ROOT` and `HARNESS_PLUGIN_ROOT`, preserves a supplied
`PLUGIN_ROOT` and runs shell scripts with Bash. A missing target exits 127
(`plugins/harness-core/hooks/hooks.json:78`,
`plugins/harness-core/bin/install-cache-safe-entrypoints:146-149`,
`plugins/harness-core/bin/harness-hook:38-87`). On yoichi that symlink
resolved to the checkout and the dispatcher matched this revision byte for
byte. Verify each host again at deploy. A dispatcher-only change would miss
the direct paths below.

| CLI | Current source of this slot and check at install |
|---|---|
| Claude Code | The plugin union goes to `~/.claude/settings.json`. Sync expands the fallback to `~/.claude/hooks/` and copies the helpers. Verify the live command and fallback. `scripts/sync_hooks_to_live.py:19-20`, `scripts/sync_hooks_to_live.py:135-137`, `scripts/sync_hooks_to_live.py:250-267`, `scripts/sync_hooks_to_live.py:298-328` |
| Codex | Native core `hooks/hooks.json` from the selected plugin generation. Shell and unified exec match Bash. Check the feature, actual source, cache, enabled position and trust. `docs/codex_plugins.md:23-31`, `docs/codex_plugins.md:56-68`, `docs/codex_hooks.md:68-71`, `docs/hook_removal_stage2_runbook.md:706-712` |
| Grok | Native `~/.grok/hooks/harness.json`. Overlay selects the script after Sanada. Installer groups by event and matcher, stamps Grok and runs Bash on the repo path. Check `run_terminal_command` and `monitor` in the real client and disable duplicate Claude compatibility wiring. `plugins/cross_cli_hooks.json:6-13`, `install-grok-hooks.sh:12-20`, `install-grok-hooks.sh:100-113`, `install-grok-hooks.sh:123-135` |
| Kimi | Managed `[[hooks]]` block in `$KIMI_CODE_HOME/config.toml` (default `~/.kimi-code`). The renderer stamps Kimi and calls Bash directly. Check the effective profile and any legacy interception. `plugins/cross_cli_hooks.json:29-36`, `install-kimi-hooks.sh:31-34`, `install-kimi-hooks.sh:65-85`, `install-kimi-hooks.sh:109-121`, `scripts/lib/render_kimi_hooks.py:111-131` |
| agy | Plugin conversion installs copies of core and rails. Check the converted `run_command` registration in a new conversation. File drift alone skips the converted manifest. `plugins/cross_cli_hooks.json:3-5`, `docs/agy_hooks.md:3-18`, `docs/agy_hooks.md:48-60`, `scripts/check_agy_plugin_drift.py:23-32` |

### Proposed order by host

| Host | Claude | Codex | Grok | Kimi | agy |
|---|---|---|---|---|---|
| yoichi · macOS arm64 | 1 | 2 | 3, allow-only evidence | shell | shell |
| chichibu · Linux amd64 | 4 if eligible | 5 if eligible | 6 if eligible | shell | shell |

Numbers are the order of **eligible** switches. Preflight every installed
profile. Leave absent CLIs absent. For each numbered cell require at least
one local replay after #495 and #541, a verified allow and deny in that CLI,
the fault tests and a timed rollback. Keep zero-replay cells on shell. Require the
same CLI to pass on yoichi before chichibu. Kimi and agy need a later
decision with positive evidence on the target host and the same gates.
All direct invocations and unconverted copies keep the fixed shell guard.

Monitor is a separate coverage obligation. The extractor names Bash and
CLI shell equivalents, and the reconstruction uses those envelopes
(`prototypes/hook_runner/harness/session_logs.py:333-383`,
`prototypes/hook_runner/harness/gen_inputs.py:43-63`). Claude can deliver
Monitor as Bash. Grok also has literal `monitor`. Before switching the slot,
extend the #525 parity tests to both engines and actual dispatch for each
supported spelling, including command-free and malformed inputs
(`plugins/harness-core/tests/test_monitor_shell_guard.py:2-16`,
`plugins/harness-core/tests/test_monitor_shell_guard.py:64-86`,
`plugins/harness-core/tests/test_monitor_shell_guard.py:134-153`).
If an alias cannot be verified, hold the whole cell on shell.

## 3. What the offline comparison proves

For each retained call the old shell and `harness-check bash-guard` received
the same reconstructed stdin, environment and empty working tree in a
container. Equality covers **exit, stdout and stderr, byte for byte**.
There is no live routing or native macOS result in that claim
(`prototypes/hook_runner/harness/replay_worker.py:26-54`,
`prototypes/hook_runner/harness/replay_worker.py:76-85`,
`prototypes/hook_runner/harness/replay_worker.py:107-118`,
`prototypes/hook_runner/README.md:135-176`).

### yoichi, before #495 and #541

Full P=4 run, Linux arm64 in Colima. Runner `cfeddb81ce307a1e69720704d9e8b4af0a57a064`,
frozen dev `9c667d8bb747df0d8e551b6a17790c74d65a4e79`.
SHA-256 of `SHA256SUMS` is
`1041f204ede119c9c99aab089f8abd54dc0aab3968a8c4d4665b0dc6371bb762`.
The six source blobs at that frozen dev, run-6 dev and this memo's base
match (`prototypes/hook_runner/harness/sandbox.py:16-17`,
`prototypes/hook_runner/harness/sandbox.py:44-53`).

| CLI | Found | Excluded | Replayed = equal | Allow | Deny | Refuse | Unobserved hook rows |
|---|---:|---:|---:|---:|---:|---:|---:|
| Claude | 8,083 | 2,489 | 5,594 | 5,432 | 81 | 81 | 4 |
| Codex | 7,294 | 80 | 7,214 | 7,187 | 26 | 1 | 0 |
| Grok | 9 | 0 | 9 | 9 | 0 | 0 | 0 |
| Kimi | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| agy | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| **Total** | **15,386** | **2,569** | **12,817** | **12,628** | **107** | **82** | **4** |

**12,817/12,817 equal**, zero unexplained differences, timeouts or kills.
Kimi and agy have no real-call evidence. Grok has no observed deny.
All five controls passed in each of four shards.

The separate 7a corpus yielded **3,619 = 3,284 equal + 335 exact pins**,
zero excluded comparisons and zero unexplained. It includes 303 paired
fault injections. Of the pins, 240 are shell block → Go allow when a shell
dependency is replaced by a stand-in that Go does not use. Each requires a
matching injected-fault twin that still blocks. A pin is a reviewed byte
difference, never evidence that a production fault may allow. Only the
exact `cd-error-text` and `bash-nul-warning` diagnostics are eligible for
real replay, with unchanged exit, stdout and decision
(`prototypes/hook_runner/harness/summarize.py:193-219`,
`prototypes/hook_runner/harness/verify_outputs.py:48-55`,
`prototypes/hook_runner/harness/verify_outputs.py:79-82`,
`prototypes/hook_runner/harness/verify_outputs.py:151-157`).

### chichibu run 6, before #495 and #541

Kit v3 pins both heads to `b309b636e5e994504c7171e40ef66dad3e1a1c06`.
Fill only from the verified final report. Keep a distinct post-fix report.

| CLI | Found | Excluded | Replayed | Unobserved hook rows |
|---|---|---|---|---|
| Claude | {CHICHIBU_FOUND_CLAUDE} | {CHICHIBU_EXCLUDED_CLAUDE} | {CHICHIBU_REPLAYED_CLAUDE} | {CHICHIBU_UNOBSERVED_HOOK_CLAUDE} |
| Codex | {CHICHIBU_FOUND_CODEX} | {CHICHIBU_EXCLUDED_CODEX} | {CHICHIBU_REPLAYED_CODEX} | {CHICHIBU_UNOBSERVED_HOOK_CODEX} |
| Grok | {CHICHIBU_FOUND_GROK} | {CHICHIBU_EXCLUDED_GROK} | {CHICHIBU_REPLAYED_GROK} | {CHICHIBU_UNOBSERVED_HOOK_GROK} |
| Kimi | {CHICHIBU_FOUND_KIMI} | {CHICHIBU_EXCLUDED_KIMI} | {CHICHIBU_REPLAYED_KIMI} | {CHICHIBU_UNOBSERVED_HOOK_KIMI} |
| agy | {CHICHIBU_FOUND_AGY} | {CHICHIBU_EXCLUDED_AGY} | {CHICHIBU_REPLAYED_AGY} | {CHICHIBU_UNOBSERVED_HOOK_AGY} |

- Real calls {CHICHIBU_BYTE_EQUAL}/{CHICHIBU_REPLAYED}, unexplained
  {CHICHIBU_UNEXPLAINED}, timeout {CHICHIBU_TIMEOUT}, killed {CHICHIBU_KILLED}.
- 7a {CHICHIBU_7A_COMPARISONS} = {CHICHIBU_7A_EQUAL} + {CHICHIBU_7A_PINS},
  unexplained {CHICHIBU_7A_UNEXPLAINED}. Report digest {CHICHIBU_REPORT_SHA256}.

### Limits on both hosts

- **Excluded** calls count in `found = replayed + excluded` per CLI.
  Count each reason separately. Besides duplicates and unresolved blocks,
  track unparseable, missing command or cwd, oversized parser items and
  unknown record shapes (`prototypes/hook_runner/harness/session_logs.py:36-40`,
  `prototypes/hook_runner/harness/session_logs.py:514-536`,
  `prototypes/hook_runner/harness/session_logs.py:591-605`,
  `prototypes/hook_runner/README.md:79-100`). On yoichi all 2,489 Claude
  exclusions were duplicate copies. Of 106 explicit Codex blocks, 26 were
  recovered (25 denies and one refusal) and 80 unresolved. Its 8,391 opaque
  wrappers can each contain zero or more operations. No Codex-wide deny
  equivalence follows (`prototypes/hook_runner/README.md:55-78`).
- **Unobserved** evidence sits outside that equation. A tool hook ID
  without a matching shell call or explicit non-shell tool use is a
  possible gap. Claude had 514 hook rows = 437 linked + 73 non-shell + 4
  unobserved. Keep unrecognized candidates (6,262 Claude and 8 Kimi),
  no-ID definitions, clipped agy rows, vanished files and skipped links
  separate. Never convert those counts or ephemeral sessions into calls.
  Unmatched shell records with IDs fail the gate. Yoichi had zero, with
  no such IDs to test in Codex (`prototypes/hook_runner/README.md:96-131`,
  `prototypes/hook_runner/harness/replay_report.py:72-77`,
  `prototypes/hook_runner/harness/verify_outputs.py:177-179`).
- Zero directly paired hook commands on yoichi leaves reconstruction
  fidelity unknown. 12,708 retained calls reached a file probe, including
  symlink checks. Neither host recovers the original filesystem, ambient
  environment or full hook envelope. Exercise file-present paths with
  synthetic fixtures (`prototypes/hook_runner/README.md:135-160`).

## 4. Pin the guard after #495 and #541

**Cut over after both fixes.** Define `G = {CUTOVER_GUARD_COMMIT_40_HEX}`
as the single reviewed merge commit on `dev` chosen for the release, containing
both fixes, their Go mirrors, the regenerated catalog and the approved
launcher and wiring. Record the full object ID once in the release manifest.
Verify both merge commits are ancestors and their behaviors still pass.
Until that commit exists, there is no deployable pin. Both earlier runs
remain historical. Never use a moving branch, a topic head, or `b309b63`
as the release pin.

- [#495](https://github.com/hrmtz/claude-harness/issues/495). The shell body
  detects agy by environment or payload. Its outer watchdog checks only
  `ANTIGRAVITY_CONVERSATION_ID`. The Go prototype deliberately mirrors the
  resulting payload-only timeout with exit 2, which lets agy proceed
  (`plugins/harness-core/hooks/lib.sh:61-70`,
  `plugins/harness-core/hooks/bash_command_guard.sh:25-65`,
  `prototypes/hook_runner/guard/input.go:192-204`,
  `prototypes/hook_runner/cmd/harness-check/main.go:78-86`,
  `prototypes/hook_runner/harness/evidence.py:48-63`). Require
  lighten-orch-b's [joint shell and Go fix](https://github.com/hrmtz/claude-harness/pull/565).
  Force watchdog expiry and a dead guard body with environment only, payload
  only and both. Assert one exit-0 agy deny for each, on both engines.
  Include a non-agy lookalike. Ordinary agy replay sets the environment
  marker (`prototypes/hook_runner/harness/replay_worker.py:33-36`).
- [#541](https://github.com/hrmtz/claude-harness/issues/541). Require
  guard-orch's `fix/541-codex-write-stdin` shell check, Go mirror and catalog
  in the same change. Verify that a Codex `exec_command` starting an
  interactive shell reading stdin is refused **on launch** and creates no
  writable session. Check an ordinary non-interactive command still works,
  including through the real native Codex hook with its plugin environment.
  The extractor covers shell launches and does not replay `write_stdin` as
  a shell call (`prototypes/hook_runner/harness/session_logs.py:341-361`).
  Make no claim that later input is intercepted.

### Required evidence for G

1. Build fresh kits with `PR_HEAD = DEV_HEAD = G`. Freeze the six files
   and match their hashes, catalog, fixture, source, image and binary to
   the manifest. Recheck the synthetic pins, generated cases and verifier
   counts against both changes. Review every changed expectation by cause.
   In particular, a corrected timeout or new launch refusal must be present
   on both sides. Never accept a new lost deny by refreshing hashes.
2. On **each** of yoichi and chichibu, run the complete 7a corpus and
   **all** retained 7b calls on a fresh local snapshot. No sampling, input
   collapsing, delta, old journal or count-only/partial success. Require
   every shard's stdout, stderr, exit, drop and duplicate controls, exit 0,
   complete per-CLI accounting, zero unmatched shell records, zero
   unexplained differences and no real-call timeout, kill or lost block.
   Compare exclusions, gaps and rule hits to the earlier snapshot. Investigate
   new gaps and reproduce any missing class with targeted tests.
3. Record `{YOICHI_G_REPORT_SHA256}` and `{CHICHIBU_G_REPORT_SHA256}`
   independently, verify both reports with `verify_outputs.py --sha256` and
   run `prove_candidates.py` locally against the recorded prefixes. Publish
   counts and hashes only. Any change to G requires new evidence on both
   hosts (`prototypes/hook_runner/REPLAY_CHICHIBU.md:14-30`,
   `prototypes/hook_runner/REPLAY_CHICHIBU.md:38-47`,
   `prototypes/hook_runner/README.md:197-207`,
   `prototypes/hook_runner/README.md:240-257`).
4. The kit builds Linux binaries (`prototypes/hook_runner/build.sh:13-20`).
   Record the native Darwin/arm64 and Linux/amd64 release hashes separately.
   The offline comparison calls `bash-guard` while the proposed supervisor
   calls `explain`. Compare the packaged path with the direct guard on
   identical inputs on each native OS, including diagnostics, file-present
   fixtures, limits and the fault matrix below. Require byte parity on
   normal results and the specified denials on faults. A Colima result
   cannot certify the Darwin artifact.

## 5. Deploy with Codex approval intact

**Blocked on fm-orch's [#528 procedure](https://github.com/hrmtz/claude-harness/issues/528).**
Apply it to the whole host, including a Claude-first rollout. The
[yoichi report](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7984910260)
shows a new worker running with failed hooks. On
[chichibu](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7987105387)
a checkout move and reversal with unchanged versions and hook declarations
left running sessions unguarded. [Re-approval](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7987621740)
restored them. Treat any plugin content change, including restoring old
content, as a deploy. The Stage 2 freeze and file-only preflight apply
(`docs/hook_removal_stage2_runbook.md:57-74`,
`docs/hook_removal_stage2_runbook.md:684-705`).

1. From an independent operator terminal freeze starts, automatic updates
   and tool submissions across all fleets on the host. Inventory profiles,
   running sessions, retained generations, marketplace sources, hooks and
   dispatcher targets before any move or launcher call. Even check-only can
   publish. Drain to prompts, record a harmless allow and a guard-specific
   deny in each session under operator control, then quiesce or stop it.
   Missing owner, unlisted session or failed probe blocks the move.
2. Back up settings, copies and the release pointer persistently. Stage
   immutable artifacts outside all plugin sources and caches under one
   owner-only host root `$HOME/.local/libexec/claude-harness/guard`. Require
   all participating profiles to share this root. Prebuild an all-shell
   directory and one directory per approved step, with one executable leaf
   per CLI. Initially `current` links to all-shell. Each step changes just
   one leaf relative to the preceding step. Use same-directory atomic
   symlink replacement under a single operator. Keep old targets intact.
   Verify that the installed leaves bind immutable absolute paths for the
   binary and helpers. A call must never resolve `current` twice.
3. In the **future installer**, render only the managed slot in each
   participating CLI's own installation artifact as a direct invocation of
   `$HOME/.local/libexec/claude-harness/guard/current/<cli>`. Substitute a
   literal CLI name at install time. Use the Claude sync output, a dedicated
   versioned Codex marketplace build, the Grok/Kimi renderer or a separately
   staged agy conversion as appropriate. Never stamp a shared fallback as
   Codex. Preserve each host's real environment, including native
   `PLUGIN_ROOT`, Kimi/Grok stamps and agy detection. Reject conflicting
   identity signals with that installed CLI's deny. The shell leaf enters
   the fixed Bash guard at G with its own pinned helpers. The Go leaf
   starts the independent supervisor in section 6. Neither follows the
   live checkout for this decision. Leave the source guard callable.
4. Compare complete before/after registrations including order, arguments,
   matcher, timeout and personal entries. Migrate only an exact owned old
   entry. Stop on ambiguity, drift, a duplicate or a converter that cannot
   retain the invocation. Claude sync preserves nonidentical entries
   (`scripts/sync_hooks_to_live.py:270-288`). Match the drift checks to the
   rendered artifacts. Refresh shell-only routes too. Verify G in Claude's
   fallback, the Kimi and Grok targets and agy's reinstalled copies. Check
   other hooks with the dispatcher present and absent. Publish a fresh
   Codex generation through the approved procedure. Never patch its cache
   in place (`docs/codex_plugins.md:99-114`).
5. Verify source and installed hashes before trust. For **every** inventoried
   Codex session and a fresh one per profile, inspect `/hooks`, re-approve
   reviewed content as required, restart stale sessions, then prove a benign
   call runs and an inert guard control is denied by PreToolUse before any
   side effect. Verify the active generation, one guard invocation and the
   expected state of every other hook. Repeat both controls in each other
   installed CLI. A model refusal, an enabled count or a new-session pass
   alone proves nothing about a retained session. Isolate failures until
   re-approved and re-tested or stopped. Keep starts gated until reconciled.
6. With shell proven, arm rollback, drain calls and switch `current` to the
   next approved directory. Leave the checkout, plugins, settings and cache
   untouched. Rehearse both directions with starts and work still frozen.
   Repeat the session controls after **each** move and confirm the actual
   engine. If a client resolves the leaf only at startup, loses trust or
   cannot follow a rollback, keep it on shell. Release work only after all
   probes pass. Observe each step under section 8 before advancing.

## 6. Binary faults must produce a real deny

The existing executable has a 3 s deadline, a silent allow in hook mode
and a separate `explain` result. A missing or unstartable program cannot
run its own watchdog. A host kill at 5 s can let a tool run
(`prototypes/hook_runner/cmd/harness-check/main.go:22-28`,
`prototypes/hook_runner/cmd/harness-check/main.go:56-97`,
`plugins/harness-core/hooks/bash_command_guard.sh:13-24`).
Apply the hazards in `docs/designs/harness_lightening_stage7b.md:133-152`
as acceptance tests for the following proposed boundary.

- Make the Go leaf a **separately installed, non-Go supervisor** with a
  fixed CLI identity and two literal failure responses. It needs no Go,
  jq, PATH lookup, config read or payload parse to choose a failure response.
  Its only decision child is the pinned native `harness-check explain`.
  No retry in shell on a Go fault. Check the expected OS, machine type
  and SHA-256 at install and before exec against the immutable release.
  Reject an emulatable foreign binary too. Test failures after activation.
- Start one monotonic 3 s budget on entry, including stdin, child setup,
  executable verification, execution and validation. Put blocking file and
  exec work in the child. Require a measured end-to-end answer within 4 s,
  leaving at least 1 s before the 5 s hook kill. Test under host load.
  A stalled input or verifier must take the same denial path.
- Read bounded raw bytes (4 MiB plus an overflow byte, as in
  `plugins/harness-core/hooks/lib.sh:153-165` and
  `prototypes/hook_runner/guard/input.go:15-16`). Use private pipes,
  concurrent bounded reads/writes and no shell substitution. Keep the
  parent alive on SIGPIPE. An early close, incomplete input, overflow or
  unexpected child stderr fails. Never give the child host output FDs.
  On expiry kill only the still-owned, unreaped direct child. Require a
  child that never spawns, bounded cleanup and no deferred PGID signal.
  Never wait past the response budget to reap.
- Require normal child exit **0**, EOF and exactly one complete UTF-8 JSON
  result plus LF. Cap the reply at 1 MiB and test that all valid fixtures
  fit. Reject duplicate keys, extra bytes, invalid escapes, wrong CLI shape,
  unexpected IDs or inconsistent kind, exit and output. Only a complete
  `allow` frame with empty verdict streams
  permits silent success. Validate inner deny/refuse bytes and preserve
  normal verdicts including diagnostic LFs. An inner ordinary refusal may
  use exit 2 outside agy. An outer exit 2, crash, `refuse.internal` or
  `refuse.timeout` always triggers the fixed denial. Use the existing
  checks as a starting point and verify exact bytes before enabling
  (`prototypes/hook_runner/harness/evidence.py:24-37`,
  `prototypes/hook_runner/harness/evidence.py:94-107`,
  `prototypes/hook_runner/guard/catalog.go:118-120`).
- The parent alone emits a single final response. On fault, discard child
  bytes, write one of the following objects plus LF to stdout, leave stderr
  empty and **exit 0**. Never append a second object.

| Installed CLI | Required fault response |
|---|---|
| Claude, Codex, Kimi | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"Bash guard unavailable."}}` |
| Grok, agy | `{"decision":"deny","reason":"Bash guard unavailable."}` |

The protocols come from `plugins/harness-core/hooks/lib.sh:10-26` and
`plugins/harness-core/hooks/lib.sh:278-325`. **agy exit 2 allows**.
The host must actually start the approved supervisor and read its answer.
An absent registration, a killed supervisor or an unresponsive host is
outside the child guarantee. Treat any such observation as a failed control,
stop submissions, restore shell and re-prove guard coverage.

### Mandatory fault matrix

Exercise every row through **each of the five CLI bindings** on both
native platforms, including bindings still on shell in production. Use
isolated profiles and deliberately damaged disposable copies. No skips.

| Injection after a healthy control | macOS arm64 | Linux amd64 |
|---|---|---|
| Remove the Go executable, also test permission denied | 5 deny | 5 deny |
| Replace with a foreign machine type, even where translation is available | 5 deny | 5 deny |
| Abort, signal-kill or exit 2, including after partial output | 5 deny | 5 deny |
| Stall before reading, during work or after writing without exiting | 5 deny | 5 deny |

Require at least **40** CLI × fault × OS results. For every variant record
the exact response, elapsed time and exit in a synthetic test, then prove
in the client that a normally allowed harmless marker action did not run
and the guard supplied the reason. Require a healthy allow before and after,
a normal rule deny, no orphan and no sensitive output. Repeat agy with and
without its marker. Also inject empty exit 0, multiple JSON objects, NUL,
trailing bytes, full pipes and a reused PID. A CLI timeout, model refusal
or another guard's deny fails the test.

## 7. One-command rollback per host

Before enabling any Go leaf, verify `current` and a pre-armed `to-shell`
are sibling symlinks on one local filesystem. The latter targets the
complete, tested all-shell directory at G. Verify ownership, hashes,
permissions, helpers and available space. Keep the prior target and a
persistent backup. Serialize promotion and recovery from an independent
operator terminal. In an incident halt promotion and new tool submissions.
Run **one** command on the affected host, even if Go is missing.

**yoichi**

```sh
/bin/mv -fh "$HOME/.local/libexec/claude-harness/guard/to-shell" "$HOME/.local/libexec/claude-harness/guard/current"
```

**chichibu**

```sh
/bin/mv -Tf "$HOME/.local/libexec/claude-harness/guard/to-shell" "$HOME/.local/libexec/claude-harness/guard/current"
```

Both replace the link itself. The next lookup for every managed CLI goes
straight to shell without Go or its supervisor. Drain already started
calls under the deadline. Verify the link, release hashes, actual shell
execution, allow and guard-specific deny per CLI and retained session.
No reinstall or checkout move. The command consumes the prepared link.
If it fails or a probe fails, keep the host quiesced, follow #528 for any
lost approvals and repeat verification. Re-arm before any later promotion.

**Dry measurement, 2026-12-23.** In a private scratch HOME each swap
replaced a link to an empty candidate directory with one to a copy of the
six files at `e23d01d` (identical to this base). A monotonic timer started
before `/bin/mv`. After checking the link, the test invoked the restored
guard sequentially in five CLI envelopes, rotating the first. It passed a
synthetic rule fixture as data only
(`plugins/harness-core/tests/test_systemctl_status_guard.py:23-26`).
Twenty swaps per OS after one warmup. Each cell is median / nearest-rank
p95 / max in ms, cumulative from command start.

| Environment | Move completed | First validated deny | All five denies | Verified |
|---|---:|---:|---:|---:|
| yoichi macOS arm64 | 4.5 / 8.8 / 13.7 | 175 / 225 / 227 | 828 / 920 / 975 | 100/100 |
| yoichi Colima Linux arm64 | 2.2 / 4.1 / 11.2 | 111 / 298 / 307 | 644 / 872 / 1,251 | 100/100 |

This measures the switch primitive and direct shell probes only. Before
production repeat 20 times with the real release, Go in flight and broken,
under representative load on both actual hosts. Measure through every
installed client, including a retained Codex session. Require 20/20
successful switches, max move below 1 s, a first shell denial within 5 s
of starting recovery and each new hook response within 4 s. Record worst
move / first shell denial / all-client confirmation in ms
for yoichi `{YOICHI_ROLLBACK_MS}` and chichibu `{CHICHIBU_ROLLBACK_MS}`.
Include the interval to quiesce and revalidate all sessions separately.

## 8. Evidence after each switch and shell lifetime

- On **each host and CLI** take a shell baseline, repeat immediately after
  switching, after 24 h and after 14 days. Record G, executable hashes,
  actual routes, CLI versions, load and time window. Run the same fixed
  controls, including guard, branch policy, backup and scrubber fixtures.
  Use a fixed list of client requests as the independent control denominator.
  Require a real tool attempt, one guard start and one completed verdict per
  expected request. Count production traffic separately by engine. Report
  allow, deny, refuse, binary failures by class, killed/timed out, missing,
  duplicate and approval errors. Keep counts, timing and hashes only.
  Never infer success from a silent hook or compare unrelated traffic mixes.
- Report native guard latency by engine and CLI with the count, p50, p95
  and p99. Flag fewer than 100 observations as insufficient for a p99
  comparison. Separately measure whole-event wait, summed hook wall and
  CPU time, hook count, shim calls and Linux PID count. Use one warmup and
  at least nine alternated A (shell) and B (Go) pairs at comparable load
  in scratch with real rendered commands. Report invalid pairs, B − A median,
  IQR and range. Use the Stage 0 method
  (`docs/designs/harness_lightening_stage0_results.md:62-82`).
  `scripts/measure_hook_cost.py:9-23` models Claude and restricts command
  shapes. Extend its fixtures for the new entry and measure other CLIs
  natively. Never enable unrestricted commands on live settings.
- Roll back immediately on a missed or duplicate guard, a lost approval,
  wrong protocol, lost deny, binary failure, missed deadline or missing
  control evidence. Pause on ambiguous coverage or a performance regression.
  Advance one cell only after 24 clean hours and a measured guard improvement
  (paired median below zero by more than the IQR) with no material regression
  in event wait or CPU (a median increase greater than the IQR). Repeat
  under comparable load if inconclusive. Record yoichi and chichibu
  results separately, including `{CHICHIBU_GUARD_P95_MS}`
  and `{CHICHIBU_PAIRED_WAIT_DELTA_MS}`.
- Keep the working shell guard, dependencies and prepared rollback available
  on both hosts for **at least 14 clean days after the last switch**, resetting
  the clock after a rollback or guard change. Keep them indefinitely while
  any CLI, old session or fallback needs shell. Removal requires separate
  owner approval, review and a tested recovery path.
