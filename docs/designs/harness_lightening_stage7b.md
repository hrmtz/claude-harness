# Harness lightening stage 7b: offline replay of real Bash calls

Stage 7a (PR #493) built `harness-check`, a Go port of the whole decision of
`plugins/harness-core/hooks/bash_command_guard.sh`, and a container gate that
compares it with today's guard on the 7a corpus (3,284 cases). Stage 7b
measures the same equivalence on the real Bash calls in local session logs.
**7b changes no live hook.** The replay tool is implemented separately (by a
codex worker) against this memo.

Stage 3 (lighten-orch-b) may rewrite `bash_command_guard.sh` into one pass.
If it lands first, the replay and the 7a gate rebase on that dev head, and
the drift hashes and the frozen tree follow it.

## 1. What is replayed

**Inputs**: every Bash tool call in each CLI's local session logs, where the
logs exist:

| CLI | logs |
|---|---|
| Claude | `~/.claude/projects/**/*.jsonl`, subagent sidechains included |
| Codex | `~/.codex/sessions/**/rollout-*.jsonl` |
| Kimi, Grok, agy | each CLI's local session log, where one exists; the replay tool names the path it reads |

**The two guards** each read the same payload on stdin and are run one after
the other, alternating which goes first:

- **old**: today's `bash_command_guard.sh`, from a frozen, unmodified
  worktree of the pinned dev head (`git worktree add --detach <sha>`), run
  with `bash`;
- **new**: `harness-check bash-guard`, built from the same commit as the 7a
  gate.

**What is compared**: exit code, stdout and stderr, byte for byte. Each
outcome is also read by the CLI's protocol, from #493:

- agy blocks only on exit 0 with a JSON deny;
- the others block on exit 2 or on a JSON deny with exit 0;
- a timeout is never counted as a block.

**Isolation**: nothing runs except the two guards.

- **yoichi**: a disposable colima container.
- **chichibu**: the 7b replay workers run under `nice -n 19 ionice -c3`; the 7a
  corpus step runs at normal priority.
- **Both hosts**:
  - `HOME` is a fresh empty directory, so `lib.sh`'s `mkdir`, `hooks.log`
    and `~/.claude/state` go there.
  - `TMPDIR` is a private 0700 directory, deleted after the run.
  - There is no network.

## 2. What logs cannot give, and how each item is handled

| element | handling |
|---|---|
| hook payload envelope (`hook_event_name`, `permission_mode`, `transcript_path`, `turn_id`, Grok camelCase, agy `toolCall.args.CommandLine`) | rebuilt per CLI with the 7a generator's envelopes; `session_id` and `tool_use_id` from the log |
| the command string | the logged tool input, rebuilt into the field the CLI's hook payload carries. Calls whose command cannot be rebuilt are excluded (`no-command`). |
| calls a log never holds (Codex `--ephemeral`, any call a CLI does not log) | not recoverable and outside the denominator; the report states this gap. Deny coverage comes from the 7a corpus (section 4). |
| a command the CLI logged in a form different from what its hook received | the logged form is replayed; the replay tool checks a sample against hook payloads where both exist and reports the rate |
| environment (`ANTIGRAVITY_CONVERSATION_ID`, `GROK_SESSION_ID`, `HARNESS_CHASSIS`, `PLUGIN_ROOT`) | set per CLI as that CLI's registration sets it; nothing else from the user's environment |
| cwd | the logged cwd, recreated as an empty directory under the replay root. Calls with no cwd in the log (repeat copies) get the session's last cwd, or are excluded (`no-cwd`). |
| files the guard reads: body files, symlink targets, agy `Cwd` | not reproduced. Both guards see the same empty tree. Calls whose decision would read a file are counted as `fs-dependent` and still compared. |
| `~` and `$HOME` in commands | expand to the replay `HOME` for both guards |
| the same call logged twice (parent and sidechain copies, repeat copies) | deduplicated by `tool_use_id`; duplicates counted |

**Denominator, per CLI**: the report prints

- total Bash calls found in the logs;
- calls replayed;
- calls excluded, counted by reason: `no-command`, `no-cwd`, `unparseable`,
  `duplicate`.

found = replayed + excluded, or the run fails.

## 3. Negative controls, run before the real replay

- **Planted mismatch**: one replayed call's new-side stdout is altered by one
  byte. The comparator must report exactly that call (CLI, `tool_use_id`,
  input sha256) and fail.
- **Dropped or duplicated record**: one record is dropped, or one is
  duplicated. The run must fail on the denominator check (found ≠ replayed
  + excluded, or a duplicate `tool_use_id`).

If any control passes, the replay result is void.

## 4. Coverage: real logs next to the 7a corpus

Real logs are mostly allow, so deny coverage comes from the 7a corpus (3,284
cases). Both are run on the same frozen dev head and reported side by side
in one table:

- per CLI: calls, allow, deny, refuse, mismatches;
- per rule id: hits in real logs, hits in the corpus.

## 5. Secrets

Command bodies can contain secrets.

- **Never in outputs**: reports, PRs, mailbox messages and any output file
  never contain command text, stdout or stderr. A record holds only:
  - CLI, `tool_use_id`, sha256 of the input payload;
  - each side's exit code and the sha256 of its stdout and stderr;
  - the decision kind, the rule ids, and the match class.
  A mismatch is identified only by CLI, `tool_use_id` and input sha256.
- **Logs never leave their host.**
  - yoichi logs are replayed on yoichi.
  - chichibu logs are replayed on chichibu by the parent. The parent gets:
    - the `linux/amd64` binary built on yoichi
      (`CGO_ENABLED=0 GOTOOLCHAIN=local GOFLAGS=-mod=vendor go build -trimpath -buildvcs=false -ldflags='-s -w'`),
      with its sha256 to check before use;
    - the replay tool and the frozen tree's commit;
    - the input paths (section 1) and the output format (section 6).
  - Only the hash-only report leaves the host.
- Payloads are passed to the guards on stdin from memory. Any temp file
  holding command text (bash heredocs under `TMPDIR`) stays in the private
  0700 directory, which is deleted after the run.

## 6. Output and acceptance

The output is one JSONL record per replayed call, in the field list of
section 5, plus a summary with the denominators (section 2) and the coverage
table (section 4).

**Acceptance, per CLI**:

- 0 unexplained mismatches over the replayed calls. Explained means one of
  #493's pinned classes (`cd-error-text`, `bash-nul-warning`), each named
  per record.
- The 7a corpus gate passes on the same frozen dev head.

The owner decides on a later cutover after seeing these numbers. #489 is out
of scope.

## 7. Cutover is a separate, later design

Putting the binary live needs its own design. It must carry over these
failure modes found in rounds 1–4:

- A Go fatal error exits 2, which agy reads as allow. Only a validated
  answer may pass.
- A hook killed at 5 s lets the tool run. Every step, the config read
  included, must sit under a deadline that ends in a deny.
- Partial output followed by a second deny gives agy two JSON objects. Only
  one writer may write once.
- `$(...)` drops NULs and trailing LFs. Validate raw bytes.
- A producer that stops reading stdin early makes the writer die of
  SIGPIPE.
- A stamp on the shared `hooks.json` fallback mislabels Claude, Codex and
  Kimi. The CLI must come from the agy and Grok env, the Kimi stamp, or a
  native `PLUGIN_ROOT`.
- Bash's own stderr diagnostics are part of today's bytes.
- A shadow log needs an independent denominator.
- A reaper must not kill a reused PGID.

## 8. Rounds 1–4 record

PR #502 first proposed a live shadow: harness-check beside the bash guard in
the hook path, then cutover by a conf line. The memo versions reviewed were:

- round 1: [b80d7c2](https://github.com/hrmtz/claude-harness/blob/b80d7c2/docs/designs/harness_lightening_stage7b.md)
- round 2: [2a9d26a](https://github.com/hrmtz/claude-harness/blob/2a9d26a/docs/designs/harness_lightening_stage7b.md)
- round 3: [46a83e8](https://github.com/hrmtz/claude-harness/blob/46a83e8/docs/designs/harness_lightening_stage7b.md)
- round 4: [86dac26](https://github.com/hrmtz/claude-harness/blob/86dac26/docs/designs/harness_lightening_stage7b.md)

The codex and Claude review texts are kept on yoichi
(`_formation_wt/lt-7b-drev-{codex,claude}[.rN].review.md`).

Every round found a CRITICAL in the same layer: the bash watchdog, fd and
pipe wrapper that would sit between the host and the deciders. That is the
pattern of #480. The owner dropped live shadow. 7b is offline replay, and no
live hook changes.

## 9. Carry-over from #493

From its round-4 review
(https://github.com/hrmtz/claude-harness/pull/493#issuecomment-7975120542):

- The gate fails closed on any missing, duplicate, empty or unmatched
  artifact, and on a generator failure (no SKIP).
- Each result is bound by hash to its input, fault, environment and cwd.
- agy is judged only by agy's protocol.
- A timeout is never counted as a block.
- The 7b review includes a search for new bypass inputs.
