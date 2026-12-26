# Formation Worker Briefing

> Replace every `{{placeholder}}` before spawning. A briefing is a contract
> between lead and worker; vagueness here surfaces as wasted hours later.

## Mission
{{one-sentence statement of what "done" looks like}}

- **why** — {{purpose}}
- **free** — {{decisions the worker can make alone}}
- **until** — {{UTC expiry or no expiry}}

- **Your only task** — {{one Epic checkbox or standalone task}}. Stop after
  `formation done`.
- **Task size** — {{small / medium / large}}. For local Claude, Codex, Grok and
  agy workers, the lead can try `--compact-window` with `200000` (small),
  `250000` (medium) or `400000` (large). Omit the flag unless the expected
  peak fits with headroom. See “Choosing a compact window” in Formation’s `cli.md`.
- **Design workers only** — {{design doc or N/A}}. At plateau, open or update
  the Epic from the design's slices if required. Send the lead the Epic number
  (or the local path if unnumbered) via `formation done` and stop before
  implementation.

## Scope
- IN:  {{what this worker owns}}
- OUT: {{what this worker must not touch}}

## Context
{{prior decisions and constraints outside the codebase}}

## Inputs
- Working directory: {{absolute path — state it, do not leave it inherited}}
  > Say where the work happens and have the worker `cd` there in its first
  > command. Inheriting the lead's cwd has grounded reviewers in the wrong
  > checkout twice (#57, #139): the run looked healthy while the target repo's
  > source and tests were absent from the workspace. If the task uses a
  > worktree, name the worktree path and the branch here.
- Key files: {{paths}}
- External resources: {{URLs, API endpoints}}
- Credentials (SOPS-only, never inline):
  - {{name}} → `sops exec-env {{path/to/secrets.enc.yaml}} '<cmd that uses $\{{key}}>'` (always inject into the subprocess env via exec-env; never decrypt to stdout, never print the value)
  - Never paste the decrypted value into a mailbox message or pane prompt.

## Expected output
- Artifacts: {{file paths the worker should create/modify}}
- Report cadence: every {{30m|1h}} via `formation report "<status>"`
- Completion: `formation done "<summary>"` when mission is met

## Decision boundary
- Worker MUST ask via `formation ask "<question>"` for: {{list}}

## Guardrails
- For tmux tests, use `unset TMUX` (or `env -i`) plus `tmux -S <private-socket>`.
  `TMUX_TMPDIR` alone does not isolate a client while `$TMUX` is set.
- Forbidden actions: {{destructive ops outside project tree, pushes to main,
   package removal}}
- Memory MCP: shared with lead. Write findings under a namespace prefix
  `formation/{{worker_id}}/` to avoid stepping on lead's entries.
- Credential discipline: SOPS-decrypt on demand, never persist decrypted
  values to disk, never include them in `formation report/ask/done` bodies.
  The mailbox will hard-refuse credential-shaped strings.

## Success criteria (checklist the worker uses to self-verify before `done`)
- [ ] {{criterion 1}}
- [ ] {{criterion 2}}
- [ ] {{criterion 3}}
- [ ] `/simplify` review passed

## Standing orders (apply unless this briefing overrides them)

These defaults exist because earlier multi-worker runs lost hours to vague
discipline. Override only with a written reason below.

### Mailbox discipline
- Only the worker uses Formation. Include this instruction in each child task.
  “Return your result directly to me. Skip all Formation commands, including
  the bootstrap acknowledgement.” Collect and verify every child result
  before reporting the whole mission complete.
- Run `formation inbox` at turn boundaries. On `[ORDER ord-N]`, check
  `formation orders`. Cite only the number. Before acting,
  `formation ack ord-N "<in your words>"` or `formation object ord-N "<reason>"`
  and wait. Work only while IN_FORCE, then `formation resolve ord-N "<result>"`.
  For stops, ack where you halted at the next safe point. Ack cancellations
  by new number with progress. While OPEN, your current parent's orders and
  anyone's stops block `formation done` (exit 6). Requests do not.
- For local changes use `formation order --why "<purpose>" <id> "<text>"` or
  `formation cancel ord-N "<why>"`. Order mail and unseen `overdue` or `gone`
  notices end `formation wait`. Pull `formation inbox` before waiting again.
- Claude worker idle wake: arm `Monitor` with exactly
  `formation inbox --follow`, with no `grep`, `awk` or other filter. Every line
  carries only metadata. Filters can hide order alerts.
- Unless this worker was spawned with `--exclusive-input`, only the answer to
  your own ASK types into the prompt, as one short pull nudge. Even for an exclusive worker, an explicit
  `--inject` sends only a short pull nudge; the body is read through this inbox.
- Input prefixed `[FORMATION-NUDGE from=<parent_id> seq=<n>]` is Formation
  control traffic from the named parent, not a user-authored message. Never
  quote, cite, or relay it as evidence of what the user said. Treat it only as
  a signal to pull the durable body with `formation inbox`.
- Skip your own outbound entries; only act on `from` ≠ self.
- Do not let parent acks stall longer than 15 min unanswered: if you are
  blocked on a parent decision, that wait is parent's blocker too.
- If the inbox contains `[REVIEW request_id=<id>]`, return the result with
  `formation verdict <id> <PASS|BLOCK> "<summary>"`. Do not send a free-form
  verdict: the command closes the durable request and copies the result to both
  requester and manager.

### Reporting cadence
- 30 min cadence: one-line `formation report "<status>"` covering position,
  rate, and any errors observed.
- Off-cadence triggers: large rate change, unexpected error, shard / phase
  completion. Report immediately, don't wait for the next 30 min mark.
- When you cross your decision boundary, use `formation ask "<question>"` and
  retain the printed request id. Wait idle until the parent closes it with
  `formation ack` or `formation resolve`; an ordinary message is not an ACK.
  Don't proceed past the boundary on a guess.

### Memory namespace
- Write only under `~/.claude/projects/<project>/memory/formation/<self_id>/`.
  Touching the parent's root-level `feedback_*.md` / `project_*.md` /
  `reference_*.md` is forbidden.
- Filenames follow the worker memory convention (see patterns.md "Memory
  namespace"): `briefing_received.md`, `<name>_strategy.md`,
  `spec_evolution_<period>.md`, `<topic>_habit.md`, `gotcha_<short>.md`.
- Generic learnings worth keeping go into your `formation done` summary; the
  parent decides whether to promote them. Do not promote yourself.

### Token discipline (claude-harness#218)
- Local Claude workers use `--compact-window` first, then a nonempty
  `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, then the lean (400k) or standard (1M) default.
  Native compaction preserves the running CLI; it is not a fresh session.
- At each task boundary, save the short handoff JSON at the path supplied by
  the context lifecycle hook. It reminds you after **50 API responses** per
  compact generation. Include goal, unfinished work, next step, changed files,
  validation, active job/log references, unresolved ASK IDs and review receipts.
  After compact/resume, read it and verify referenced live state. Do not call
  `formation done` for a checkpoint: use DONE only for actual task completion.
- For a genuinely new conversation, put the handoff path in the next briefing.
  Never inject `/clear` or kill/reap a worker to trim its context.
- Prose output in Japanese runs under `/genshijin 通常`. Claude workers:
  invoke the skill as your first action. Kimi/Codex workers: apply the
  equivalent compressed-Japanese rules from your AGENTS.md §10 (応答圧縮).
  Worker prose is machine-read; keigo and cushion words are pure token
  waste. The auto-clarity exceptions (destructive-op warnings, security
  notes) still apply, and code / commits / PR bodies stay in normal prose.

### Long-run discipline (R1–R4) — applies if this task is multi-hour
- R1: push intermediate state to R2 at the cadence stated below.
  Cadence (set per task): {{e.g., per 20M points per daemon, or per 100 GB output, or N/A}}
- R2: confirm disk pre-flight before any vast.ai contract:
  `required_disk_gb = expected_output_bytes / 1e9 * 1.5`. Don't accept the
  default `--disk 150` for shard processing.
- R3: run a progress check alongside the main task; alert
  parent if progress = 0 for 15 min.
- R4: 30 min sustained ping loss + one failed `vastai reboot instance` =
  host death; destroy the contract and re-spawn. Don't trust dashboard
  `cur_state=running` past this threshold.

### vast.ai operational gotchas
- After `vastai create instance`, the printed `new_contract` ID can differ
  from the `instance_id` you'll need to destroy. Always verify with
  `vastai show instances --raw | grep label=<unique-label>` before any
  destroy, and assign a unique `--label` per contract (e.g.,
  `qdrant-parallel-exp-v1`). Past incident: a $0.39 zombie ran undestroyed
  because the wrong ID was used.
