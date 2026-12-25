> **Replaced (2026-12-24)** by the dispatcher switch in [#788](https://github.com/hrmtz/claude-harness/pull/788) after the chichibu replay of record ([#784](https://github.com/hrmtz/claude-harness/issues/784)). Kept for its evidence and failure analysis; the steps below are not the current procedure.

# Stage 7b cutover of the Bash command guard

**Hold production on shell.** Run the replay of record once the guard
changes in section 4 have landed. Step 0 installs an all-shell release.
Only then may the owner enable Go for one existing PreToolUse entry,
starting with Claude on yoichi. No live shadow, extra hook or automatic
promotion. This design authorizes no host change. Current-behavior references use
[origin/dev at c66de05](https://github.com/hrmtz/claude-harness/tree/c66de051d07737845559ebc351d488030f104833).
Section 4 distinguishes merged changes from the remaining work for G.
Paths, deadlines and thresholds below are proposed release requirements.

**Release number (owner decision, 2026-12-24):** the release that puts the
Go guard into use is tagged `v2.0.0`. No earlier release may use that
number. The cutover itself and the merge into main still need the owner's
explicit go. Before `v2.0.0` is tagged, a document audit against the code
(`docs/DOC_AUDIT_RUNBOOK.md`), run by an agent that wrote none of the
audited code, must be finished and merged. docs-real lists the places that
change on cutover day.

## 1. Blocking criteria before round 1

Three Claude reviewers and one Codex reviewer judge the same head. Any of
the following blocks approval, including an unspecified way to detect it.

- A missing, doubled, misrouted or unapproved guard, a lost shell fallback
  on an untouched route, or any unrelated change to user hooks or matchers.
- Promotion with a missing denominator, unsupported coverage claim, wrong
  guard commit, failed control, unexplained difference or lost deny.
  Raw log data leaving its host also blocks.
- A binary, registration path or supervisor fault can allow, return the
  wrong protocol, leak partial output or run into the host timeout. Require
  every matrix row on both OSes, including agy without its environment
  marker and Grok invoking the Claude compatibility entry.
- A deploy can leave even one Codex session working unguarded.
- Returning from Go to shell needs the failed component, a checkout move
  or more than one switch. The separate install undo, recovery times, host
  metrics and shell lifetime must also be specified.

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
`plugins/harness-core/hooks/hooks.json:218-236`,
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
| Claude Code | The plugin union goes to `~/.claude/settings.json`. Sync expands the fallback to `~/.claude/hooks/` and copies the helpers. Verify the live command and fallback. `scripts/sync_hooks_to_live.py:28-30`, `scripts/sync_hooks_to_live.py:232-234`, `scripts/sync_hooks_to_live.py:348-372`, `scripts/sync_hooks_to_live.py:431-493` |
| Codex | Native core `hooks/hooks.json` from the selected plugin generation. Shell and unified exec match Bash. Check the feature, actual source, cache, enabled position and trust. `docs/codex_plugins.md:23-31`, `docs/codex_plugins.md:56-68`, `docs/codex_hooks.md:68-71`, `docs/hook_removal_stage2_runbook.md:706-712` |
| Grok | Native `~/.grok/hooks/harness.json`. Overlay selects the script after Sanada. Installer groups by event and matcher, stamps Grok and runs Bash on the repo path. Check `run_terminal_command` and `monitor` in the real client and disable duplicate Claude compatibility wiring. `plugins/cross_cli_hooks.json:6-13`, `install-grok-hooks.sh:12-20`, `install-grok-hooks.sh:80-100`, `install-grok-hooks.sh:123-128`, `scripts/lib/cross_cli_externals.py:74-96` |
| Kimi | Managed `[[hooks]]` block in `$KIMI_CODE_HOME/config.toml` (default `~/.kimi-code`). The renderer stamps Kimi and calls Bash directly. Check the effective profile and any legacy interception. `plugins/cross_cli_hooks.json:30-36`, `install-kimi-hooks.sh:31-34`, `install-kimi-hooks.sh:65-85`, `install-kimi-hooks.sh:109-121`, `scripts/lib/render_kimi_hooks.py:51-72`, `scripts/lib/cross_cli_externals.py:74-96` |
| agy | Plugin conversion installs copies of core and rails. Check the converted `run_command` registration in a new conversation. File drift alone skips the converted manifest. `plugins/cross_cli_hooks.json:3-5`, `docs/agy_hooks.md:3-18`, `docs/agy_hooks.md:48-60`, `scripts/check_agy_plugin_drift.py:23-32` |

### Proposed order by host

| Host | Step 0 | Claude | Codex | Grok | Kimi | agy |
|---|---|---|---|---|---|---|
| yoichi · macOS arm64 | all installed slots → shell@G | 1 | 2 | 3 | shell | shell |
| chichibu · Linux amd64 | all installed slots → shell@G | 4 | 5 | 6 | shell | shell |

Step 0 is a guard change on **each** installed CLI. Run it on one host at
a time, yoichi first. Prove and hold all-shell for 24 clean hours on that
host before its first numbered promotion. Step 0 has its own undo in
section 5. Leave absent CLIs absent.

Numbers give the order of eligible promotions. Each requires a complete
local run with **at least one retained real launch** for that CLI in each
required lane. **yoichi requires YL + YD. chichibu requires CH + CN**
unless the section 4 userland match is recorded, in which case CH suffices
on chichibu. Apply all gates in sections 4–8 and require the same CLI to
pass on yoichi before chichibu. One call is the nonempty floor, never a
statistical claim.
Keep zero-replay cells on shell. Kimi and agy remain on shell on both hosts
until a separate decision with positive real coverage and the same gates.

Monitor is a separate coverage obligation. The extractor names Bash and
CLI shell equivalents, and the reconstruction uses those envelopes
(`prototypes/hook_runner/harness/session_logs.py:333-383`,
`prototypes/hook_runner/harness/gen_inputs.py:43-63`). Claude can deliver
Monitor as Bash. Grok also has literal `monitor`. Before switching the slot,
extend the #525 parity tests to both engines and actual dispatch for each
supported spelling, including command-free and malformed inputs
(`plugins/harness-core/tests/test_monitor_shell_guard.py:2-16`,
`plugins/harness-core/tests/test_monitor_shell_guard.py:64-86`,
`plugins/harness-core/tests/test_monitor_shell_guard.py:135-153`).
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

### yoichi, before #495, #541 and #543

Full P=4 run, Linux arm64 in Colima. Runner `cfeddb81ce307a1e69720704d9e8b4af0a57a064`,
frozen dev `9c667d8bb747df0d8e551b6a17790c74d65a4e79`.
SHA-256 of `SHA256SUMS` is
`1041f204ede119c9c99aab089f8abd54dc0aab3968a8c4d4665b0dc6371bb762`.
The six source blobs at that frozen dev, run-6 dev and the original PR base
[025188b](https://github.com/hrmtz/claude-harness/tree/025188b4fc819915ae29ccbe5676e46fa5198ab4)
match (`prototypes/hook_runner/harness/sandbox.py:16-17`,
`prototypes/hook_runner/harness/sandbox.py:44-53`). At `c66de05`, #577
changed one of those six, `hooks/lib.sh`, for PostToolUseFailure
(`plugins/harness-core/hooks/lib.sh:339-347`,
`plugins/harness-core/hooks/lib.sh:380-386`). Recheck all six at G.

| CLI | Found | Excluded | Replayed = equal | Allow | Deny | Refuse | Unobserved hook rows |
|---|---:|---:|---:|---:|---:|---:|---:|
| Claude | 8,083 | 2,489 | 5,594 | 5,432 | 81 | 81 | 4 |
| Codex | 7,294 | 80 | 7,214 | 7,187 | 26 | 1 | 0 |
| Grok | 9 | 0 | 9 | 9 | 0 | 0 | 0 |
| Kimi | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| agy | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| **Total** | **15,386** | **2,569** | **12,817** | **12,628** | **107** | **82** | **4** |

**7b real calls only — 12,817/12,817 equal**, zero unexplained
differences, timeouts or kills.
Kimi and agy have no real-call evidence. Grok has no observed deny.
All five controls passed in each of four shards.

The separate 7a corpus yielded **3,619 = 3,284 equal + 335 exact pins**,
zero excluded comparisons and zero unexplained. It includes 303 paired
fault injections. The synthetic Go table has **31 timeouts** (Claude 3,
Codex 4, Grok 3, Kimi 4, agy 6, raw 11). The synthetic old table has 60
timeouts and two kills. Count these only under the reviewed fault cases,
never as successful blocks. Of the pins, 240 are shell block → Go allow
when a dependency is replaced by a stand-in that Go does not use. Each requires a
matching injected-fault twin that still blocks. A pin is a reviewed byte
difference, never evidence that a production fault may allow. Only the
exact `cd-error-text` and `bash-nul-warning` diagnostics are eligible for
real replay, with unchanged exit, stdout and decision. Since #753,
`bash-nul-warning` also covers a refusal on both sides whose old stderr is
the pinned warning line followed byte for byte by the new stderr
(`prototypes/hook_runner/harness/replay_worker.py`, `nul_refusal`)
(`prototypes/hook_runner/harness/summarize.py:193-219`,
`prototypes/hook_runner/harness/verify_outputs.py:48-55`,
`prototypes/hook_runner/harness/verify_outputs.py:79-82`,
`prototypes/hook_runner/harness/verify_outputs.py:151-157`).

### chichibu run 6, before #495, #541 and #543

Kit v3 pins both heads to `b309b636e5e994504c7171e40ef66dad3e1a1c06`.
**Baseline only.** Its runner differs from yoichi's `cfeddb8`. A Git
comparison shows equal extractor and verifier blobs for these two runs but
different timeout handling and journal recovery
(`prototypes/hook_runner/harness/replay.py:106-116`,
`prototypes/hook_runner/harness/replay_checkpoint.py:46-55`).
Do not pool or compare denominators across hosts based on the six guard
hashes. Changes in extraction or verification can change eligibility even
with identical guards. Fill from the final verified report only.

| CLI | Found | Excluded | Replayed | Unobserved hook rows |
|---|---|---|---|---|
| Claude | {CHICHIBU_FOUND_CLAUDE} | {CHICHIBU_EXCLUDED_CLAUDE} | {CHICHIBU_REPLAYED_CLAUDE} | {CHICHIBU_UNOBSERVED_HOOK_CLAUDE} |
| Codex | {CHICHIBU_FOUND_CODEX} | {CHICHIBU_EXCLUDED_CODEX} | {CHICHIBU_REPLAYED_CODEX} | {CHICHIBU_UNOBSERVED_HOOK_CODEX} |
| Grok | {CHICHIBU_FOUND_GROK} | {CHICHIBU_EXCLUDED_GROK} | {CHICHIBU_REPLAYED_GROK} | {CHICHIBU_UNOBSERVED_HOOK_GROK} |
| Kimi | {CHICHIBU_FOUND_KIMI} | {CHICHIBU_EXCLUDED_KIMI} | {CHICHIBU_REPLAYED_KIMI} | {CHICHIBU_UNOBSERVED_HOOK_KIMI} |
| agy | {CHICHIBU_FOUND_AGY} | {CHICHIBU_EXCLUDED_AGY} | {CHICHIBU_REPLAYED_AGY} | {CHICHIBU_UNOBSERVED_HOOK_AGY} |

| CLI | Allow | Deny | Refuse | Blocked unresolved | Unrecognized candidates | No-ID other |
|---|---|---|---|---|---|---|
| Claude | {CHICHIBU_ALLOW_CLAUDE} | {CHICHIBU_DENY_CLAUDE} | {CHICHIBU_REFUSE_CLAUDE} | {CHICHIBU_BLOCKED_UNRESOLVED_CLAUDE} | {CHICHIBU_CANDIDATES_CLAUDE} | {CHICHIBU_NO_ID_OTHER_CLAUDE} |
| Codex | {CHICHIBU_ALLOW_CODEX} | {CHICHIBU_DENY_CODEX} | {CHICHIBU_REFUSE_CODEX} | {CHICHIBU_BLOCKED_UNRESOLVED_CODEX} | {CHICHIBU_CANDIDATES_CODEX} | {CHICHIBU_NO_ID_OTHER_CODEX} |
| Grok | {CHICHIBU_ALLOW_GROK} | {CHICHIBU_DENY_GROK} | {CHICHIBU_REFUSE_GROK} | {CHICHIBU_BLOCKED_UNRESOLVED_GROK} | {CHICHIBU_CANDIDATES_GROK} | {CHICHIBU_NO_ID_OTHER_GROK} |
| Kimi | {CHICHIBU_ALLOW_KIMI} | {CHICHIBU_DENY_KIMI} | {CHICHIBU_REFUSE_KIMI} | {CHICHIBU_BLOCKED_UNRESOLVED_KIMI} | {CHICHIBU_CANDIDATES_KIMI} | {CHICHIBU_NO_ID_OTHER_KIMI} |
| agy | {CHICHIBU_ALLOW_AGY} | {CHICHIBU_DENY_AGY} | {CHICHIBU_REFUSE_AGY} | {CHICHIBU_BLOCKED_UNRESOLVED_AGY} | {CHICHIBU_CANDIDATES_AGY} | {CHICHIBU_NO_ID_OTHER_AGY} |

Use the exclusion, warning and pin breakdown in section 4 with prefix
`C6` for this baseline, including Codex explicit blocks {C6_CX_EXPLICIT}
and recovered {C6_CX_RECOVERED}. It cannot qualify any cell for promotion.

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
  wrappers may contain zero or more operations. The **Codex claim covers
  logged launches only** (including individually reconstructed blocks).
  Wrapper interiors supply no additional denominator. Every `write_stdin`
  is outside it. Use 7a for Codex and Grok deny coverage (378 and 375
  synthetic comparisons here). Their 7b counts give no population-wide
  deny assurance (`prototypes/hook_runner/README.md:55-78`).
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

### Two checks on the yoichi baseline

- **Codex 26 denies = 25 recovered + 1 completed launch.** Joining on the
  recovered-ID set and checking 124/124 original snapshot prefixes found one
  completed `CommandExecution` denied by both guards under `P01`. The single
  event on 2026-12-23 JST postdates the rule in
  [26df710](https://github.com/hrmtz/claude-harness/commit/26df710662c6419d25731976202c1fb1f9502482)
  (2026-04-28) and falls outside the reported yoichi #528 interval. The
  installed version, hook state and exact live input at execution are
  unknown. Do not infer a cause or a prevented execution
  (`plugins/harness-core/hooks/bash_command_guard.sh:1358-1361`,
  `prototypes/hook_runner/guard/catalog.go:48-51`,
  `prototypes/hook_runner/harness/verify_outputs.py:126-130`).
- **Claude is on hold.** A structural check of 65/65 prefixes split 6,262
  warnings into 3,996 Bash records with yielded IDs, 200 with non-shell
  IDs, 808 system, 710 attachment, 200 assistant, 12 request-copy, 12 user,
  193 tool-list and 131 other rows. All four unobserved tool hooks were
  PostToolUse, with four distinct IDs. Shape and ID overlap alone cannot
  clear these warnings. The classification gate below must pass at G.

## 4. Replay of record at the reviewed guard commit

The **replay of record** is the full yoichi and chichibu comparison at
the same guard commit `G = {CUTOVER_GUARD_COMMIT_40_HEX}`. On replay day,
record the `dev` tip and inspect its complete history. G is the first
reviewed `dev` commit containing all qualifying commits through that tip,
all listed PR merges and any approved reconciliation. Each must be G
itself or an ancestor of G. A separate reconciliation commit can qualify.

The qualifying set is every commit returned by `git log --format=%H G -- <paths>`
from the repository root. Use the same query at the recorded `dev` tip
to check that G omits no qualifying commit. Include direct commits and
branch history. Use all of these paths together.

- `plugins/harness-core/hooks/bash_command_guard.sh`
- `plugins/harness-core/hooks/lib.sh`
- `plugins/harness-core/hooks/credential_patterns.sh`
- `plugins/harness-core/hooks/credential_file_read_guard.sh`
- `plugins/harness-core/hooks/guard_heredocs.py`
- `prototypes/hook_runner/guard/`
- `prototypes/hook_runner/cmd/`
- `prototypes/hook_runner/gen_catalog.sh`

Require the run-6 baseline `b309b63` to be an ancestor of G. Each
qualifying commit unreachable from that baseline must belong to a listed,
reviewed PR merge or to the approved reconciliation. For a PR merge `M`,
verify that the commit is in `M^1..M`. An earlier direct push already in
the first parent's history cannot inherit that PR's approval.
**Block G if any such post-baseline commit lacks attribution or approval.**

Reviewed means an approving PR review covering the merged revision or
the owner's recorded approval of the exact change. Apply this standard
to G, each listed merge and any reconciliation.

Store the full qualifying commit list at G and its SHA-256 in the release
manifest. Hash the list in bytewise sorted order, one full lowercase
commit ID per line with an LF after each ID. Record the baseline, replay-day
tip, G, each post-baseline commit's attribution and the approval references.

Verify approval for each PR in both lists. Wait for the remaining fixes
and their Go mirror changes to land before selecting G. Add one line per
additional qualifying PR and recheck the history.

**Attribution for changes already merged into `dev`**

- [#577](https://github.com/hrmtz/claude-harness/pull/577) introduced `6901d3a` in `plugins/harness-core/hooks/lib.sh` via merge `c66de05`.
- [#576](https://github.com/hrmtz/claude-harness/pull/576) (#541, merge `70faedc`) covers Codex shell launches.
- [#602](https://github.com/hrmtz/claude-harness/pull/602) (#543, merge `3b13f61`) covers agy shells reading commands from task input.
- [#623](https://github.com/hrmtz/claude-harness/pull/623) (#609, merge `fcf941e`) updated `plugins/harness-core/hooks/lib.sh` and `prototypes/hook_runner/guard/catalog.json`.

**Known PRs still required for G, in merge order**

1. [#664](https://github.com/hrmtz/claude-harness/pull/664) (#661)
   changes how `lib.sh` handles large inputs.
2. [#565](https://github.com/hrmtz/claude-harness/pull/565) (#495)
   fixes agy watchdog refusals in the shell guard and Go mirror. Regenerate
   `prototypes/hook_runner/guard/catalog.json` in #565 on top of #664.

At G, require a fresh `go test ./...` in `prototypes/hook_runner` to pass
with GNU grep. For this check, point `HC_ERE_LINES` at a file containing
the raw Bash payloads from `plugins/harness-core/tests/fp_corpus/corpus.jsonl`
at G in file order. Extract them with `jq -r 'select(.type == "bash") | .payload'`
as in [#594](https://github.com/hrmtz/claude-harness/pull/594). The full
7a container run still uses its generated `/work/ere_lines.txt`
(`prototypes/hook_runner/harness/in_container.sh:32-39`).
Verify each behavior below at G, then record the 40-digit ID.
On both hosts and in every lane set **`PR_HEAD = DEV_HEAD = G`** for the
runner and frozen tree. Exclude topic heads, moving branches, run 6 at
`b309b63` and any intermediate run missing a required merge or reconciliation.

Bind the later installer, supervisor and wiring by their own reviewed
release ID `{CUTOVER_PACKAGE_SHA256}` to that exact G. Their hashes are
additional gates. Any change to the guard, mirror, catalog, runner or test
plan requires a newly approved G and full replays on both hosts.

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
  guard-orch's `fix/541-codex-write-stdin` shell check, Go mirror and
  catalog together. Test with and without top-level `turn_id`, including
  the real client shape. Preserve the distinction in the reconstructed
  inputs (`prototypes/hook_runner/harness/replay_worker.py:46-53`).
  Verify that a Codex `exec_command` starting an
  interactive shell reading stdin is refused **on launch** and creates no
  writable session. Check an ordinary non-interactive command still works,
  including through the real native Codex hook with its plugin environment.
  The extractor covers shell launches and does not replay `write_stdin` as
  a shell call (`prototypes/hook_runner/harness/session_logs.py:341-361`).
  Make no claim that later input is intercepted.
- [#543](https://github.com/hrmtz/claude-harness/issues/543). For agy
  `toolCall.name == "run_command"`, verify on both engines that a shell
  from [#602's shell list at 6be4b77](https://github.com/hrmtz/claude-harness/blob/6be4b773af8e18e0acd7a7e9cc8700fbc97c3e6e/plugins/harness-core/hooks/bash_command_guard.sh#L235-L236)
  reading commands from task input is denied **at launch**. Require exit 0
  with agy's `decision` set to `deny` and byte-identical `reason` values
  from the shell guard and Go mirror.
  Check that a benign one-shot command, a script file and an ordinary
  data reader still run. Confirm an unrelated agy tool and a non-agy
  lookalike without the agy signal are unaffected. For the lookalike,
  omit both `ANTIGRAVITY_CONVERSATION_ID` and the agy payload shape.
  This checks launch only.
  It makes no claim about later `manage_task` input (`Action=send_input`)
  or `send_command_input`. See the [agy contract at 6be4b77](https://github.com/hrmtz/claude-harness/blob/6be4b773af8e18e0acd7a7e9cc8700fbc97c3e6e/docs/agy_hooks.md#L76-L91)
  and [shared controls](https://github.com/hrmtz/claude-harness/blob/6be4b773af8e18e0acd7a7e9cc8700fbc97c3e6e/prototypes/hook_runner/guard/guard_test.go#L107-L151).

### Required evidence for G

1. Build fresh kits at G. Match the six sources, catalog, fixture, source
   tree, image and binary hashes to the manifest. Pin the native binaries
   separately. On **each** lane below run shell@G vs Go@G over the entire
   7a corpus and **all** retained 7b calls. Use a fresh local snapshot per
   host, identical verified prefixes across that host's lanes. No sampling,
   input collapsing, old journal or count-only/partial success.
2. Require all five controls per shard (stdout, stderr, exit, drop and
   duplicate), exit 0, the full tables below, `verify_outputs.py` with an
   independently recorded `--sha256` and local `prove_candidates.py` against
   those prefixes. Publish only counts and hashes. Failure or an incomplete
   prefix blocks the lane (`prototypes/hook_runner/REPLAY_CHICHIBU.md:14-30`,
   `prototypes/hook_runner/REPLAY_CHICHIBU.md:38-47`,
   `prototypes/hook_runner/README.md:197-207`,
   `prototypes/hook_runner/README.md:240-257`).
3. Require a separate packaged-path comparison against **both** direct
   `bash-guard` and shell using the same inputs. The supervisor's `explain`
   path must preserve normal exit and raw bytes, including diagnostics and
   trailing LFs. Allow only the reviewed shell/Go pins below. Require the
   section 6 fault denials separately. Test file-present fixtures and
   boundary sizes. No native release on a direct-binary pass alone.

| Lane | Required platform and execution | Independent report digest |
|---|---|---|
| YL | yoichi Colima Linux arm64 | {YOICHI_G_REPORT_SHA256} |
| YD-F | yoichi native Darwin arm64, the hook PATH of a Formation-started Claude | {YOICHI_DARWIN_F_G_REPORT_SHA256} |
| YD-L | yoichi native Darwin arm64, the hook PATH of a login-shell-started Claude | {YOICHI_DARWIN_L_G_REPORT_SHA256} |
| CH | chichibu Linux amd64, local container | {CHICHIBU_G_REPORT_SHA256} |
| CN | chichibu native Linux amd64 when userland differs or is unproved | {CHICHIBU_NATIVE_G_REPORT_SHA256} |

The existing build targets Linux (`prototypes/hook_runner/build.sh:13-20`).
YD is **mandatory**. Require an isolated, reviewed native execution adapter
using the runner, frozen plan and verifier at G, private empty HOME/cwd,
no network, the same binding scheme and the same fail-closed checks.
YD compares shell and Go on one host with the same paths, so it runs the
plan under one recorded root below HOME instead of the container paths
(`docs/designs/harness_lightening_stage7b_yd.md`). Record that root and the
plan hash. YD bindings and input hashes are therefore not comparable row by
row with YL. A path-dependent difference counts like any other difference;
there is no YD-only exclusion class. A hook PATH probe found two
different userlands (Formation-started and login-shell-started Claude), so
YD is **two** reports, YD-F and YD-L, each with its own digest; one digest
never fills both cells, and every YD column in the sheets below is
required for each. Without both complete native Darwin shell-vs-Go
reports keep macOS on shell. The probe covered Claude only: Codex, Grok,
Kimi and agy stay on shell on macOS until a probe of their own hook PATH
gives its own complete YD report. Reuse CH for
CN only with a recorded match of OS/arch, executable and library hashes,
Bash, jq, Python/modules, grep, sed, locale, PATH resolution and applicable
limits against the target host. Otherwise run CN separately or hold Linux.
A native launch smoke test cannot fill these cells.

### Held: #508 (Stage 3 one-pass grep)

Keep [#508](https://github.com/hrmtz/claude-harness/pull/508) out of G.
If the replay of record fails the YD comparison (native Darwin) and
yoichi stays on the shell guard, resume work on #508 and require its own
full replay on both hosts before merging it. If YD passes, close #508.
Kimi and agy have low traffic and stay on shell on both hosts either way.

### Constants to approve before running

The [#576 replay changes](https://github.com/hrmtz/claude-harness/pull/576)
at [f830b75](https://github.com/hrmtz/claude-harness/tree/f830b7523b400f964be35886856cd3020c7cbcb4)
add 84 launch fixtures and two #542 captures. Start with these explicit
expected values from that PR for the integrated plan review.

| 7a check | Expected at f830b75 | YL | YD | CH | CN |
|---|---:|---|---|---|---|
| Generated | 2,451 | {YL_GEN} | {YD_GEN} | {CH_GEN} | {CN_GEN} |
| Captured | 951 | {YL_CAPTURE} | {YD_CAPTURE} | {CH_CAPTURE} | {CN_CAPTURE} |
| Fault twins | 303 | {YL_TWINS} | {YD_TWINS} | {CH_TWINS} | {CN_TWINS} |
| Comparisons | 3,705 | {YL_COMP} | {YD_COMP} | {CH_COMP} | {CN_COMP} |
| Byte equal | 3,370 | {YL_EQUAL} | {YD_EQUAL} | {CH_EQUAL} | {CN_EQUAL} |
| Pinned differences | 335 | {YL_PINS} | {YD_PINS} | {CH_PINS} | {CN_PINS} |
| Block → allow | 240 | {YL_RELAX} | {YD_RELAX} | {CH_RELAX} | {CN_RELAX} |
| ERE candidates | 3,402 | {YL_ERE} | {YD_ERE} | {CH_ERE} | {CN_ERE} |
| Rule IDs | 70 | {YL_RULES} | {YD_RULES} | {CH_RULES} | {CN_RULES} |
| Comparison exclusions | 0 | {YL_EXCL} | {YD_EXCL} | {CH_EXCL} | {CN_EXCL} |
| Unexplained | 0 | {YL_UNEXPLAINED} | {YD_UNEXPLAINED} | {CH_UNEXPLAINED} | {CN_UNEXPLAINED} |
| Unexpected timeouts or kills | 0 | {YL_UNEXPECTED} | {YD_UNEXPECTED} | {CH_UNEXPECTED} | {CN_UNEXPECTED} |

The **7a numeric gate is aggregate per lane** across all five CLIs and
`raw`. Also require the verifier's per-CLI and `raw` checks on both sides,
including decisions summing to calls and zero unexplained per row
(`prototypes/hook_runner/harness/verify_outputs.py:51-59`). The 7b sheets
below gate each CLI separately. Reconcile **2,451 + 951 + 303 =
3,705 = 3,370 + 335** and match all approved values, including the pin
breakdown below. Accept a block → allow
only for `no-dependency` with its verified blocking twin. For intentional
timeouts and kills require the exact approved case IDs on each side.

See that head's [plan checks](https://github.com/hrmtz/claude-harness/blob/f830b7523b400f964be35886856cd3020c7cbcb4/prototypes/hook_runner/harness/summarize.py#L234-L236),
[verifier](https://github.com/hrmtz/claude-harness/blob/f830b7523b400f964be35886856cd3020c7cbcb4/prototypes/hook_runner/harness/verify_outputs.py#L48-L69)
and [rule count](https://github.com/hrmtz/claude-harness/blob/f830b7523b400f964be35886856cd3020c7cbcb4/prototypes/hook_runner/harness/verify_outputs.py#L134-L135).
The approved set must bind ID, old/new hashes, cause and any twin. This
draft re-pins the diagnostic line numbers for 27 `cd-error-text` cases.
Its `allowed_differences.json` SHA-256 is
`1fa21a2b51e91088a68e20e0178d5bf2072eb73b56a2132fec31f80f6bb17eee`.

| 7a pin reason | Expected | YL | YD | CH | CN |
|---|---:|---|---|---|---|
| no-dependency | 282 | {YL_DEP} | {YD_DEP} | {CH_DEP} | {CN_DEP} |
| cd-error-text | 27 | {YL_CD} | {YD_CD} | {CH_CD} | {CN_CD} |
| killed-body | 21 | {YL_BODY} | {YD_BODY} | {CH_BODY} | {CN_BODY} |
| agy-timeout-stderr | 3 | {YL_AGY_TIMEOUT} | {YD_AGY_TIMEOUT} | {CH_AGY_TIMEOUT} | {CN_AGY_TIMEOUT} |
| bash-nul-warning | 1 | {YL_NUL} | {YD_NUL} | {CH_NUL} | {CN_NUL} |
| killed-by-test | 1 | {YL_KILL} | {YD_KILL} | {CH_KILL} | {CN_KILL} |

**Integration check required.** The cited #576 draft omits changes
including #577's update to `hooks/lib.sh` and #565 at `5deaf84`. The latter's
[additional watchdog tests](https://github.com/hrmtz/claude-harness/blob/5deaf8479cecfb63a3080e333c5045f478a3407b/plugins/harness-core/tests/test_guard_scanner_failclosed.py#L347-L408)
are in a captured suite (`prototypes/hook_runner/harness/capture_tests.sh:16-19`).
Before either host runs, guard-orch must reconcile the **combined** plan,
pin file and verifier at G. The owner and reviewers must approve any
changed counts and an ID-by-ID cause for each change in the release record.
Until then the combined gate remains blocked. A changed count, stale pin,
unexplained difference or unreviewed adjustment blocks.
7b has no fixed sample size. Its constants are the equations and zero limits
below. No recalibration from observed failures.

### 7b gate sheets per host and CLI

Enter an integer in every cell from the bound report and local classification
record. Copy CH into CN only on the documented userland match. For the
historical run 6 repeat the CH sheet with prefix `C6`. Preserve zeros
explicitly. **agy eligible launches = 0** in every lane this round. Report
its measured replay count, including `0` where empty, even though the agy
decision relies on synthetic coverage. Kimi also remains on shell.
The agy promotion count is fixed independently of the replay totals.

| Eligible launches this round | YL | YD | CH | CN |
|---|---|---|---|---|
| agy | {YL_AGY_ELIGIBLE} = 0 | {YD_AGY_ELIGIBLE} = 0 | {CH_AGY_ELIGIBLE} = 0 | {CN_AGY_ELIGIBLE} = 0 |

| YL · yoichi · Linux arm64 | Claude | Codex | Grok | Kimi | agy |
|---|---|---|---|---|---|
| Found | {YL_CC_F} | {YL_CX_F} | {YL_GR_F} | {YL_KI_F} | {YL_AG_F} |
| Replayed | {YL_CC_R} | {YL_CX_R} | {YL_GR_R} | {YL_KI_R} | {YL_AG_R} |
| Allow | {YL_CC_A} | {YL_CX_A} | {YL_GR_A} | {YL_KI_A} | {YL_AG_A} |
| Deny | {YL_CC_D} | {YL_CX_D} | {YL_GR_D} | {YL_KI_D} | {YL_AG_D} |
| Refuse | {YL_CC_Q} | {YL_CX_Q} | {YL_GR_Q} | {YL_KI_Q} | {YL_AG_Q} |
| Duplicate | {YL_CC_DUP} | {YL_CX_DUP} | {YL_GR_DUP} | {YL_KI_DUP} | {YL_AG_DUP} |
| No command | {YL_CC_CMD} | {YL_CX_CMD} | {YL_GR_CMD} | {YL_KI_CMD} | {YL_AG_CMD} |
| No cwd | {YL_CC_CWD} | {YL_CX_CWD} | {YL_GR_CWD} | {YL_KI_CWD} | {YL_AG_CWD} |
| Unparseable | {YL_CC_BAD} | {YL_CX_BAD} | {YL_GR_BAD} | {YL_KI_BAD} | {YL_AG_BAD} |
| Parser item too large | {YL_CC_BIG} | {YL_CX_BIG} | {YL_GR_BIG} | {YL_KI_BIG} | {YL_AG_BIG} |
| Unknown record shape | {YL_CC_SHAPE} | {YL_CX_SHAPE} | {YL_GR_SHAPE} | {YL_KI_SHAPE} | {YL_AG_SHAPE} |
| Blocked unresolved | {YL_CC_BLOCK} | {YL_CX_BLOCK} | {YL_GR_BLOCK} | {YL_KI_BLOCK} | {YL_AG_BLOCK} |
| Explicit blocks | 0 | {YL_CX_EXPLICIT} | 0 | 0 | 0 |
| Recovered | 0 | {YL_CX_RECOVERED} | 0 | 0 | 0 |
| Unobserved hook | {YL_CC_UH} | {YL_CX_UH} | {YL_GR_UH} | {YL_KI_UH} | {YL_AG_UH} |
| Unrecognized candidate | {YL_CC_UC} | {YL_CX_UC} | {YL_GR_UC} | {YL_KI_UC} | {YL_AG_UC} |
| No-ID other | {YL_CC_NI} | {YL_CX_NI} | {YL_GR_NI} | {YL_KI_NI} | {YL_AG_NI} |
| Genuine missed call | {YL_CC_MISS} | {YL_CX_MISS} | {YL_GR_MISS} | {YL_KI_MISS} | {YL_AG_MISS} |
| Unclassified | {YL_CC_OPEN} | {YL_CX_OPEN} | {YL_GR_OPEN} | {YL_KI_OPEN} | {YL_AG_OPEN} |
| Unmatched shell ID | {YL_CC_ID} | {YL_CX_ID} | {YL_GR_ID} | {YL_KI_ID} | {YL_AG_ID} |
| Timeout | {YL_CC_T} | {YL_CX_T} | {YL_GR_T} | {YL_KI_T} | {YL_AG_T} |
| Killed | {YL_CC_K} | {YL_CX_K} | {YL_GR_K} | {YL_KI_K} | {YL_AG_K} |
| Unexplained | {YL_CC_U} | {YL_CX_U} | {YL_GR_U} | {YL_KI_U} | {YL_AG_U} |
| Byte equal | {YL_CC_EQ} | {YL_CX_EQ} | {YL_GR_EQ} | {YL_KI_EQ} | {YL_AG_EQ} |
| cd-error-text | {YL_CC_CD} | {YL_CX_CD} | {YL_GR_CD} | {YL_KI_CD} | {YL_AG_CD} |
| bash-nul-warning | {YL_CC_NUL} | {YL_CX_NUL} | {YL_GR_NUL} | {YL_KI_NUL} | {YL_AG_NUL} |

| YD · yoichi · native Darwin arm64 | Claude | Codex | Grok | Kimi | agy |
|---|---|---|---|---|---|
| Found | {YD_CC_F} | {YD_CX_F} | {YD_GR_F} | {YD_KI_F} | {YD_AG_F} |
| Replayed | {YD_CC_R} | {YD_CX_R} | {YD_GR_R} | {YD_KI_R} | {YD_AG_R} |
| Allow | {YD_CC_A} | {YD_CX_A} | {YD_GR_A} | {YD_KI_A} | {YD_AG_A} |
| Deny | {YD_CC_D} | {YD_CX_D} | {YD_GR_D} | {YD_KI_D} | {YD_AG_D} |
| Refuse | {YD_CC_Q} | {YD_CX_Q} | {YD_GR_Q} | {YD_KI_Q} | {YD_AG_Q} |
| Duplicate | {YD_CC_DUP} | {YD_CX_DUP} | {YD_GR_DUP} | {YD_KI_DUP} | {YD_AG_DUP} |
| No command | {YD_CC_CMD} | {YD_CX_CMD} | {YD_GR_CMD} | {YD_KI_CMD} | {YD_AG_CMD} |
| No cwd | {YD_CC_CWD} | {YD_CX_CWD} | {YD_GR_CWD} | {YD_KI_CWD} | {YD_AG_CWD} |
| Unparseable | {YD_CC_BAD} | {YD_CX_BAD} | {YD_GR_BAD} | {YD_KI_BAD} | {YD_AG_BAD} |
| Parser item too large | {YD_CC_BIG} | {YD_CX_BIG} | {YD_GR_BIG} | {YD_KI_BIG} | {YD_AG_BIG} |
| Unknown record shape | {YD_CC_SHAPE} | {YD_CX_SHAPE} | {YD_GR_SHAPE} | {YD_KI_SHAPE} | {YD_AG_SHAPE} |
| Blocked unresolved | {YD_CC_BLOCK} | {YD_CX_BLOCK} | {YD_GR_BLOCK} | {YD_KI_BLOCK} | {YD_AG_BLOCK} |
| Explicit blocks | 0 | {YD_CX_EXPLICIT} | 0 | 0 | 0 |
| Recovered | 0 | {YD_CX_RECOVERED} | 0 | 0 | 0 |
| Unobserved hook | {YD_CC_UH} | {YD_CX_UH} | {YD_GR_UH} | {YD_KI_UH} | {YD_AG_UH} |
| Unrecognized candidate | {YD_CC_UC} | {YD_CX_UC} | {YD_GR_UC} | {YD_KI_UC} | {YD_AG_UC} |
| No-ID other | {YD_CC_NI} | {YD_CX_NI} | {YD_GR_NI} | {YD_KI_NI} | {YD_AG_NI} |
| Genuine missed call | {YD_CC_MISS} | {YD_CX_MISS} | {YD_GR_MISS} | {YD_KI_MISS} | {YD_AG_MISS} |
| Unclassified | {YD_CC_OPEN} | {YD_CX_OPEN} | {YD_GR_OPEN} | {YD_KI_OPEN} | {YD_AG_OPEN} |
| Unmatched shell ID | {YD_CC_ID} | {YD_CX_ID} | {YD_GR_ID} | {YD_KI_ID} | {YD_AG_ID} |
| Timeout | {YD_CC_T} | {YD_CX_T} | {YD_GR_T} | {YD_KI_T} | {YD_AG_T} |
| Killed | {YD_CC_K} | {YD_CX_K} | {YD_GR_K} | {YD_KI_K} | {YD_AG_K} |
| Unexplained | {YD_CC_U} | {YD_CX_U} | {YD_GR_U} | {YD_KI_U} | {YD_AG_U} |
| Byte equal | {YD_CC_EQ} | {YD_CX_EQ} | {YD_GR_EQ} | {YD_KI_EQ} | {YD_AG_EQ} |
| cd-error-text | {YD_CC_CD} | {YD_CX_CD} | {YD_GR_CD} | {YD_KI_CD} | {YD_AG_CD} |
| bash-nul-warning | {YD_CC_NUL} | {YD_CX_NUL} | {YD_GR_NUL} | {YD_KI_NUL} | {YD_AG_NUL} |

| CH · chichibu · Linux amd64 | Claude | Codex | Grok | Kimi | agy |
|---|---|---|---|---|---|
| Found | {CH_CC_F} | {CH_CX_F} | {CH_GR_F} | {CH_KI_F} | {CH_AG_F} |
| Replayed | {CH_CC_R} | {CH_CX_R} | {CH_GR_R} | {CH_KI_R} | {CH_AG_R} |
| Allow | {CH_CC_A} | {CH_CX_A} | {CH_GR_A} | {CH_KI_A} | {CH_AG_A} |
| Deny | {CH_CC_D} | {CH_CX_D} | {CH_GR_D} | {CH_KI_D} | {CH_AG_D} |
| Refuse | {CH_CC_Q} | {CH_CX_Q} | {CH_GR_Q} | {CH_KI_Q} | {CH_AG_Q} |
| Duplicate | {CH_CC_DUP} | {CH_CX_DUP} | {CH_GR_DUP} | {CH_KI_DUP} | {CH_AG_DUP} |
| No command | {CH_CC_CMD} | {CH_CX_CMD} | {CH_GR_CMD} | {CH_KI_CMD} | {CH_AG_CMD} |
| No cwd | {CH_CC_CWD} | {CH_CX_CWD} | {CH_GR_CWD} | {CH_KI_CWD} | {CH_AG_CWD} |
| Unparseable | {CH_CC_BAD} | {CH_CX_BAD} | {CH_GR_BAD} | {CH_KI_BAD} | {CH_AG_BAD} |
| Parser item too large | {CH_CC_BIG} | {CH_CX_BIG} | {CH_GR_BIG} | {CH_KI_BIG} | {CH_AG_BIG} |
| Unknown record shape | {CH_CC_SHAPE} | {CH_CX_SHAPE} | {CH_GR_SHAPE} | {CH_KI_SHAPE} | {CH_AG_SHAPE} |
| Blocked unresolved | {CH_CC_BLOCK} | {CH_CX_BLOCK} | {CH_GR_BLOCK} | {CH_KI_BLOCK} | {CH_AG_BLOCK} |
| Explicit blocks | 0 | {CH_CX_EXPLICIT} | 0 | 0 | 0 |
| Recovered | 0 | {CH_CX_RECOVERED} | 0 | 0 | 0 |
| Unobserved hook | {CH_CC_UH} | {CH_CX_UH} | {CH_GR_UH} | {CH_KI_UH} | {CH_AG_UH} |
| Unrecognized candidate | {CH_CC_UC} | {CH_CX_UC} | {CH_GR_UC} | {CH_KI_UC} | {CH_AG_UC} |
| No-ID other | {CH_CC_NI} | {CH_CX_NI} | {CH_GR_NI} | {CH_KI_NI} | {CH_AG_NI} |
| Genuine missed call | {CH_CC_MISS} | {CH_CX_MISS} | {CH_GR_MISS} | {CH_KI_MISS} | {CH_AG_MISS} |
| Unclassified | {CH_CC_OPEN} | {CH_CX_OPEN} | {CH_GR_OPEN} | {CH_KI_OPEN} | {CH_AG_OPEN} |
| Unmatched shell ID | {CH_CC_ID} | {CH_CX_ID} | {CH_GR_ID} | {CH_KI_ID} | {CH_AG_ID} |
| Timeout | {CH_CC_T} | {CH_CX_T} | {CH_GR_T} | {CH_KI_T} | {CH_AG_T} |
| Killed | {CH_CC_K} | {CH_CX_K} | {CH_GR_K} | {CH_KI_K} | {CH_AG_K} |
| Unexplained | {CH_CC_U} | {CH_CX_U} | {CH_GR_U} | {CH_KI_U} | {CH_AG_U} |
| Byte equal | {CH_CC_EQ} | {CH_CX_EQ} | {CH_GR_EQ} | {CH_KI_EQ} | {CH_AG_EQ} |
| cd-error-text | {CH_CC_CD} | {CH_CX_CD} | {CH_GR_CD} | {CH_KI_CD} | {CH_AG_CD} |
| bash-nul-warning | {CH_CC_NUL} | {CH_CX_NUL} | {CH_GR_NUL} | {CH_KI_NUL} | {CH_AG_NUL} |

| CN · chichibu · native Linux amd64 | Claude | Codex | Grok | Kimi | agy |
|---|---|---|---|---|---|
| Found | {CN_CC_F} | {CN_CX_F} | {CN_GR_F} | {CN_KI_F} | {CN_AG_F} |
| Replayed | {CN_CC_R} | {CN_CX_R} | {CN_GR_R} | {CN_KI_R} | {CN_AG_R} |
| Allow | {CN_CC_A} | {CN_CX_A} | {CN_GR_A} | {CN_KI_A} | {CN_AG_A} |
| Deny | {CN_CC_D} | {CN_CX_D} | {CN_GR_D} | {CN_KI_D} | {CN_AG_D} |
| Refuse | {CN_CC_Q} | {CN_CX_Q} | {CN_GR_Q} | {CN_KI_Q} | {CN_AG_Q} |
| Duplicate | {CN_CC_DUP} | {CN_CX_DUP} | {CN_GR_DUP} | {CN_KI_DUP} | {CN_AG_DUP} |
| No command | {CN_CC_CMD} | {CN_CX_CMD} | {CN_GR_CMD} | {CN_KI_CMD} | {CN_AG_CMD} |
| No cwd | {CN_CC_CWD} | {CN_CX_CWD} | {CN_GR_CWD} | {CN_KI_CWD} | {CN_AG_CWD} |
| Unparseable | {CN_CC_BAD} | {CN_CX_BAD} | {CN_GR_BAD} | {CN_KI_BAD} | {CN_AG_BAD} |
| Parser item too large | {CN_CC_BIG} | {CN_CX_BIG} | {CN_GR_BIG} | {CN_KI_BIG} | {CN_AG_BIG} |
| Unknown record shape | {CN_CC_SHAPE} | {CN_CX_SHAPE} | {CN_GR_SHAPE} | {CN_KI_SHAPE} | {CN_AG_SHAPE} |
| Blocked unresolved | {CN_CC_BLOCK} | {CN_CX_BLOCK} | {CN_GR_BLOCK} | {CN_KI_BLOCK} | {CN_AG_BLOCK} |
| Explicit blocks | 0 | {CN_CX_EXPLICIT} | 0 | 0 | 0 |
| Recovered | 0 | {CN_CX_RECOVERED} | 0 | 0 | 0 |
| Unobserved hook | {CN_CC_UH} | {CN_CX_UH} | {CN_GR_UH} | {CN_KI_UH} | {CN_AG_UH} |
| Unrecognized candidate | {CN_CC_UC} | {CN_CX_UC} | {CN_GR_UC} | {CN_KI_UC} | {CN_AG_UC} |
| No-ID other | {CN_CC_NI} | {CN_CX_NI} | {CN_GR_NI} | {CN_KI_NI} | {CN_AG_NI} |
| Genuine missed call | {CN_CC_MISS} | {CN_CX_MISS} | {CN_GR_MISS} | {CN_KI_MISS} | {CN_AG_MISS} |
| Unclassified | {CN_CC_OPEN} | {CN_CX_OPEN} | {CN_GR_OPEN} | {CN_KI_OPEN} | {CN_AG_OPEN} |
| Unmatched shell ID | {CN_CC_ID} | {CN_CX_ID} | {CN_GR_ID} | {CN_KI_ID} | {CN_AG_ID} |
| Timeout | {CN_CC_T} | {CN_CX_T} | {CN_GR_T} | {CN_KI_T} | {CN_AG_T} |
| Killed | {CN_CC_K} | {CN_CX_K} | {CN_GR_K} | {CN_KI_K} | {CN_AG_K} |
| Unexplained | {CN_CC_U} | {CN_CX_U} | {CN_GR_U} | {CN_KI_U} | {CN_AG_U} |
| Byte equal | {CN_CC_EQ} | {CN_CX_EQ} | {CN_GR_EQ} | {CN_KI_EQ} | {CN_AG_EQ} |
| cd-error-text | {CN_CC_CD} | {CN_CX_CD} | {CN_GR_CD} | {CN_KI_CD} | {CN_AG_CD} |
| bash-nul-warning | {CN_CC_NUL} | {CN_CX_NUL} | {CN_GR_NUL} | {CN_KI_NUL} | {CN_AG_NUL} |

### Pass rules for each column

- **Accounting.** Use nonnegative counts. Found equals replayed plus the
  sum of all seven exclusions (Duplicate through Blocked unresolved).
  Account for every exclusion by its stated reason. Parser oversize and
  unresolved blocks apply only to Codex. Its Explicit blocks (`blocked_outputs`)
  must equal Recovered (`blocked_recovered`) + Parser item too large +
  Blocked unresolved. Explicit blocks and Recovered are zero for other CLIs.
  Recovered calls already count in Replayed. Never add either block
  counter to Found or Excluded. Require the old verdict and available
  reason match for every recovery. No mismatch may be discarded
  (`prototypes/hook_runner/harness/verify_outputs.py:126-133`,
  `prototypes/hook_runner/harness/replay.py:179-197`).
- **Decision.** Replayed equals allow + deny + refuse on each side, with
  matching decisions per record, and equals byte equal + the last two pin
  rows. Require exact IDs and causes for synthetic pins. For real rows
  apply only the two diagnostic exceptions in section 3. Require zero for
  each of missed, unclassified, unmatched, timeout, killed and unexplained.
  A zero replay count passes arithmetic only and cannot authorize Go.
- **Coverage.** The current verifier admits warnings
  (`prototypes/hook_runner/harness/verify_outputs.py:165-179`).
  For each proposed switch inspect **every** unobserved hook, unrecognized
  candidate and no-ID other on the original host at the verified prefixes.
  Record separate class counts per warning family for tool definition,
  proven duplicate or echo, quoted source, proved non-shell event, genuine
  missed call and unresolved. Require their sum to equal that family’s
  count. Never infer non-shell from a missing ID. Use the summed last two
  classes for MISS and OPEN respectively. **Genuine missed call = 0 and
  unclassified = 0** are independent release gates. Any miss requires an
  extractor fix and a new G replay. Any unknown holds that CLI on shell.
- **Other gaps.** Reconcile file counts, clipped windows, skipped links,
  vanished files, no-ID definitions, tool-hook links, opaque wrappers and
  paired commands to the same report. Require zero new unexplained gaps,
  no dropped input and no paired command mismatch. Differences between
  snapshots need a counted cause. For the same snapshot require identical
  selection, exclusions and warning counts across lanes. Counts and
  classifications stay separate across CLIs.

## 5. Deploy with Codex approval intact

**Blocked on fm-orch's [#528 procedure](https://github.com/hrmtz/claude-harness/issues/528).**
**The owner alone runs every live step on both hosts** from a separate
owner terminal. This includes inventory, backups, freezing fleets, installs,
trust decisions, controls, pointer changes, recovery and all observation
in section 8. Workers provide reviewed command blocks and offline evidence
only. The inventory includes the lead and the workers themselves.

Apply #528 to the whole host, including a Claude-first rollout. The
[yoichi report](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7984910260)
shows a new worker running with failed hooks. On
[chichibu](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7987105387)
a checkout move and reversal with unchanged versions and hook declarations
left running sessions unguarded. [Re-approval](https://github.com/hrmtz/claude-harness/issues/528#issuecomment-7987621740)
restored them. Treat any plugin content change, including restoring old
content, as a deploy. The Stage 2 freeze and file-only preflight apply
(`docs/hook_removal_stage2_runbook.md:57-74`,
`docs/hook_removal_stage2_runbook.md:684-705`).

### Step 0 — migrate every installed Bash slot to shell@G

1. Freeze starts, automatic updates and normal tool submissions across all
   fleets. Inventory retained sessions, generations, enabled state, hooks,
   marketplace sources and dispatcher targets **before** a move or launcher
   call. Even check-only can publish. Drain workers by mailbox to prompts.
   Under owner control prove an allow and a guard-specific deny in every
   session, then quiesce or stop it. Missing owners, incomplete inventory
   or failed probes block the move.
2. Enumerate effective `CODEX_HOME`, `KIMI_CODE_HOME`, `GROK_HOME` and
   Claude/agy profile roots for each launcher and retained session. The
   Grok installer targets `$HOME/.grok` while Formation can override it
   (`install-grok-hooks.sh:31-33`,
   `plugins/harness-formation/bin/formation:2015`,
   `plugins/harness-formation/bin/formation:2330`). Block any profile
   the installer cannot render and verify. Require one owner-controlled
   release root per host, outside the plugin sources and caches.
3. Take the Sanada backup below and rehearse the full install undo on
   isolated copies **before** installing. Stage and rehearse the private
   timer and its spare (sections 6–7). Prebuild the all-shell directory
   and one directory per approved step. Only one CLI changes per step.
   Each directory contains a separate executable per CLI. Resolve `current`
   once per call, then use fixed absolute paths for that directory's CLI
   leaf, helpers and binary. Initially link `current` to all-shell.
4. Render the fixed prologue in section 6 for **only** the owned guard
   command. Bind the CLI literally in each rendered artifact. Use Claude
   sync output, a dedicated versioned Codex marketplace build, Grok/Kimi
   renderers and a separately staged agy conversion. Never stamp a shared
   fallback as Codex. Preserve real native `PLUGIN_ROOT`, Kimi/Grok stamps
   and agy detection. Publish a fresh Codex generation under #528. Never
   patch a cache in place (`docs/codex_plugins.md:99-114`).
5. Compare full registrations before and after including matcher, position,
   arguments, timeout, personal entries and converted commands. Claude
   sync replaces a live command when it equals a current manifest command,
   parses as a managed script, or is a recorded dispatcher text whose
   manifest script is still declared. The record is
   `~/.claude/state/harness-sync-deployed.json`. Every other entry stays
   (`scripts/sync_hooks_to_live.py` `build_settings`).
   Match the exact owned old entry, then require **zero old and exactly one
   new**. Test a deliberately retained duplicate and require a stop before
   activation. Abort on ambiguity, drift or duplicate invocation. Check
   other hooks with the dispatcher present and absent. Require exactly one
   native Grok entry with Claude compatibility disabled in every profile.
   At install and in **every drift check**, compare the exact decoded
   command bytes in each effective registration to independent, reviewed
   golden bytes for that host and CLI, including the agy conversion.
   Run `/bin/sh -n` on each rendered shell program, including nested
   `-c` bodies. Require both checks to pass. A truncation can still parse.
   A syntax error can exit 2 and allow on agy. Block activation or freeze
   submissions on either failure, before probing the changed registration.
6. Verify source and installed hashes before trust. For **each retained
   Codex session** and a fresh one per profile, inspect `/hooks`, re-approve
   reviewed content, restart stale sessions and verify the active generation
   and expected hook states. Prove one harmless allow and one guard-specific
   PreToolUse deny without a side effect in every session of each CLI.
   Require one invocation of the expected engine. A model refusal, enabled
   count or new-session pass cannot clear a retained session. Keep work
   frozen until every session has passed or been stopped and accounted for.
7. Hold all-shell for **24 clean hours per host**. Rehearse both switch
   directions, then promote as in section 7. Freeze work and repeat step 6
   for each move, including rollback. Any trust loss or client caching a
   stale leaf blocks that client. Keep plugin contents and settings fixed
   during these moves.

### Backup, install undo and rule updates

Create a fresh owner-only
`~/sanada_backup_persistent/stage7b_cutover_<YYYYMMDD_HHMMSS>/` before
writes. For each profile preserve the original commands and settings,
absent-file markers, modes, symlinks and verified hashes.

- Claude `~/.claude/settings.json` and `~/.claude/hooks/` or the active
  equivalents, plus dispatcher and launcher links.
- Codex `$CODEX_HOME/config.toml` including `[hooks.state]`, local hooks, enabled
  marketplace/source/generation inventory, manifests and versions.
- Grok `$GROK_HOME/hooks/harness.json` and `$GROK_HOME/config.toml`, Kimi
  `$KIMI_CODE_HOME/config.toml` and the agy converted core and rails copies.
- Guard directory listing, link targets, hashes, release manifest, golden
  commands, private timer and spare, and retained release directories.
  Keep private data local and config contents out of evidence.
  The Grok installer already backs up its own JSON
  (`install-grok-hooks.sh:51-56`).

**Step 0 undo is a plugin deploy.** If migration, approval, controls or
the shell hold fail, freeze all fleets and restore the previous owned
commands and copies from backup. Preserve unrelated edits. Stop on drift.
Use fm-orch's #528 procedure to republish the prior Codex contents as a
fresh reviewed generation, re-approve and repeat all session checks.
A pointer move alone cannot undo registration. Time freeze to restored
wiring, first denial and all-session clearance on both hosts during the
pre-install rehearsal. The proposed limit per host is **30 minutes**
from freeze to all profiles restored and all session checks passing.
Before live installation the owner records each elapsed time and verifies
both bounds. An overrun blocks installation.

| Host | Measured install undo | Maximum window |
|---|---|---:|
| yoichi | {YOICHI_INSTALL_UNDO_MS} | 1,800,000 ms |
| chichibu | {CHICHIBU_INSTALL_UNDO_MS} | 1,800,000 ms |

The owner builds and approves each versioned release from G. Managed
shell and Go leaves stay pinned. Direct repo invocations and legacy
dispatcher routes follow the checkout. Cached fallbacks and agy copies
require refresh. Inventory and verify these separately at G. For a rule
fix, freeze affected routes, select a new G, rebuild both engines and
catalog, repeat section 4, refresh copies under #528 and install a new
all-shell directory. Re-arm `to-shell` against **that** version before
any promotion. Keep the prior artifacts for recovery. Reset both clocks.

## 6. Deny on broken wiring, supervisor or Go

The host can allow on timeout or an ordinary hook error. In particular,
a failed exec can return 126/127. The existing guard treats only 0 and 2
as verdict statuses, and agy **allows exit 2**
(`plugins/harness-core/hooks/bash_command_guard.sh:13-24`,
`plugins/harness-core/hooks/bash_command_guard.sh:59-65`,
`plugins/harness-core/hooks/lib.sh:278-325`,
`docs/agy_hooks.md:69-71`). Put protection in the registered command,
outside both `current` and the Go process.

### Fixed POSIX-sh prologue in the installed slot

The installer renders a literal `/bin/sh` program for the receiving CLI.
It remains the **sole host writer**. On any fault, discard all child
output and use only shell builtins. No dependency on the release root,
parser, timer, Go binary or stdin to construct this answer.

**Check agy first.** In each of the four non-agy prologues, if
`test -n "${ANTIGRAVITY_CONVERSATION_ID:-}"` succeeds, immediately emit
the agy literal below and exit 0, even if Grok signals are also present.
This rejects the wrong registration before any timer, leaf or input read.
The current slot sends this case to the trapped guard
(`plugins/harness-core/hooks/hooks.json:78`,
`plugins/harness-core/hooks/bash_command_guard.sh:25-36`).
On faults the agy-bound prologue uses the agy branch even with no marker.
A valid agy registration still evaluates normal requests.

| Receiving registration and environment | Literal POSIX-sh fault and identity-conflict branch |
|---|---|
| Claude, Codex, Kimi, Grok with no agy marker | `printf '%s\n' 'Bash guard unavailable.' >&2; exit 2` |
| agy slot or any nonempty agy marker | `printf '%s\n' '{"decision":"deny","reason":"Bash guard unavailable."}'; exit 0` |

An unmarked agy host running the wrong slot cannot be identified reliably
by that slot. Its exit 2 could allow. Require the agy-bound golden command
after every conversion and before starting or resuming agy. Conversely,
block a non-agy launcher inheriting the agy marker before starting it.
Do not assume that an agy JSON response blocks a different host.

The stderr and exit-2 branch follows the non-agy `refuse_tool` contract
(`plugins/harness-core/hooks/lib.sh:321-326`). Grok honors exit 2 and
supplies its own environment even on the Claude compatibility path
(`docs/grok_hooks.md:108-130`). Before launching a leaf, reject any
identity conflict. Without an agy marker, `GROK_SESSION_ID` or
`GROK_HOOK_EVENT` on a Claude or Codex entry requires exit 2. Grok ignores
Claude deny JSON (`plugins/harness-core/hooks/lib.sh:278-285`). This
intentionally blocks Bash in nested `claude -p` and `codex exec` sessions
that inherit Grok signals, including reviewer sessions. Never strip
identity in the slot. Keep native Grok presence and compatibility checks
in the daily controls.

1. Use a separate **outer** deadline in the prologue. Run a child shell
   under the host's private GNU `timeout` at the absolute path in section 7,
   kill signal KILL at 3.5 s, in its own process group. Start it before
   reading links, configuration or stdin. Missing timer, setup or exec
   error takes the literal fault path. No PATH search or fallback.
2. In the timed shell resolve `current` once to a permitted local release
   directory without changing the guard's cwd. Check the manifest, receiving
   CLI, file type, digest, nonzero length and execute bit. The launch
   primitive is **`( test -f "$leaf" && test -s "$leaf" && test -x "$leaf" && exec "$leaf" )`**.
   Exec only in the subshell. A top-level `exec` would remove the process
   responsible for denying after failure. If the supervisor dies with a
   child outstanding, keep the timed shell alive until the group deadline
   kills the remaining processes. Never signal a saved PGID after its
   owner exits. Only the verified leaf may write a receipt. Close that
   pipe in its decision child before exec.
3. The outer shell captures the timed result and status in an `if`, with
   child diagnostics isolated. On a failed check, timer or receipt, take
   the literal branch above. Agy requires status 0. The other four accept
   only 0 or 2, with 2 reserved for a validated refusal. **Everything else
   denies**, including a signal, 124, 126, 127, a missing response or a
   receipt for another CLI. A bare zero cannot authorize a call.
4. Require a complete, CLI-bound receipt from the verified executable even
   for silent allow. Use a CLI tag, verdict, lengths and octal-encoded
   fields with a final marker. Validate the complete record, status and
   tag before releasing either stream. Only the encoded ASCII receipt
   may enter a shell variable. Never put raw bytes through command
   substitution. Encode **every byte** of each output field as `\0ooo`
   with three octal digits (`\0000` through `\0377`). Reject raw characters,
   short escapes and length mismatches. Decode once with the shell builtin
   `printf '%b' "$field"` directly to the stream. Never use `eval`. The
   bytes for literal `\c` travel as `\0134\0143` so `%b` cannot stop early.
   Only an explicit allow with status 0 and no decision output succeeds
   silently. A partial receipt followed by death yields the fixed fault once.

Gate the codec on byte-for-byte parity under Bash 3.2, dash and each
host's `/bin/sh`. Compare captured bytes directly with a binary fixture
covering all 256 values, embedded NUL, literal `\c`, high bytes and trailing
newlines. Check empty fields and reject malformed escapes before output.
The codec fixture does not relax the JSON or verdict validation below.

### Private timer on each host

At step 0 copy the approved native GNU timer (yoichi `gtimeout`, chichibu
`timeout`) into the owner-only `guard/bin/` directory as `timeout`.
Pre-stage a second verified copy as `timeout.restore` on the same filesystem.
Require separate regular files with distinct inodes, outside Homebrew,
package-managed paths and `current`. Require only platform system libraries,
with no dependency on the original package. Record both absolute paths,
owner, mode, architecture and SHA-256 in the pinned release manifest.
Verify both copies and exercise
normal completion and deadline expiry before install, with the package
source unavailable. Repeat after host maintenance and daily.

The fixed timer starts the deadline. Inside it verify the active timer
against the pinned digest before launching a leaf. A restart or link
swap cannot repair a missing timer. Rehearse its independent restore
in section 7.

### Timed decision and output validation

- Use a native **C17/POSIX supervisor** built separately for Darwin arm64
  and Linux amd64. Its sole decision child is `harness-check explain`.
  The all-shell directory has a separate, previously tested shell adapter
  that runs Bash at G and returns the same receipt format, independent of
  Go and its supervisor. Neither path retries a fault on the other engine.
- Store expected CLI, machine type and SHA-256 for every executable and
  helper in the release manifest under `guard/manifests/<release>/`,
  outside `current`. Pin the digest covering all approved step directories
  in the reviewed slot, retain an independent owner copy and verify it at
  install and before leaf execution. Reject wrong-machine images even
  under translation. A user-owned tree is versioned by convention.
  These checks catch accidental damage. A process
  able to rewrite the user's trusted settings is outside this guarantee
  (`plugins/harness-core/hooks/bash_command_guard.sh:17-22`).
- The supervisor has a monotonic 3 s budget including input, verification,
  execution and validation. The complete host answer must arrive within
  4 s under load, before the 5 s kill. Go's own 3 s timer starts later
  (`prototypes/hook_runner/cmd/harness-check/main.go:22-28`,
  `prototypes/hook_runner/cmd/harness-check/main.go:56-97`). A genuine
  child `refuse.timeout` is unreachable in normal timing. Test the outer
  timeout and inject a synthetic timeout frame separately.
- Read raw stdin up to 4 MiB plus one overflow byte
  (`plugins/harness-core/hooks/lib.sh:153-165`,
  `prototypes/hook_runner/guard/input.go:15-16`). Use private, bounded
  concurrent pipe I/O, survive SIGPIPE and close inherited output FDs.
  Reject early close, overflow or unexpected child stderr. Reap only a
  still-owned child. Never wait past the response budget. Require no
  orphan after supervisor loss or deadline, including a reused-PID test.
  Test the shell guard's own process groups independently
  (`plugins/harness-core/hooks/bash_command_guard.sh:37-58`).
- For Go require process exit **0**, EOF and exactly one UTF-8 `explain`
  JSON result plus LF within 1 MiB. Reject duplicate keys, extra bytes,
  invalid escapes, wrong protocol, inconsistent kind/exit/streams, unknown IDs,
  `refuse.internal` or `refuse.timeout`. Distinguish the Go process status
  from the frame's inner exit. Preserve valid CLI verdicts byte for byte,
  including diagnostic LFs. Never log the frame or command. Test against
  `prototypes/hook_runner/harness/evidence.py:24-37`,
  `prototypes/hook_runner/harness/evidence.py:94-107` and
  `docs/designs/harness_lightening_stage7b.md:133-152`.

The trusted boundary is the host invoking the approved fixed slot, its
system shell and a writable host response pipe. #528 controls prove the
slot actually runs. Loss of that boundary stops work and triggers step 0
recovery. A missing, killed or stalled **leaf or supervisor** is inside
the tested boundary.

### Mandatory fault matrix

Run through the real rendered slot in isolated profiles on **both native
OSes**, including shell-only production CLIs. Inject each variant after a
healthy control using disposable copies. Exercise shared faults against
both the shell adapter and Go supervisor. No skips.

| Injection | macOS arm64 | Linux amd64 |
|---|---|---|
| Missing Go binary or permission denied | 5 deny | 5 deny |
| Wrong Go architecture, including an emulatable one | 5 deny | 5 deny |
| Go abort, SIGKILL or exit 2, also after partial output | 5 deny | 5 deny |
| Go stalled during work or after a complete frame without exit | 5 deny | 5 deny |
| Same architecture, changed Go bytes and wrong SHA-256 | 5 deny | 5 deny |
| Missing leaf, including disappearance between check and exec | 5 deny | 5 deny |
| Dangling or absent `current` | 5 deny | 5 deny |
| `current` points to an empty directory or a zero-length leaf | 5 deny | 5 deny |
| Leaf mode 000 | 5 deny | 5 deny |
| Foreign-architecture leaf | 5 deny | 5 deny |
| Bad shebang or missing interpreter | 5 deny | 5 deny |
| Unreadable root, manifest or step directory | 5 deny | 5 deny |
| Supervisor SIGKILL or abort, also with Go still running | 5 deny | 5 deny |
| Supervisor stalled before and after producing output | 5 deny | 5 deny |
| Stdin over 4 MiB | 5 deny | 5 deny |
| Reply over 1 MiB | 5 deny | 5 deny |
| Stalled stdin, including a producer that never closes | 5 deny | 5 deny |
| Empty exit 0, unexpected leaf status, or verdict without completion | 5 deny | 5 deny |
| Two JSON objects, NUL, trailing bytes or partial output | 5 deny | 5 deny |
| Full pipe, early stdin close or delayed child cleanup | 5 deny | 5 deny |
| Damaged supervisor | 5 deny | 5 deny |
| Missing private timer, non-executable timer or wrong timer digest | 5 deny | 5 deny |
| Leaf X under receiving CLI Y, X ≠ Y | 20 deny | 20 deny |
| Non-agy slot under agy with a nonempty marker, also with conflicting Grok signals | 4 agy JSON denies | 4 agy JSON denies |
| Nested `claude -p` or `codex exec` inheriting `GROK_SESSION_ID` or `GROK_HOOK_EVENT` | 2 exit-2 refusals | 2 exit-2 refusals |

Minimum **272 runtime denials** (22 × 5 + 20 + 4 + 2 per OS), before
expanding variants. Include the agy-bound slot with and without its
marker and the Claude slot under Grok compatibility with the native entry
absent. Require the receiving protocol, exact bytes and status, one
response within 4 s, no leaked data or child and no marker side effect in
the actual client. Bracket each injection with a healthy allow and a rule
deny. Model refusal, host timeout or denial by another guard fails.

Run these additional cases at install and again in the drift check. Each
must stop the profile **before any tool submission**. Inspect the effective
slot without executing it. These stops cannot count as runtime denials.

| Registration fault | macOS arm64 | Linux amd64 |
|---|---|---|
| Non-agy slot under agy without the marker, one for each wrong binding | 4 stops | 4 stops |
| Syntax-broken rendered slot | 5 stops | 5 stops |
| Truncated but syntactically valid slot | 5 stops | 5 stops |

## 7. One-command rollback per host

Before enabling any Go leaf, verify `current` and a pre-armed `to-shell`
are sibling symlinks on one local filesystem. The latter targets the
complete, tested all-shell directory at G. Verify ownership, hashes,
permissions, helpers and available space. Keep the prior target and a
persistent backup. Serialize promotion and recovery from an independent
operator terminal. In an incident halt promotion and new tool submissions.
For a Go failure use only the affected host's **rollback** command below,
even if Go is missing. Timer loss has its own repair below.

These are the proposed absolute install roots. The owner verifies the
account, root, filesystem, permissions and platform tools and records the
literal paths in the host runbook before step 0. Stop on a mismatch.
Pre-arm `to-next` for the reviewed next directory and `to-shell` separately.
Promote by replacing `current` with `to-next`. Verify `to-shell` is still
armed at G and run the section 5 checks before releasing work.

| Host | Forward promotion, one owner command |
|---|---|
| yoichi | `/bin/mv -fh /Users/hrmtz/.local/libexec/claude-harness/guard/to-next /Users/hrmtz/.local/libexec/claude-harness/guard/current` |
| chichibu | `/bin/mv -Tf /home/hrmtz/.local/libexec/claude-harness/guard/to-next /home/hrmtz/.local/libexec/claude-harness/guard/current` |

**yoichi rollback**

```sh
/bin/mv -fh /Users/hrmtz/.local/libexec/claude-harness/guard/to-shell /Users/hrmtz/.local/libexec/claude-harness/guard/current
```

**chichibu rollback**

```sh
/bin/mv -Tf /home/hrmtz/.local/libexec/claude-harness/guard/to-shell /home/hrmtz/.local/libexec/claude-harness/guard/current
```

Both replace the link itself. The next lookup for every managed CLI goes
to the known-good shell adapter without Go or its supervisor. Drain
already started calls under the deadline. Verify the link, release hashes, shell
execution, allow and guard-specific deny per CLI and retained session.
No reinstall or checkout move. The command consumes the prepared link.
If it fails or a probe fails, keep the host quiesced, follow #528 for any
lost approvals and repeat verification. Re-arm before any later promotion.

### One-command timer restore

Both engines share the timer, so `to-shell` cannot repair it. For timer
loss freeze submissions and use the independent owner terminal. Check the
spare against the owner-held manifest. Replace the timer with one atomic
rename, leaving `current` and `to-shell` untouched.

| Host | Restore private timer, one owner command |
|---|---|
| yoichi | `/bin/mv -fh /Users/hrmtz/.local/libexec/claude-harness/guard/bin/timeout.restore /Users/hrmtz/.local/libexec/claude-harness/guard/bin/timeout` |
| chichibu | `/bin/mv -Tf /home/hrmtz/.local/libexec/claude-harness/guard/bin/timeout.restore /home/hrmtz/.local/libexec/claude-harness/guard/bin/timeout` |

Recheck the digest, permissions, normal completion and expiry. Replenish
and verify the spare. If Go also failed, perform the link rollback after
timer repair. Repeat the session controls before resuming. A missing
root, bad spare or failed repair requires the rehearsed step 0 undo.

### Link rollback timings

**Dry measurement, 2026-12-23.** In a private scratch HOME each swap
replaced a link to an empty candidate directory with one to a copy of the
six files at `e23d01d` (identical to `025188b`). A monotonic timer started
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

This measures the switch primitive and direct shell probes only. It
predates the proposed prologue and adapters. Before
production repeat 20 times with the real release, Go in flight and broken,
under representative load on both actual hosts. Measure through every
installed client, including a retained Codex session. Require 20/20
successful switches, max move below 1 s, a first shell denial within 5 s
of starting recovery and each new hook response within 4 s. Record worst
move / first shell denial / all-client confirmation in ms
for yoichi `{YOICHI_ROLLBACK_MS}` and chichibu `{CHICHIBU_ROLLBACK_MS}`.
Include the interval to quiesce and revalidate all sessions separately.

## 8. Evidence after each switch and shell lifetime

- On **each host, CLI and profile** the owner proves a benign allow and
  guard-specific deny at baseline, immediately after each move, at 24 h
  and **daily through all 14 clean days**. Repeat on session start and
  after any content change. Before probes, run the section 5 drift checks
  (golden bytes and `/bin/sh -n`). Verify the actual agy converted copy
  carries exactly one agy-bound slot, including after every reinstall.
  Check both private timer files against the manifest and exercise normal
  completion and expiry daily. Recheck a single native Grok guard, disabled
  Claude compatibility, active Codex trust in every retained session and
  the actual engine. Record G, executable hashes, routes, CLI versions,
  load and time window. Run the same fixed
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
- Freeze work immediately on a missed or duplicate guard, a lost approval,
  wrong protocol, lost deny, binary failure, missed deadline or missing
  control evidence. For an isolated timer failure use the section 7 timer
  restore. For all other incidents roll back immediately, repairing the
  timer first if needed. Use step 0 undo under #528 for broken registrations.
  Keep the host frozen until the session checks pass. Pause on ambiguous
  coverage or a performance regression.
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
