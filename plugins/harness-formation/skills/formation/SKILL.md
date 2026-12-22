---
name: formation
version: 0.2.0
description: |
  Spawn a Claude Code, Codex, Kimi, Grok, Antigravity (agy) or Qwen worker in a new tmux pane when
  a task justifies hours of wall time and needs live observability, mid-flight
  redirection, or human-in-the-loop acks. Use this when an ephemeral subagent is
  insufficient: specifically for work where the user wants to tail the worker's
  pane, send follow-up instructions, or approve decisions through the mailbox.
  Claude workers can additionally use Claude Code remote control. Also use
  --cli qwen when the user requests local offload of a short task.
allowed-tools:
  - Bash
  - Read
  - Write
  - Edit
  - AskUserQuestion
---

# formation — peer pane orchestration

A "worker" is a separate Claude Code, Codex, Kimi, Grok, Antigravity or Qwen process running in its own tmux pane,
seeded with a briefing file. Workers are for tasks that earn the cost of a fresh
agent process: **minutes-to-hours of wall time, multi-turn, observable**.

Paradigm comparison:

| | Task tool | formation |
|---|---|---|
| Lifetime | one-shot, returns | persistent pane |
| Observability | result only | user tails the pane live |
| Mid-flight redirect | impossible | `formation msg` |
| Remote decision | no | redirect: `formation msg`; close ASK: `formation ack` / `resolve`; Claude TUI: `/rc formation-<id>` |
| Nesting | shallow | worker can spawn its own |

Prefer Task for quick greps, single-file reads and one-shot research unless the
user requests local Qwen offload.

## When to invoke

Reach for this skill when the user says things like:
- "別pane起こして並列で{{長時間タスク}}やってもらえ"
- "worker spawn して {{briefing}} 渡して"
- "formation で {{task}} 走らせたい"
- "Spark の Qwen に {{task}} を任せたい"
- Anywhere the task description implies "hours of work, I want to go do
  something else and check in later / redirect via phone."

## Prerequisites (verify before first spawn)

1. Running inside tmux (`[[ -n "$TMUX" ]]`). If not, tell the user to attach.
2. `formation` is on PATH (symlink the plugin's `bin/formation` into `~/.local/bin`).
3. Python 3, `jq` and `sops` available. Linux uses `flock` and optionally
   `inotifywait` (from `inotify-tools`). The relay polls every second without it.
   [Local macOS workers](../../README.md#local-workers-on-macos) use system
   Bash 3.2 and Perl's descriptor locks. Formation also checks
   `/opt/homebrew/bin` and `/usr/local/bin` for tmux and jq.

## Epic → task → worker

1. The lead owns **one Epic per multi-task project** in the repository's
   native tracker, with a checkbox for each task.
2. **Delegate each task.** The lead reads only workers' `formation done`
   summaries and PR conclusions to decide acceptance, merge order and
   production cutovers.
3. **One task per worker** means one PR or one verification run. After
   `formation done`, the lead reaps the worker and gives the next task
   to a fresh worker with a short briefing and handoff.
4. **At design plateau**, the design worker (Fable or Opus) follows the
   [Epic admission gate](../../../harness-magi/skills/ultramagi/SKILL.md#epic-admission-gate-before-0)
   to open or update the Epic with the design's invariants, non-goals,
   rollback steps and one checkbox per slice. The worker sends the
   Epic number (or the local path if unnumbered) via `formation done` and
   stops so the lead can assign implementation to a different worker.
5. **On long runs**, the worker writes `HANDOFF.md` at an agreed task boundary
   and stops after `formation done`. The lead splits the remaining work into
   new tasks.

## Invocation flow

### 1. Clarify the briefing with the user

Workers cost hours; a vague briefing wastes them. Ask the user for:
- Mission (one sentence: what does "done" mean)
- Scope IN / OUT
- Decision boundary (what may the worker decide alone? what must it ask?)
- Success criteria checklist

If the user's request is already rich enough, skip straight to writing the
briefing file. Otherwise use `AskUserQuestion` to fill gaps. Prefer writing
the briefing under the current project at `./formation/briefings/<id>.md` so
it's version-controlled with the work.

Template: `templates/briefing.md`, resolved relative to this `SKILL.md`.

### 2. Spawn

```bash
formation spawn [--bypass-sandbox|--sandbox] [--cli claude|codex|kimi|grok|agy|qwen] \
  [--model <model>] [--effort <level>] [--orchestrator] [--account <label>] \
  [--exclusive-input] [--task <label>] [--new-window|--split] \
  [--memory-mib <MiB>] [--compact-window <tokens>] <path/to/briefing.md> [worker_name]
```

Each new worker CLI and its test processes get an 8192 MiB limit by default.
For a larger build, use `formation spawn --memory-mib 12288 brief.md builder`.
On Linux with a usable systemd user scope, cgroup v2 `MemoryMax` covers the
whole worker process tree. Linux falls back to a per-process virtual
address space limit (`RLIMIT_AS`). In that mode, limit test concurrency and
allow room for runtimes that reserve large address ranges, such as WebAssembly.
On macOS, `--memory-mib` overrides `FORMATION_WORKER_MEMORY_MIB` (default
8192). The supervisor sums RSS in the worker's pane tree every
`FORMATION_RSS_INTERVAL_S` seconds (default 1), including children in other
process sessions. The limit is not instantaneous. Excess usage or loss of
monitoring stops that tree. These limits apply to all CLIs, including
split panes. Existing or manually registered panes keep their original limits.

#### Local Qwen offload

When the user asks for local inference or wants to conserve cloud quota, use
`formation spawn --cli qwen brief.md helper` for bounded file edits, log
summaries and offline tests. The optional `formation-qwen` adapter on PATH
must echo the selected address offline with `--endpoint IP:PORT --print-endpoint`
and use `--endpoint IP:PORT [--check] <absolute-briefing>`. Formation checks
readiness before creating a pane, then launches it from the caller's directory
after registering the worker.

Qwen defaults to supernova:8084 over the tailnet (`100.69.47.90:8084`), separate from the loopback-only red-team LLM.
Set `FORMATION_QWEN_ENDPOINT` to override it with a literal `100.64.0.0/10`,
`127.0.0.0/8` or `[::1]` address and a port from 1 to 65535.

Choose a dedicated worktree without secrets. The adapter handles reports,
completion and follow-ups. Use `formation msg helper "…"`, read
`formation inbox` and finish with `formation reap helper`. Check the files
and rerun acceptance tests before committing. The worker uses its own model
and workspace sandbox. Omit `--host`, `--account`, `--model`, `--effort`,
`--compact-window`, `--orchestrator`, `--exclusive-input` and `--bypass-sandbox`.
It has no direct mailbox, Memory MCP or other agent tools.

#### Choosing a compact window

Leave headroom above the expected peak context, including tool output, because
early compaction can force re-reads that erase the savings. The small and
medium starting points are untested on real tasks of those sizes.

| Task size | Typical work | Starting point for `--compact-window` (tokens) |
|---|---|---|
| Small | One file or a small PR with short reads | `200000` |
| Medium | A change across a few files with focused tests | `250000` |
| Large | Design, long runs or many files | `400000` if the peak fits comfortably |
| Any size | Uncertain peak or too little headroom | Leave unset (safe default of 1M for standard Claude without an environment override) |

In a 20-file audit, lean Claude workers [stalled at 120k](../../../../experiments/lean-415/REPORT.md)
(0/3 completed) and finished 3/3 runs at both [250k and 400k](../../../../experiments/lean-415/REPORT_250k.md).
Compared with standard 1M, median weighted session usage fell just 2.50% at
250k (median peak ≈205k) and 1.35% at 400k (median peak ≈367k).

For a local worker, pass `--compact-window` an integer from 100000 to 1000000
tokens without leading zeros. Formation reports the choice and source on
stderr. `--host` and `--orchestrator` reject the flag with exit 2. Without the
flag, only Claude receives a window from Formation.

- **Claude** uses the flag, then a nonempty `CLAUDE_CODE_AUTO_COMPACT_WINDOW`,
  then 400000 tokens for an opt-in lean worker (`FORMATION_CLAUDE_LEAN=1`)
  or 1000000 for a standard worker.
- **Codex** receives `-c model_auto_compact_token_limit=N`. Codex clamps
  the threshold to 90% of its resolved model window when known. This leaves
  model capacity unchanged.
- **Grok** uses `GROK_AUTO_COMPACT_THRESHOLD_PERCENT`. Formation rounds
  `100 × tokens / context_window` down to a whole percent. For example,
  `--compact-window 100000` with a 256000-token window yields 39% (99840
  tokens). The model ID comes from `--model`, `GROK_DEFAULT_MODEL` or
  `[models].default` in `config.toml`, in that order. With a config overlay,
  specify the model explicitly if the environment has no default.
  Formation reads `[model."<id>"].context_window` in `$GROK_HOME/config.toml`
  (Python 3.11+), then `models[id].info.context_window` in `models_cache.json`.
  It pins that model and home (default `~/.grok`) for the launch.
  Formation checks `managed_config.toml` and `requirements.toml` in both
  `/etc/grok` and `$GROK_HOME`. If any file sets `context_window` for the
  selected model, even in a conditional patch, or cannot be read or parsed,
  Formation exits 2 before pane creation. Omit the flag to let Grok handle
  those settings.
  An unknown model or window, a target above capacity, or a result below
  1% also exits 2. A later model switch or catalog update can change the
  number of tokens represented by that percentage.
- **Antigravity (agy)** receives the token count in `AGY_CLI_AUTO_COMPACT_OVERRIDE`.
  Model eligibility and capacity still apply. Check `/context` for the active value.
- **Kimi** refuses the flag with exit 2. In Kimi Code 2.10.1 the ratio needs
  a separate `KIMI_CODE_HOME`, which also relocates login, hooks and sessions.
  Formation leaves the user's profile intact. See the
  [per-CLI checks](../../../../experiments/compact-knobs-415/REPORT.md).

#### Fixed Claude accounts

With `~/.config/harness/claude_accounts.json`, Claude uses `--account <label>`
first, then the `orchestrator` role for `--orchestrator` or `worker` otherwise.
An unassigned role uses the default `~/.claude`. A missing file preserves
the usual single-account launch. Quota never switches a pane's account.
An unknown label, missing directory, missing login marker or `--account`
on another CLI exits 2 before launch. `formation status` shows the selected
label as `[claude@acct-b]`.

Register the existing default login in the JSON file first for capacity
reporting. The [setup guide](../../../../docs/claude_accounts.md) includes
the initial file and the list of shared and private entries.

```bash
formation claude-account init acct-b "$HOME/.claude-acct-b" --role worker
# The owner runs the printed Claude command, uses /login, then exits Claude.
formation claude-account sync-mcp acct-b
formation claude-account list
formation spawn --cli claude --account acct-b brief.md builder
```

The accounts share projects, transcripts, memory, hooks, settings and plugins.

#### Registering a pre-existing pane

When the current tmux pane was not spawned by Formation, or survived an
approved registry reset, register it from inside that pane:

```bash
formation register --cli claude|codex|kimi|grok|agy \
  [--task <label>] [--goal <text>] <id>
```

This command is self-registration only. It requires `$TMUX_PANE` to match both
process-ancestry resolution and a targeted tmux lookup. It fails closed with
exit 2 on a pane mismatch, duplicate ids or panes, inherited `FORMATION_SELF`
mismatch and existing pane identity conflicts, and with exit 8 from a shell
served by a shared Codex daemon (start a hand-launched Codex with
`codex --no-daemon` first) or when `FORMATION_HOME` / `FORMATION_REGISTRY`
point away from the canonical home. Nothing on the pane is changed before
these checks pass. Never substitute untargeted
`tmux display-message -p '#{pane_id}'`; that reports the session's active pane
and can silently register a sibling agent.

Registered panes are always nonexclusive: the row stores
`exclusive_input=false` and the live `@formation_exclusive_input` option is
removed. The row records `relay=DEAD` with
`manual-registration-no-relay`, so delivery uses the zero-keystroke direct
signal fallback. Credential-shaped `--task` or `--goal` metadata is refused
before registry or pane mutation. Registration preserves the existing window
name; locked pane identity remains the routing source of truth. If
`FORMATION_PARENT` and
`FORMATION_PARENT_PANE` are present, register the parent first; both the parent
registry row and locked pane identity must agree. With neither variable,
registration is intentionally `parent=UNROUTABLE` and does not invent a
reverse route. Option-update failure restores every captured option and
appends no row; after fixing the cause, re-run the same id. A different locked
identity remains fail-closed pending inspection and an approved registry reset.
If rollback itself fails, exit 8 reports `PARTIAL REGISTRATION`; inspect the
named pane and registry before retrying.

#### Choosing the CLI (subscription quotas are the constraint)

Claude, Codex, Kimi and Grok have separate weekly caps and reset times.
On 2026-12-18, Codex reached 100% and started spending paid credits.
Kimi had hit its weekly cap while the gauge still showed 8% used.

Use this table as a role guide and fallback. Before spawning any reviewer,
run `formation pick-reviewer` as the registered author. When picking on someone
else's behalf, pass `--author <cli>` for the model that wrote the change.

| Work | CLI | Why |
|---|---|---|
| Long-running **implementation** worker, and the orchestrator of an implementation campaign | **codex** | See below — this is the load-bearing assignment. |
| **Coordination across repos, design, and questioning a premise** | claude | See below. |
| **Large-diff / whole-document review**, full-path traces | kimi | 1M context takes a whole doc or a wide diff in one pass. |
| Cheap **independent verdict** | grok | Use `formation spawn --cli grok` for interactive review or `--no-subagents --max-turns 20` for headless review. |
| **Gemini review** | agy | `formation spawn --cli agy` pins `gemini-4-neon-high` for the `google` family. |

#### What the record shows about Claude vs Codex

Two measured periods, not impressions.

**2026-07-23 to 07-25** ran almost entirely on Codex — eight codex workers, two
kimi, zero claude (archived registry). They were handed bounded issues to finish
end to end (#107, #116, #121, #127, plus #50/#57 in a sweep) and **all six closed
the same day**. The commits were not small: Deja Review Slice 0 landed 6,294
lines across 5 files, the fan-out failure-classification fix 688 lines across 11.
The target was usually magi's own internals — convergence gates, fan-out, schema
preflight — i.e. intricate existing machinery, not greenfield. One of those
workers, `applier-magi`, was spawned explicitly as *the orchestrator of the full
ultramagi loop*. On 2026-07-26 a codex orchestrator ran 4h21m, spawned and reaped
nine workers, routed review briefs to claude/kimi/grok reviewers, and handed off
five merged PRs.

So: **Codex finishes bounded work, sustains long autonomous runs, operates
comfortably inside intricate existing code, and can hold the orchestrator seat.**
Give it a defined entry and exit and it will get there.

Its recorded blind spot is **the context it is itself running in.** #57 and #139
are the same defect twice: `magi_fanout_codex.sh` launched reviewers with the
harness checkout as their working directory, so the target repository's source
and tests were absent from the reviewer's workspace — the review looked healthy
and was grounded in the wrong tree. It surfaced only because a reviewer reported
`schema_grounding_verdict=PARTIAL`. **Therefore: pin the execution context
explicitly in every codex briefing** — worktree path, target repository, and an
instruction to `cd` there first. Do not leave it to be inherited.

Claude's complementary strength is the other half of that: **noticing that a
premise is wrong.** #177 — the dispatcher inferring its chassis from an
environment variable rather than being told — was found by reading a worker's
report and asking why the shape was like that at all; #139 likewise came from
reading a reviewer's verdict rather than from the run itself. Conversely, when a
Claude-authored design was reviewed, it was the **Codex** reviewer that caught its
runtime behaviour (a shell assignment prefix scopes to one simple command, so a
chassis stamp never reached the compound commands it was meant for) after it had
already passed same-family review, an independent coordinator check, and CI.

**Cross-family review stays mandatory.** A same-family panel can share the
author's blind spots. Quota determines which other family reviews the work.

For an explicitly requested `jev-verdict` check, the synthesizer may verify each
finding after the cross-family reviewer responds. Follow the
[Magi adapter contract](../../../harness-magi/skills/dual-magi-review/adapters/jev-verdict.md)
with the trusted `harness-magi-codex` companion. Send TypeSafe only a public,
scrubbed factual claim, evidence and the cited target excerpt. Exclude secrets,
personal information and unpublished patient data. Flag `UNSUPPORTED` as
**要再確認**, keep `UNKNOWN` for ordinary review and retain every finding.
Jev cannot replace the reviewer, issue `formation verdict` or close a request.

For a Claude-authored change, choose the reviewer by live quota and pass the
result to `spawn`. Address the review request to the new worker's **id**.

```bash
pick="$(formation pick-reviewer --author claude)" &&
  formation spawn --cli "$pick" review.md design-reviewer &&
  formation review-request design-reviewer "Review the design revision in review.md"
```

The picker uses Python 3 and calls `capacity-oracle reviewer`. Unregistered
leads must pass `--author`. Registered authors can omit it to use their own CLI.
For a spawned agy author, the picker uses the registered `model_family` even
with `--author agy`. Gemini maps to `agy`, Claude to `claude` and GPT to
`codex` for the oracle, JSON author and fallback. A different explicit
`--author` selects that provider. Older and manually registered agy rows
without this field default to Gemini. For an unrecognized model the picker
requires an explicit provider, such as `--author claude` for a Claude model.
`--author claude@acct-a` uses the Claude family. All Claude accounts are
Anthropic, including Claude models running under agy. For a pick such as
`claude@acct-b`, follow the hint on stderr and run
`formation spawn --cli claude --account acct-b review.md reviewer`.
`--count N` requests up to N reviewers, one provider per line. `--json` preserves
successful oracle output and reports the actual choice in `pick` on fallback.
If no reviewer clears the quota floor, Formation warns with `used_percent`
and chooses the other family with the most measured headroom. If measurements
are unavailable or the oracle times out after 10 seconds, it warns and picks
Codex for Claude or Gemini authors, Claude for Codex, Kimi or Grok authors.

Before a large fan-out, check `capacity-oracle headroom` and
`capacity-oracle recommend`. `capacity-oracle substitute` diverts work only
when the preferred provider drops below its floor.

- **Claude and Codex default to full permission/sandbox bypass** so an
  autonomous peer has the authority needed to finish its briefing. Safety is
  enforced by the Formation harness: scoped briefing and decision boundaries,
  credential refusal, mailbox/audit trails, stop conditions, and review gates.
  `--sandbox` selects normal approval for Claude. Codex refuses `--sandbox`
  with exit 2 before cache preflight or pane creation, even when combined
  with `--bypass-sandbox`. Its `workspace-write` sandbox blocks the tmux socket
  needed to prove pane identity, so `formation report` and `formation done`
  would exit 8 (#370). If sandboxing is required, do not retry without it.
  Flags go before the briefing.
- **Kimi (`--cli kimi`)** launches the Kimi Code TUI with `--auto` (fully
  autonomous); `--sandbox` picks the softer `-y` (auto-approve tools, may still
  ask). Kimi has no CLI-level sandbox — its safety layer is the always-on
  harness-kimi bash guard, so a kimi worker's shell is intercepted regardless of
  flag. The seed briefing is injected into the TUI (Kimi has no positional
  prompt arg). Coordinate via `formation msg`/tmux (Kimi has no `/remote-control`).
  The offload target from `capacity-oracle substitute` (`k3`) lands here.
- **Grok (`--cli grok`)** launches the interactive TUI with
  `--no-leader --always-approve --sandbox disabled`. Each worker keeps tool
  shells in its own pane's process tree. The bootstrap is one positional
  prompt, and `--model` maps to `-m`. Install the native Bash guard using
  `install-grok-hooks.sh` before launching an autonomous worker.
  Grok 1.0.112's Linux workspace sandbox hides the tmux socket required by
  `formation whoami` and blocks writes to `~/.formation`. Formation refuses
  `--sandbox` with exit 2 before creating a pane or registry entry, even
  alongside `--bypass-sandbox` (#378). If isolation is required, stop there.
- **Antigravity (`--cli agy`)** launches `agy --no-server --dangerously-skip-permissions`
  with a single `-i` bootstrap after registration. The embedded server keeps
  `run_command` under the worker pane so `formation whoami` can prove its identity.
  The worker starts in the caller's directory with the spawning Formation on
  PATH. Install and verify the [agy hooks](../../../../docs/agy_hooks.md) first.
  Use trusted briefings only. Tool requests run without permission prompts.
  On first use, check the pane for agy's folder trust dialog. Verify the
  directory before confirming. The relay can be ready while agy awaits trust.
  Formation refuses `--sandbox` with exit 2 before creating a pane or registry
  entry, even with `--bypass-sandbox`. Access to tmux and the mailbox is
  unverified in that mode.
  - The default is `--model gemini-4-neon-high`. An explicit `--model` overrides
    it. Spawn records the family from the model name (`gemini-*`, `claude-*`
    or `gpt-*`) and warns on stderr for non-Gemini models. A reviewer pick
    of `agy` means Gemini. Keep that default for a Google review.
  - Optional `--effort` accepts `none`, `low`, `medium`, `high`, `xhigh` or `max`.
    Without it, agy uses its own effort setting.
- Other CLIs inherit their default model unless you pass `--model` or select
  a Claude orchestrator tier below.
- `--orchestrator` (claude workers, no explicit `--model`): asks `capacity-oracle
  orchestrator-model --weight-class heavy` for an authoritative admission
  decision and Claude tier. It launches only when the oracle exits zero with
  `admitted=true` and model **opus** or **fable**. Quota refusal, a missing
  oracle, and missing/malformed/non-official output all fail closed before pane,
  process, or registry mutation. The refusal notice includes measured headroom
  and the stable reason code. A running session can't switch its own model, so
  this is how you safely launch a *peer* orchestrator on the right tier.
- **Placement defaults to a new tmux window** (isolates the worker's SessionStart
  window-rename from the parent — the ember-tanuki incident); pass `--split` for
  the old split-pane behavior. Claude and Kimi receive a pasted bootstrap.
  Codex and Grok receive it as a positional prompt. agy uses `-i`.
- Registers the worker in `~/.formation/formation/registry.jsonl`.
- `--exclusive-input` is an explicit promise that no human or other sender
  will type into this worker's prompt concurrently. It records
  `exclusive_input=true` in the registry and
  `@formation_exclusive_input=1` on the pane. Without that spawn contract,
  `--inject` is refused after the durable row is appended and signaled.
- `FORMATION_SELF=<name>` and `FORMATION_PARENT=<parent_id>` are exported into
  the worker's pane env; the worker uses those to address the parent.
- **The environment is a claim, the pane is the proof (#335):** a Codex TUI
  normally attaches to one per-user app-server daemon, and every tool shell and
  hook of a later session then inherits the first session's `FORMATION_SELF`,
  `FORMATION_PARENT`, `FORMATION_PARENT_PANE`, `FORMATION_SESSION_ID` and
  `TMUX_PANE`. `formation spawn --cli codex` therefore starts Codex with
  `--no-daemon` (one in-process server per worker), and everything that acts as
  the caller runs an identity gate first, in its own shell: every `formation`
  local identity-consuming verb, `mailbox-send`, the goal
  statusline, the PR receipt hook and `formation-window-status --task`.
  - **Threat model.** The gate stops accidental wrong identity: an environment
    inherited from the shared daemon, a lost registry row, a stale variable.
    It is not a boundary against a worker that deliberately evades it; the
    mailbox is a plain file every worker can append to.
  - The gate has four outcomes, shown by `formation whoami` as `context=`:
    - `operator`: no tmux server is an ancestor of the shell (cron, a plain
      terminal, a job reparented to init). The environment applies. `$TMUX`
      unset is not taken at its word (#400): a worker ran
      `env -i FORMATION_SELF=<parent> formation msg ...` after an exit-8
      refusal and was served as an operator. With `$TMUX` unset the gate still
      walks the ancestry; if it reaches a tmux server it recovers the socket
      (the server's own listening sockets, so `-S` / `-L` servers too, else
      the per-user socket directory, each checked against the server's pid)
      and runs the normal pane proof, or refuses with exit 8 if no socket
      answers. This socket recovery uses Linux `/proc`. On macOS the gate
      checks the server PID, live pane PID, actual parent chain and
      `os.getsid()` values. A missing `TMUX` inside tmux or a conflicting
      `TMUX_PANE` gives exit 8.
      A worker's double-forked job that lost its pane looks the same, so a
      claim to a **registered** id (a row in the local or remote registry),
      through `FORMATION_SELF`, `MAILBOX_FROM` or `--from`, gets exit 8 here
      (#405). The operator overrides it on the command line:
      `formation --operator <command> ...` or `mailbox-send --operator ...`.
      There is no environment variable for it, because a detached job would
      inherit one. Unregistered ids (a cron or headless lead) need no flag.
      The flag has no effect in a pane. An agent never uses it.
    - `worker`: the caller's pane is proven and the registry has a row for
      that pane with the pane's lock. Identity, parent, parent pane and session
      id are all taken from that row; the environment's values are discarded
      together.
    - `pane`: the proven pane has an identity lock but nothing says it is a
      worker (a hook-named lead, an ordinary named CLI pane). The caller acts
      as that lock and nothing else.
    - `lead`: the proven pane has no identity lock at all (a plain shell
      pane). `FORMATION_SELF=<id>` and `--from` apply.
  - `report`, `ask` and `done` require `context=worker` and a parent ID in
    the worker's registry row. An unproven sender or missing parent gets
    exit 8 before any mailbox row or ASK event. A registered parent ID
    without a pane still supports pull-only delivery.
  - For explicit `msg`, a caller carrying worker parent or session variables
    needs a matching worker registration. A target that matches a stale
    inherited parent also gets exit 8 when the registry names another parent.
  - In `worker` and `pane` a contradicting `FORMATION_SELF` is overridden,
    named on stderr and tagged on each row sent
    (`identity_note: "env-claimed:<claimed id>"`), and `mailbox-send --from
    <other>` is refused. Workers never prefix `FORMATION_SELF=` by hand.
    **The `FORMATION_SELF` recovery path works only from a pane without an
    identity lock or from a real terminal outside tmux.** A shell inside a
    locked pane that drops `$TMUX` (`env -i`, `env -u TMUX`) is not outside
    tmux (#400).
  - `pane` and `lead` are findings, never what is left over when a lookup
    fails. They need the registry to parse and to be a list of worker rows, no
    row for this pane and no spawn marker on the pane. In every context one id
    belongs to one pane: a lock that is registered to another pane as well is
    refused (`formation spawn` also refuses to add a second row for a name or
    pane that was registered while it was starting, and closes its pane).
  - Refused with exit 8, nothing sent or read, for every CLI type:
    - `$TMUX` is set and no pane can be established: the process table or the
      tmux server cannot be read, or no pane's own process is an ancestor of
      the shell (an orphaned background job, a wrapper that breaks the process
      chain);
    - the pane is reached through two or more foreign process sessions (the
      shared Codex daemon);
    - the pane's lock cannot be read; the registry is unreadable or not a
      list of worker rows; the pane is a worker pane (spawn marker, or a row
      for the pane under another id) without its matching row; the lock is
      registered to another pane. After an approved registry reset, register
      the pane again;
    - a missing registry file: only standalone `mailbox-send` refuses on it.
      `formation` itself creates an empty registry at start-up (that is the
      bootstrap for the first `register` / `spawn`), so there "missing"
      behaves as "empty": an unlocked pane is a lead, a locked pane acts as
      its lock, and a pane with a spawn marker is still refused. Protection
      against a lost row rests on the spawn marker and the lock, not on the
      file's absence;
    - the caller is in a pane and `FORMATION_HOME` / `FORMATION_REGISTRY` point
      away from the canonical home (a stale variable). The gate reads the
      registry under the home directory from the account database.
    A refused Codex worker cannot be repaired in place: `formation reap` it
    and spawn it again. A hand-launched Codex must be started with
    `codex --no-daemon` before `formation register`.
  - **How the pane is proven.** From the process table: a pane counts when its
    own process is an ancestor of the caller. There is no controlling-terminal
    fallback (#216's was removed). A shell that dropped `$TMUX` inside a pane
    is proven through the ancestor tmux server (#400). Not detected: a shell
    under a tmux server the variable does not name, and a detached job whose
    parent died so it was reparented to init with `$TMUX` dropped: it has no
    tmux ancestor left and lands as an operator, where it can claim only an
    unregistered id (#405). The proof runs once per command.
  - **What the session count shows, and what it does not.** A CLI that owns the
    pane gives a tool call at most one process session of its own; Codex's
    shared daemon adds its own sessions, so two or more foreign sessions
    between the caller and the pane are refused. This rejects the shared
    daemon as it exists in codex-cli 0.167. It is a property of the path, not
    an attribution proof: a shared server that served several panes while
    adding only one session would pass. That residual is why spawn removes the
    shared server with `--no-daemon` instead of relying on the count.
  - Detached jobs: a job with one extra session of its own (`setsid` once,
    `nohup` with the parent alive) still passes. A job behind two sessions, or
    one whose parent has died, is refused; it hands its result to the worker's
    own shell, which reports. The same applies to a `codex exec` child of
    another CLI's tool shell.
  - `formation whoami [--pane]` is the supported way for an agent to ask who
    it is. Do not read `$TMUX_PANE` or `$FORMATION_SELF` for that.
  - The Codex SessionStart hook assigns no identity from a daemon-served
    session; it tells the session to use the identity in its bootstrap message.
  - **Test fixtures.** A test cannot use the canonical home.
    `FORMATION_TEST_FIXTURE=1` together with an explicit `FORMATION_HOME`
    makes the gate read that fixture's registry.
    `FORMATION_TEST_OPERATOR=1` (only with a fixture) lets a test's driver
    process, which talks to the fixture's tmux server or a stub from outside
    its panes, count as an operator. They are a convenience for tests that run
    from a worker's pane. They are not isolation and not a security control: a
    fixture that points at live state reaches it.
- **Pane visibility (#93)**: the worker window gets a `pane-border-status`
  strip showing `<locked-id> · <task> — <live-status>` — blue for claude,
  orange for codex, magenta for kimi, green for grok and red for agy, plus a
  `🔒sandbox` marker on the rare non-bypass workers (bypass is the de facto
  universal mode, so marking it would carry no signal) — and
  `formation report/done` update the strip's status suffix live. The task label is `--task` if given, else the briefing
  basename. Claude workers additionally pin `🎯 <goal>` in a statusline under
  the prompt box (goal = first content line under `## Mission` in the
  briefing) and get the same goal appended to their system prompt, both
  injected per-launch via `--settings`/`--append-system-prompt` so the user's
  global `settings.json` is untouched. Bypass claude workers also load the
  red-accent `formation-bypass` theme (installed idempotently to
  `~/.claude/themes/`) as a "no guardrails here" light.
- **Auto-starts a mailbox relay daemon** (`lib/mailbox_relay.sh`) in the
  background that watches `~/.formation/mailbox/log.jsonl` via inotify and
  sets `@formation_mail_pending` and a display signal for new entries addressed
  to this worker. It sends zero keystrokes into the worker prompt; the worker
  pulls the durable body with `formation inbox`. The relay
  pid is recorded at `~/.formation/formation/<name>.relay_pid`; logs at
  `/tmp/formation_relay_<name>.log`.

### 3. Supervise

```bash
formation status          # all workers: task, age, last mailbox report (or last pane line)
formation integration-audit --repo OWNER/REPO  # read-only reconciliation of work, PRs and issues
formation registry-check  # read-only: each registry row vs live panes (ok | stale_dead_pane | stale_pane_reused)
formation registry-prune --stale [--apply]   # remove only stale rows; dry run without --apply
formation inbox           # reports addressed to you
formation inbox --history # last 50 addressed rows; does not move the unread cursor
formation msg <id> "<x>"  # send instruction to worker
formation msg --inject <id> "<x>" # exclusive worker only; short pull nudge
formation ack <request-id> ["summary"]
formation resolve <request-id> "<summary>"
formation ack-done <done-id>  # after acting on a DONE; reading the inbox does not close it
formation requests-compact [--dry-run]  # shrink the ASK event log; keeps every request
formation pick-reviewer [--author <cli>] [--count N] [--json]
formation review-request <reviewer-id> "<subject>"
formation verdict <review-id> <PASS|BLOCK> "<summary>"
formation reviews --stale-minutes <N>
formation reap <id>       # stop relay daemon, close pane, drop registry row
```

For `report`, `done`, `ask`, `msg`, `ack`, `resolve`, `review-request` and
`verdict`, use `-h` or `--help` to print usage without sending (exit 0).
An empty body, a lone option or a body starting with `--` gives a usage
error (exit 2). Put `--` immediately before the body to send option-like
text literally, as in `formation msg <id> -- "--help"`. Omitting the
optional `ack` summary still sends the default acknowledgement.

**DONE needs its own acknowledgement (#274).** `formation done` records a
pending completion bound to that mailbox row. Reading the inbox moves the
cursor and clears the badge, but the DONE stays listed as
`!! DONE_UNACKED id=done-<seq>-<checksum>` in `formation inbox` and
`formation status` until its parent runs `formation ack-done <done-id>`.
Acknowledge it after you have acted on the completion. Newer mail never clears
it, repeats change nothing, and the worker gets no message. Reaping a worker as
its parent also closes the DONEs of that worker session and prints their ids.
If a DONE cannot be recorded, `formation inbox` prints the mail, exits 1 and
leaves it unread.

`[PANE CLOSED]` in `formation status` marks a registry row whose pane is gone
without a reap. The text after it is the last report, not a current state.

#### Status text is not state (#288)

The end of a `formation status` line is the worker's **last report string**. A
worker that reported "waiting for ACK on X" shows that text until it reports
again, even after every ACK for X has arrived. Never derive a pending, granted
or released state from it, and never repeat it on a timer as if it were current.

To follow a request between workers, such as a temporary claim on some files,
give it an ID that is never reused. Start each message's first line with
`LEASE <id>`, `ACK <id>` or `RELEASE <id>`, sent with `formation msg`. Then
decide from the mailbox rows for that exact ID, sender and recipient:

<!-- lease-state:begin (run by tests/test_lease_state_runbook.sh) -->
```bash
# lease_state <id> <requester> <writer>...  ->  RELEASED | ACKED | ACK_WAIT | UNKNOWN
lease_state() {
  local log="${FORMATION_MAILBOX:-${FORMATION_HOME:-$HOME/.formation}/mailbox/log.jsonl}"
  local id="$1" requester="$2" state; shift 2
  state="$(jq -Rnr --arg id "$id" --arg req "$requester" '
    $ARGS.positional as $writers
    | [inputs | fromjson? | objects | select(.body | type == "string")
       | . + {w: (.body | split("\n")[0] | split(" "))} | select(.w[1] == $id)] as $rows
    | def sent($word): [$rows[] | select(.w[0] == $word and .from == $req) | .to];
      [$rows[] | select(.w[0] == "ACK" and .to == $req) | .from] as $acks
    | if ($writers | length) == 0 or ($writers - sent("LEASE")) != [] then "UNKNOWN"
      elif ($writers - sent("RELEASE")) == [] then "RELEASED"
      elif ($writers - $acks) == [] then "ACKED"
      else "ACK_WAIT" end
  ' "$log" --args "$@" 2>/dev/null)" || state=UNKNOWN
  echo "$state"
}
```
<!-- lease-state:end -->

Send `LEASE` and `RELEASE` to every writer. `UNKNOWN` means the monitor cannot
read the mailbox or does not find a request row for each writer (retention trims
old rows). Report `UNKNOWN` as is, never as `ACK_WAIT`.
An ACKED claim only lets its holder edit those files. It is not a review
verdict (`formation verdict`) and not permission to merge or publish.

`requests-compact` never runs by itself. It keeps the latest valid event of
every request, open or closed, so authorization and repeated `ack` / `resolve`
behave as before. It first saves the whole log to
`$FORMATION_HOME/requests/archive/events_precompact_<time>_<random>.jsonl.gz`; these
archives are never pruned. Superseded and malformed rows remain only there.
It does not touch the mailbox, whose retention is separate.

When `formation status` or a `formation-relay` message shows `[APPROVAL]`,
inspect the named worker pane. Known Codex trust and approval dialogs,
Claude tool approvals and Kimi confirmations can block a worker before
it can ask. The alert is advisory. Never send blind keystrokes or infer
approval from it. The relay sends one notice per visible dialog class,
and can alert again after the dialog clears.

### Optional mail nudge and window-list presentation

The normal mailbox signal remains badge-only and sends zero prompt
keystrokes. `formation-mail-nudge` is an exceptional opt-in sweep/watcher for
spawned workers whose latest registry row **and** live pane both carry the
`--exclusive-input` contract. After the configured stale and snapshot-idle
periods it calls the shared `mailbox_inject_nudge` / `tmux_send_submit` path
once for that sequence and reports `receipt unconfirmed`; it never injects the
mailbox body or retries the child prompt. Only a badge clear/advance or a later
durable row from the canonical worker counts as effect; a pane repaint does
not. If neither is observable after the verification interval, it appends one
fixed-metadata alert to the recorded parent and uses the existing zero-keystroke signal path.
A missing/mismatched legacy parent route is visible and never guessed.
After `FORMATION_MAIL_NUDGE_NO_ATTEMPT_ALERT` seconds (default 300),
`nonexclusive` and `registry-route-invalid` still require inspection.
With both exclusive checks and a valid parent route, an advancing activity
timer or a recent report from that worker after the pending sequence defers
`idle-never-stable`. Without either signal the parent receives one informational
notice per worker and pane until the badge clears, even if its number rises.
This path sends no prompt keystrokes and never marks mail as read.

Use `formation-mail-nudge --dry-run` before a one-shot run or `--watch`.
Neither plugin install nor spawn starts it. Persistent operation requires an
explicit `install-formation-mail-nudge-service install`; its uninstall command
archives the namespaced unit/state. The service installer resolves the
canonical checkout and never records a disposable worktree.

`formation-window-status status` is read-only. Its explicit `apply` journals
the same tmux server's exact global-format and changed-pane preimages;
`--arrange` is separately opt-in. `revert` restores the journal when safe.
The mail-nudge watcher, when running, re-applies the window format for a tmux
server that has no journal (server restarts drop tmux global options, #283);
an explicit `revert` leaves a per-server marker that suppresses this until the
next `apply` or server restart.

Whenever you return to idle in the lead pane, call `formation inbox` before
continuing — the worker may have asked a question or reported completion.

### Unread-mail hooks for the parent/orchestrator loop

Two zero-keystroke Claude hooks keep a busy or stopping orchestrator from
missing durable mail (they complement, not replace, the pull rail above):

- `mailbox_unread_advisor.sh` (UserPromptSubmit / SessionStart / PostToolUse)
  injects the unread count as context. The PostToolUse path surfaces new mail
  at the next tool boundary during a long autonomous turn; it probes at most
  every `FORMATION_MAILBOX_ADVISOR_PROBE_INTERVAL` seconds (default 20).
- `mailbox_unread_stop_gate.sh` (Stop) blocks a turn from ending with unread
  mail exactly once per max sequence, with a readable reason (#273). Loop-safe:
  `stop_hook_active` always allows, and the block record is written before
  emitting. Kill switch: `FORMATION_MAILBOX_STOP_GATE_DISABLE=1`.

Both fail open silently when the `formation` CLI or a mailbox identity is
absent. These hooks close the busy-turn and turn-end gaps; the fully idle gap
is closed by the Monitor rail below.

### Idle-wake rail: arm a mailbox Monitor before going idle (#282)

A fully idle Claude parent gets no new turn from a mailbox badge. The
event-driven wake uses the Claude `Monitor` tool plus
`formation inbox --follow`, which streams one bounded metadata line per batch of new
addressed mailbox rows (single-row metadata or batch count/maximum sequence —
never the body), touches
neither cursor nor badge, and rides the same inotify+timeout discipline as the
relay. Each emitted line becomes a task notification that starts a turn even
while the session is idle — zero keystrokes into any pane, and the event is
machine-tagged as a notification, never as user speech.

**A Claude lead/orchestrator that spawns workers MUST arm this once, right
after the first spawn:**

```
Monitor({
  command: "formation inbox --follow",
  description: "formation mailbox (self)",
  persistent: true, timeout_ms: 3600000
})
```

**Arm it unfiltered, workers included.** Never pipe `--follow` through
`grep`/`awk`: every line is already a doorbell, and the body (where PASS/BLOCK,
ASK text and so on live) is never in the stream, so a body-word filter can
match nothing and the wake silently dies (#390: a worker missed a PASS verdict
this way, twice in one session). Each single-row line carries
`kind=<ASK|VERDICT|RESOLVE|DONE|REVIEW|...|MSG>` and, for verdicts,
`verdict=<PASS|BLOCK>`; batch lines carry `kinds=` / `verdicts=`. They come
only from the CLI's leading `[KIND ...]` marker, bounded to `[A-Z-]`, so they
are routing hints, not trusted content.

Rows already pending at arm time collapse into one `pending=N` startup event,
so arming late cannot silently skip mail. On wake, pull with
`formation inbox` as usual — the event line is only a doorbell. Stop it with
`TaskStop` when the last worker is reaped. Codex leads have no Monitor tool;
they remain covered by badge + hooks only, so prefer a Claude lead for
long-running supervision.

Keep one Monitor per lead, not one per worker. After a notification, drain the
inbox once and act on the batch. Do not interleave unchanged `formation status`,
`formation inbox` or `capture-pane` polling while the Monitor is armed. A user
status request, a stalled job, or a required verification is still a reason to
inspect current state. ASK/DONE messages remain in the inbox until the normal
pull consumes them; batching does not acknowledge an ASK or a DONE.

The stream does not depend on the worker's relay: it reads the mailbox from the
parent's side, so a DONE from a worker with `relay=DEAD` still arrives (#273).
Its start line also carries `unacked DONE=N`, so a restarted stream still shows
completions that were read but not acknowledged. While tmux is reachable it prints one line when a child's pane
closes without a reap, within about 30 seconds.

### 4. Worker-side (what the worker pane should do)

Drop these patterns into the briefing so the worker knows its own protocol:

- Every ~30 min or at logical checkpoints:
  `formation report "<1-line status>"`
- When a decision exceeds its boundary:
  `formation ask "<question>"` — creates a durable opaque request id, marks
  the worker `WAITING_PARENT`, writes the ASK to the lead's mailbox, and
  non-destructively signals the parent pane recorded at spawn.
  Use `--next-state READY_TO_MERGE` (or another uppercase state) when a
  resolution should transition somewhere other than `RUNNING`. The lead must
  close it with `formation ack <request-id> [summary]` or
  `formation resolve <request-id> <summary>`; an ordinary `formation msg`
  does not clear the ASK. ACK/resolution returns through the normal
  zero-keystroke mailbox relay.
- Parent authorization uses the exact `parent_id` captured by the ASK. If a
  tmux/server recovery changes the lead's fallback identity, the local
  operator can recover without weakening the gate:
  `FORMATION_SELF=<original-parent-id> formation ack <request-id> <summary>`.
  Outside tmux, add `--operator` (`formation --operator ack ...`) if that id
  has a registry row (#405).
  Run this from a plain shell pane without an identity lock, or from a real
  terminal outside tmux (dropping `$TMUX` inside a pane does not count, #400).
  In a pane with an identity lock (a worker, a registered lead, a hook-named
  lead) the claim is overridden with a warning and the ack is judged as that
  pane's own identity.
  Use `formation status`, whose sticky ASK row remains caller-independent and
  shows both `request=` and the stored `parent=` id. Do not treat `lead` as a
  wildcard.
- Before spawning a reviewer for your own work, run `formation pick-reviewer`.
  Use `--cli claude --account <label>` for `claude@<label>` and
  `--cli <provider>` for the other results.
  Send the assignment to the worker id with
  `formation review-request <reviewer-id> "<subject>"`. The reviewer must
  answer with `formation verdict <review-id> <PASS|BLOCK> "<summary>"`.
  Formation copies the verdict to both requester and manager. A free-form
  report does not close the review request; unresolved work remains visible
  through `formation reviews --stale-minutes <N>`.
- **Reading the delivery line. Never re-send on the strength of it.** Every
  `msg` / `report` / `done` / `ask` prints one of four outcomes. Three of them
  mean the send is finished and the body is durable either way — a re-send only
  duplicates a long verdict and forces the recipient to de-duplicate it:

  | Output | Meaning | Your move |
  |---|---|---|
  | `signal=relay-owned … receipt=unconfirmed recipient_activity=unknown` | The recipient's relay owns the badge write. The row is durable, but inbox read is not proven. | Do not re-send. If urgent, inspect status or the explicit stall watcher. |
  | `signal=sent-directly … receipt=unconfirmed recipient_activity=unknown` | The sender set the badge itself. The row is durable, but inbox read is not proven. | Do not re-send. If urgent, inspect status or the explicit stall watcher. |
  | `signal=unavailable … receipt=unconfirmed recipient_activity=unknown … pull required` | No usable route. The row is durable; the recipient will see it when it reads its inbox. | Tell a human if it was urgent. Do not re-send. |
  | `FAILED (exit 4): receipt=unconfirmed recipient_activity=unknown` | The pane could not be signaled. Row still durable, but no badge appears. | Report the failure. Do not re-send the body. |

  If you believe a message was lost, check `formation inbox --history` or ask
  the recipient — do not put the same body in the mailbox twice.
- On completion:
  `formation done "<summary>"` — durable mailbox append, a pending completion
  that the parent closes with `formation ack-done`, and the same
  zero-keystroke parent signal. `formation report` uses this route too.
  Spawn resolves the parent pane from process ancestry only (the
  controlling-TTY fallback of #216 was removed in #335); it never trusts a
  possibly inherited `TMUX_PANE`. Without a proven pane carrying a
  valid locked/legacy identity or an explicit `FORMATION_SELF`, it refuses to
  create an unaddressable worker. `formation status` shows legacy missing
  routes as `parent=UNROUTABLE`; from the intended parent pane,
  `formation repair-parent <worker_id>` repairs one unambiguous null row
  only when the target child pane is live and still owns that worker identity.
  It synchronizes the child pane's parent options and the registry row, writes
  persistent Sanada preimages first, rolls pane options back on failure, and
  prints the recovery path. Closed/recycled panes and mismatched non-null
  routes are refused; an already exact pane+row pair is a no-op.
  If `report` / `done` / `ask` / `ack` / `resolve` exits `4`, its row or
  semantic transition is already durable but a known pane could not be
  signaled. Do not automatically resend `report` or `done` (that would append
  duplicates); the recipient will still pull the row with `formation inbox`.
  A missing or unverified pane route degrades to pull-only exit `0` with
  `signal=unavailable`.

### Spawn a worker on host 2

From a named parent pane on host 1, run
`formation spawn --host <label> [--cli claude|codex] <briefing.md> <id>`.
Host 1 owns the registry and mailbox. The parent needs a verified locked or
legacy pane identity and the canonical mailbox, request and review stores.
The id is required, starts with a letter or digit and contains at most 64 ASCII letters,
digits, hyphens or underscores. Closed ids stay reserved.

Both remote spawn and manual registration refuse an id with an open ASK,
an open review in any role (requester, manager or reviewer), a live mailbox
relay (starting or ready), or children in the local or active remote registry.
Resolve the old work first. Keep the mailbox at `$FORMATION_HOME/mailbox/log.jsonl`,
requests at `$FORMATION_HOME/requests/events.jsonl` and reviews at
`$FORMATION_HOME/reviews/events.jsonl`. Overriding these stores with other
paths gives exit 8. Registration and the final spawn check allow up to ten
seconds per lock wait and 30 seconds of lock waits in total. SSH time is separate.

#### Prepare host 2

Follow the [macOS setup and owner checklist](../../docs/remote-macos.md)
before the first spawn. Host 1 needs non-interactive SSH to run the helper
on host 2. Give the return path a separate SSH alias and a dedicated key
restricted on host 1 to `formation remote-ingest`. Use that alias for
`back`. Test the two scripts with `/bin/bash tests/test_remote_portable.sh`
from the Formation plugin directory. It uses a private tmux server and fake SSH.

On host 1, put one entry per label in
`$FORMATION_HOME/formation/remote_hosts.json`. Replace the
placeholders with SSH destinations and absolute paths. Keep secrets out of
this file.

```json
{
  "<label>": {
    "ssh": "<destination for host 2>",
    "back": "<destination for host 1>",
    "helper": "/absolute/path/to/formation-remote-pane.sh",
    "client": "/absolute/path/to/formation-remote.sh",
    "tmux": "/absolute/path/to/tmux",
    "ingest": "/absolute/path/to/formation",
    "cwd": "/absolute/path/to/work"
  }
}
```

`ingest` is host 1's executable. The other paths are on host 2. Only `cwd`
is optional. Labels match `[a-z0-9][a-z0-9-]{0,62}`. SSH destinations start
with an ASCII letter or digit and can also contain `._@-` (253 characters
maximum). Paths start with `/` and use ASCII letters, digits and `._/@+-`
(1024 characters maximum).

On host 2, place both scripts from `bin/` at the configured paths and make
the client executable. Use Bash 3.2 or later, stock Perl and tmux >= 3.2 at
an absolute path. Start the tmux server from a GUI session so the CLI can
access its login credentials. Log in to the CLI, pre-trust the working
directory and verify the CLI is on the login shell's PATH before spawning.
The launcher uses `/bin/zsh -l`, falling back to `/bin/bash -l`. It keeps the
login PATH and resets zsh options before running the CLI so arguments such
as `--model '=sh'` reach the CLI literally.

The helper copies the checked briefing (1–262144 bytes, no NUL) and opens
a waiting pane in `formation-<id>`. Host 1 registers it before releasing the
launcher. No prompt keystrokes are sent. Both CLIs default to permission
bypass. Claude accepts `--sandbox` for normal approvals. Codex runs with
`--no-daemon` and refuses `--sandbox`. Use `--model` for either and `--effort`
for Codex. Remote workers have no memory limit. `--memory-mib`,
`--compact-window`, `--split`, `--orchestrator`, `--exclusive-input` and
`--task` are refused.

Host 2 stores one mode-0600 token under `~/.formation-remote/s/<uuid>/`
and the briefing under `~/.formation-remote/b/`. A nonempty
`FORMATION_REMOTE_DIR` puts `formation-remote.sh` in proof mode. It ignores
`FORMATION_REMOTE_TOKEN` and verifies process ancestry, process sessions,
the pane's locked id and spawn UUID, the tmux server pid and the matching
claim before reading the token. Proof failure exits 8 before SSH. In the
worker pane, use `"$FORMATION_REMOTE_CLIENT" report "<text>"` or
`"$FORMATION_REMOTE_CLIENT" done "<summary>"`. Each attempt streams the
same frame through a pipe.

#### Read mail and ask the parent

Run the configured client inside the spawned pane on host 2. Both commands
require proof mode. A manual client exits 2 before sending a frame.

```bash
"$FORMATION_REMOTE_CLIENT" inbox
"$FORMATION_REMOTE_CLIENT" ask "<question>"
```

Run `inbox` after each report and while waiting. One call prints one page
of up to 50 rows, normally at most 32 KiB. A first body over 24 KiB is
truncated with its original byte count and sequence number. Run `inbox`
again on `(more unread: run inbox again)`. `(empty)` means no new mail.
The cursor lives on host 2 under `s/<uuid>/cursor` and advances only after
successful output. An ambiguous read exits 75 and is safe to retry. A failed
write or concurrent read can show a row twice.

`ask` accepts a UTF-8 question of 1–65536 bytes and prints the request id.
Credential-like questions are refused with exit 3. Wait for an `[ACK …]` or
`[RESOLVE …]` row with that id. Automatic retries keep the same id and repair
a missing ASK row even if the parent already answered. A new invocation creates
a new request. If a send exits 4 or 75, follow the delivery guidance below
and avoid resending.
Host 2 has no badge, `msg`, `inbox --follow`, `inbox --count`, `ask --next-state`
or remote status.

On host 1 use `formation msg <id> "<text>"`, `formation ack <request-id>` or
`formation resolve <request-id> "<summary>"`. Successful delivery to a remote
id exits 0 with `signal=unavailable`. The row stays in the mailbox for the
worker to pull. No pane gets keystrokes or a local badge. `msg --inject`
exits 2 before writing. Only active spawned registrations with an integer
`mail_floor` support `msg`, `inbox` and `ask`. Manual and older registrations
retain `report` and `done`. A closed id refuses `msg`. The recorded parent
can still close an ASK for a closed or manual registration.

Workers see only their own id's rows appended after registration. If a send
to the old local holder is already in progress during reap and reuse, its
append can land after registration and reach the new holder. Let outstanding
sends finish before reusing an id.

#### Remote worker heartbeat

On host 1, `formation status` lists active remote workers with their host
label and `heartbeat=pending`, `ok` or `stale`. A new spawn starts pending.
It becomes stale if host 1 receives no heartbeat within three intervals
of registration or the last accepted heartbeat. The next new heartbeat
restores `ok`. Older and manual registrations show `heartbeat=unmonitored`.
Local workers keep their existing status lines.

Set `FORMATION_REMOTE_HEARTBEAT_INTERVAL_S` on host 1 when running
`formation spawn --host` (1–99999 seconds, default 30). To override the
three-interval threshold for a status check, set
`FORMATION_REMOTE_HEARTBEAT_STALE_S` on host 1 when running
`formation status` (1–999999 seconds). Use whole seconds without leading
zeros. An invalid interval prevents spawn. An invalid threshold prints a
warning and uses the default.

Update the client on host 2 before spawning workers. An older client cannot
send heartbeats, so the worker will appear stale even while mail works.
The launcher on host 2 starts a background loop alongside the CLI. Each
tick proves the pane again and uses the same SSH transport and token check
as reports. Host 1 keeps only the latest tick number and local receipt time
in `$FORMATION_HOME/formation/remote-heartbeat.<spawn UUID>`. Repeated or
older ticks leave that time unchanged. Heartbeats write no mailbox rows
and send no badges. A stale reading can indicate a network outage or CLI
exit. It does not stop the worker, block mail or close the registration.
`remote-close` deletes the heartbeat files of every spawn that is no longer
active. A tick admitted before the close can still write its file after it.
The next `remote-close` deletes that file.
If the CLI exits while the loop on host 2 sleeps, the loop ends within a
second. If a tick is being sent, it ends when that send finishes or hits
the `FORMATION_REMOTE_WATCHDOG_S` limit.
A heartbeat waits at most one second for `registry.lock`. On contention,
host 1 refuses it with `refused=75 reason=busy`. This is not an identity
failure. The client retries, and the next tick tries again.

#### Spawn timeouts and cleanup

`FORMATION_REMOTE_SPAWN_TIMEOUT_S` sets the SSH timeout on host 1 (1–300
seconds, default 20). Launch gets 15 additional seconds. Host 1 sets the
helper's lock wait to the configured timeout minus three seconds, clamped
to 1–20 seconds. Each tmux call in the helper has a five-second limit.
A launcher still waiting for a command after 120 seconds removes its token
before opening a login shell.

Exit 0 confirms registration and survival for three seconds after the
launcher signaled startup. Check the parent inbox for the worker's ACK.
Exit 75 means the outcome is unknown, including when the login shell took
more than ten seconds to signal startup. Check the worker before retrying.

Failures after the open attempt include `spawn=<uuid>`. For a registered
worker, `formation remote-close <id>` closes the row and attempts to remove
only that spawn's pane and files. If that command prints
`host_cleanup=pending`, rerun it after connectivity returns. If spawn reports
`host_cleanup=pending spawn=<uuid>` without a close command and registration
is unconfirmed, inspect the claim and pane on host 2 using that UUID.
`remote-close` needs a matching row on host 1. There is no automatic sweep.

### Manual registration and reporting from host 2

Host 1 owns the only mailbox. From a named parent pane on host 1, run
`formation remote-register <id> --host <label> --pane %N --cli <cli>` with
the worker's pane number on host 2. The parent needs a proven pane with a
locked or legacy Formation identity and the canonical stores above. Use a unique
worker id and a lowercase label of 1–63 letters, digits or hyphens starting
with a letter or digit. Local ids, live pane identities, `pane-N`, `unknown`,
`formation-relay` and `mail-nudge` are reserved.
Registration prints the id and a path under `$FORMATION_HOME/remote-tokens/`.
The file has mode 0600. The remote registry stores only the token hash.

Transfer the bearer token privately to the worker's environment as
`FORMATION_REMOTE_TOKEN`. Remove the staging file after transfer. Keep the
token out of commands, prompts, reports and logs. Anyone with it can claim
that registration. The pane number is checked against the registration but
does not prove which pane sent the frame. Use the same restricted SSH
alias as the spawned client. An unrestricted login key also grants shell access.

For manual registration leave `FORMATION_REMOTE_DIR` unset. On host 2, set
`FORMATION_REMOTE_TARGET` to the SSH destination for host 1
and `FORMATION_REMOTE_INGEST_CMD` to the absolute path of its `formation`
executable. Set `FORMATION_SELF` and `FORMATION_HOST_LABEL` to the registered
id and label. Run these commands in the registered `TMUX_PANE`.

```bash
bin/formation-remote.sh report "<text>"
bin/formation-remote.sh done "<summary>"
```

The client calls `formation remote-ingest` over SSH with one framed UTF-8
message on stdin (1–65536 bytes, no NUL). On host 1, sshd runs the receiver
outside tmux. A direct call from a local pane is refused with exit 8 even
with `TMUX` unset and a valid registration (#400).

The manual client deletes its private 0600 frame on exit. Both modes retry the same
`msg_id` up to three attempts, each bounded
by `FORMATION_REMOTE_WATCHDOG_S` (default 30 seconds). Host 1 reads the
whole frame within `FORMATION_REMOTE_READ_TIMEOUT_S` (default 10 seconds).
`FORMATION_REMOTE_SSH` selects a substitute transport for tests.
The ingest signals the parent through host 1's default tmux server, so a
parent on a custom `-L` or `-S` socket gets `signal=unavailable` and must
pull with `formation inbox`.

- Exit 0 or 4 means the row is in the mailbox. Exit 4 means signaling failed.
  `signal=unavailable` leaves delivery to `formation inbox`. Do not resend.
- A first-attempt refusal returns 2 for invalid input or a message conflict,
  3 for credential-like text, or 8 for a local pane or a registration mismatch.
  Host 1 uses 75 with `reason=busy` only for heartbeat lock contention.
- Exit 75 means the outcome is unknown, including a refusal after a lost
  reply. Do not resend. The parent can check `formation inbox` and match
  `from` and the reported `msg_id` in `$FORMATION_HOME/mailbox/log.jsonl`.
  Retention keeps these rows for at least 24 hours.

Only the registered parent can run `formation remote-close <id>` on host 1.
The id stays reserved. Frames already admitted can still finish. Manually
registered workers can send reports and completion messages only.

### 5. Remote intervention path

For a Claude worker, from phone / web / another machine:
```
/remote-control formation-<worker_id>
```
Attaches the remote client to the worker's session. The user can type
directly at the worker's prompt — no separate injection mechanism.

For Codex, Kimi, Grok or agy, use `formation msg <worker_id> "..."` or attach to the tmux
pane. `formation msg` is mailbox-first: it appends the durable body and lets the
relay set a non-destructive badge with zero keystrokes into the prompt. An idle
agent is not proof that its draft is empty. **Never hand-roll a raw
`tmux send-keys -l "<text>" && tmux send-keys Enter` to nudge a peer pane.**
`tmux capture-pane` exposes rendered output, not the editor buffer. Prompt text
may be a draft, a last-input ghost, or a chassis-generated auto-suggestion;
therefore prompt state from a capture is **UNKNOWN**. Do not label a pane
"un-submitted" or "stuck", and do not send `Enter`, `C-u`, or a character
probe, based on that appearance. `C-u` can destroy a real draft and still
cannot distinguish a ghost from an auto-suggestion. Mailbox cursors, ASK
state, process liveness, and pane-hash change are structural activity signals,
not evidence that the prompt buffer is empty.
Only a worker spawned with `formation spawn --exclusive-input` may use
`formation msg --inject <worker_id> <body>` or
`mailbox-send <pane> <body> --inject`; even then the output remains
`receipt unconfirmed`, and only a short
pull nudge is injected through `tmux_send_submit` (copy-mode cancel → bracketed
paste → Enter, settle ~0.4s, Enter). Current Codex
may expose experimental `codex remote-control` commands for
an app-server daemon, but they do not attach to the already-running interactive
TUI that Formation spawned. Check the installed CLI without starting a daemon:

```bash
formation remote-check
```

Do not advertise Codex remote pairing as a Formation worker path until Codex
publishes a supported way to target an existing TUI session.

## Patterns

Reusable workflows discovered through actual multi-worker runs. Reach for one
of these before designing a coordination protocol from scratch.

### Race-pivot
- **When**: parent has a default approach; sub-worker explores an experimental
  variant in parallel, with explicit promotion criteria.
- **Setup**: parent runs `single` baseline; worker runs `exp` variant in
  isolation (separate collection / DB / output dir to avoid contamination).
- **Pivot rule**: declare a numeric threshold in the briefing. If exp metric ≥
  X sustained over Y minutes → promote exp to canonical; if exp metric < lower
  threshold → kill exp and let single complete.
- **Promotion mechanics**: Qdrant snapshot rename, DB swap, DNS cutover —
  pre-write the cutover commands in the briefing so promotion is mechanical.
- **Why**: lets the parent commit to a safe path while the worker explores;
  no rollback regret because exp was always isolated.

### Synthetic-then-real progressive validation
- **When**: target dataset is large (tens of GB+) and pull cost is high.
- **Setup**: smoke-test on synthetic data first (1–2M points, ~10 min). The
  vector content can be irrelevant when the downstream treats it as opaque
  (e.g., Qdrant insert speed); only the payload schema needs to be
  representative.
- **Promotion**: once the smoke baseline is trusted, pull real shards.
- **Why**: a host-throttled R2 pull of a 45 GB shard can burn 3 h before any
  feedback. Smoke-first surfaces throttling, disk shortfall, or schema
  mismatches in minutes, not hours.

### Touch-not contract
- **When**: parent has live production state that the worker must read but
  not mutate.
- **Briefing example**: "Read-only on collection `prs_chunks` and CPU instance
  #X. No PUT, no DELETE, no schema change. Use a separate collection
  `prs_chunks_exp` for any writes."
- **Why**: experimental worker config (PQ disabled, segment_number=16, etc.)
  silently leaks into parent state if the boundary isn't named in writing.
  Cite this contract in the briefing's Decision boundary section.

## Long-run discipline (R1–R4)

Workers that run **multi-hour or multi-day** (vast.ai GPU rentals, 100M+
chunk processing, multi-shard upserts) must obey four protocol rules. These
exist because rented hosts die without warning (hardware failure, network
partition, proxy outage); idle local workers don't have the same exposure but
should still respect R3.

### R1 — Cadenced R2 checkpoint push
Long-run upsert / generate / transform writes intermediate state to R2 at a
fixed cadence (e.g., per 20M points per daemon, or per 100 GB of output).
Local snapshot is deleted post-push to relieve disk pressure.
Path convention: `r2:<bucket>/checkpoints/<phase>/<worker>_<units>_<ts>.<ext>`

### R2 — Disk pre-flight (output × 1.5)
Before the contract: `required_disk_gb = expected_output_bytes / 1e9 * 1.5`.
The default `--disk 150` for vast.ai contracts is **forbidden** for shard
processing — it has lost $55+ to 88 % completion crashes. Always compute.

### R3 — Stall alarm (15 min progress = 0 → alert)
Worker spawns `stall_watchdog.sh` alongside the main task. 15 min with no
progress → mailbox alert to parent. False positives are cheap; silent stalls
are not.

### R4 — Host-death threshold (30 min unrecoverable → destroy)
Sustained ping packet loss for 30 min plus one failed `vastai reboot
instance` = host death confirmed. The vast.ai dashboard's `cur_state=running`
has been observed to lie in this scenario; do not trust it. After the 30 min
mark, further wait is sunk cost — destroy the contract and re-spawn elsewhere.

### Applicability
- 16+ daemon long-run, vast.ai $5+ rental, 1 h+ wall time → all four rules apply.
- Local idle worker < 1 h → R3 only (a cron / `ScheduleWakeup` is acceptable
  in lieu of `stall_watchdog.sh`).

## Credential discipline (mandatory)

**Never paste plaintext credentials into a formation message, briefing, or
pane prompt.** The mailbox is plain-text jsonl that persists indefinitely;
a leaked key lives there forever and shows up in every `tail`.

- Credentials live in SOPS-encrypted files (`*.enc.yaml`, `*.enc.env`).
- Agents reference them by path and command, not by value:
  - ✗ `formation msg worker-1 "use key sk-abc123..."`
  - ✓ `formation msg worker-1 "decrypt with: sops exec-env config/secrets.enc.yaml '<cmd using \$openai>'"`
- `formation msg`, `formation report/done/ask` (mailbox), and `formation
  spawn` (briefing file content) all run the same credential pattern check
  and **hard-refuse with exit 3** on match. Patterns covered: `sk-*`,
  `ghp_*`, `AKIA*`, `*_API_KEY=...`, PEM private keys, long JWTs, etc. The
  refusal is logged to `~/.formation/mailbox/refuse.log` (timestamp + channel
  + from-id only; the body itself is NOT logged).
- If you hit the refusal, re-frame the message around a SOPS decrypt
  command — do not try to work around the filter by splitting the secret
  across messages or base64-encoding it.
- Briefings that require a secret should reference the encrypted file and
  the decrypt command, not embed the secret.

If SOPS is not yet set up for the project, stop and ask the user to do
`sops --encrypt` before continuing — do not fall back to plaintext.

## Design invariants

- **Memory MCP is shared** between lead and workers. Workers must namespace
  their writes under `formation/<worker_id>/` to avoid stomping lead entries.
  See "Memory namespace" below for the canonical filename convention and
  worked examples.
- **CWD is inherited.** Workers run in the same working directory as the lead
  pane. Do not support cross-project spawning in v1.
- **Sanada and Matsuoka** protocols (backup-before-destructive, no-retreat)
  live in global `~/.claude/CLAUDE.md` and apply to all panes automatically.
- **Observer privilege**: the user can `tail -f ~/.formation/mailbox/log.jsonl`
  to watch all formation traffic. Never encrypt the mailbox itself — the
  redaction filter + SOPS discipline is what keeps secrets out of it.

### Memory namespace (detailed)

Workers write to `~/.claude/projects/<project>/memory/formation/<self_id>/`
only. Parent's `feedback_*.md` / `project_*.md` / `reference_*.md` at the
memory root are off-limits.

Canonical worker memory filenames (examples observed in real runs):

- `briefing_received.md` — the worker's own first-read interpretation of the
  briefing; useful for diffing later against drift.
- `<name>_strategy.md` — strategy notes for a named pivot (e.g.,
  `race_pivot_strategy.md`).
- `spec_evolution_<period>.md` — running log of instance spec / rate
  iteration during a long task.
- `<topic>_habit.md` — discipline rules the worker writes for itself
  (e.g., `mailbox_poll_habit.md`).
- `gotcha_<short_name>.md` — cautionary notes about traps the worker hit.

Worker memory is **session-scoped**: a future spawn under the same id does
not inherit it (and should not assume it). Generic learnings worth keeping
must be reported to the parent via `formation done`; the parent decides
whether to promote them into root-level `feedback_*` / `reference_*`. The
worker never promotes on its own.

## Nesting: fan out with subagents, not panes

Only the pane owner uses Formation. Tell each subagent to return its result
directly to the worker and skip all Formation commands, including the
bootstrap acknowledgement. Subagents can inherit the pane and mailbox
identity. A child's `done` can make the whole worker look ready to reap.
Collect all results and verify the full mission before sending `formation done`.

In a registered Codex worker, distinct nonempty `CODEX_SESSION_ID` and
`CODEX_THREAD_ID` cause identity-dependent commands to exit 8 (#298).
Neither value supplies a route. Other CLIs and shells missing a marker still
rely on pane and registry checks, which cannot distinguish a child sharing
the same pane. Include the return-only rule in every child prompt.

A worker that needs parallelism has two ways to get it, and they are NOT
interchangeable:

- **Subagent (Agent/Task tool)** — the worker's *internal* fan-out. Runs
  inside the worker's own process, **no new pane**. The human sees only the
  worker, not its children. This is the default for a worker's child tasks.
- **`formation spawn` (new pane)** — a *peer* the human wants to observe and
  steer directly. Every spawn adds a pane to the orchestrator's tmux.

The failure mode is **pane explosion**: a worker that `formation spawn`s its
own children buries the human orchestrator under panes they can't track, and
the whole point of formation — live observability of a *small set of trunks* —
is lost. So:

- **Trunk → formation pane.** The few peers the human wants to watch / redirect.
- **Branch → subagent.** A trunk's own fan-out (parallel readers, per-item
  transforms, bounded builds). Invisible to the human, managed by the trunk,
  returns a result.

Decision rule a worker applies before spawning a child: *"does the human need
to watch or steer THIS child directly?"* — yes → `formation spawn` (rare);
no → subagent (the common case). Put this rule in worker briefings so the
convention holds from the first turn (e.g. "child tasks go to subagents;
`formation spawn` only for children the human must watch directly").

## Anti-patterns

- Spawning a worker for a task under 10 minutes without a local offload request.
- Briefings that say "figure it out" — specify the success criteria.
- Pasting any credential value into a message. See the discipline section.
- Workers writing to Memory MCP without the `formation/<id>/` prefix.
- Using `formation msg` to dump a multi-paragraph new briefing — re-spawn a
  fresh worker with a new briefing file instead.
- **Nesting formation panes for a worker's own fan-out.** A worker's child
  tasks belong in subagents (Agent/Task tool), not new panes — see "Nesting"
  above. Every nested `formation spawn` costs the human a pane; reserve it for
  children they genuinely need to watch or steer.

## Troubleshooting

- **`formation: refusing — body matches credential pattern`**: the
  redaction filter caught something that looks like a secret in an outgoing
  mailbox entry, a `msg` text, or a briefing file. Re-phrase around a SOPS
  decrypt command. Check `~/.formation/mailbox/refuse.log` to confirm which
  channel tripped it.
- **Worker pane stuck at claude login prompt**: spawn waited 30s for the `│ >`
  prompt and timed out. Manually complete login in the pane and re-send the
  briefing with `tmux load-buffer -b b0 <briefing> && tmux paste-buffer -p -d -b b0 -t <pane>`
  followed by a short sleep and `tmux send-keys -t <pane> Enter` (the `-p`
  bracketed paste avoids the early-submit / search-mode failure modes).
- **Parent `formation inbox` empty but worker claims it reported**: check
  `FORMATION_PARENT` is set in the worker's pane env (`tmux show-environment
  -t <pane>`). If missing, the worker sent to `lead` (default) — read that
  mailbox explicitly: `FORMATION_SELF=lead formation inbox` (from the lead's
  pane or a plain shell, not from a worker pane).
- **Stale registry rows after a tmux restart**: pane ids start again at `%0`
  when the tmux server restarts, so a row from the old server can name a pane
  that now belongs to someone else. The identity gate then refuses that pane
  ("worker pane but no matching row"). Do NOT use `formation reap` for this:
  it closes the pane the row names, which is now an unrelated live pane.
  `formation registry-check` lists every row as `ok`, `stale_dead_pane` or
  `stale_pane_reused` without changing anything; `formation registry-prune
  --stale` shows which rows it would remove and `--apply` removes exactly
  those after copying the registry to `registry.jsonl.bak-<time>`. It never
  touches a pane and never removes a row whose pane carries the row's id.
  Both commands work from a refused pane.
- **`formation: REFUSED (exit 8)`**: the identity gate could not prove whose
  shell this is; the message names the reason. For a Codex worker served by
  the shared daemon the inherited identity may be another worker's and it
  cannot be repaired in place: `formation reap` it and spawn it again (spawn
  uses `--no-daemon`). For a lead it usually means the registry is
  unreadable, or the pane's row was lost (register the pane again). A row tagged
  `identity_note` in the mailbox log marks mail whose sender was corrected
  from a contradicting environment.
- **`/rc` attach fails**: confirm the worker's claude started with the
  `--session-name formation-<id>` flag (visible in `formation status` registry
  row).
- **A known injected message remains un-submitted, or the pane jumps into
  slash/file "search-mode"**:
  First establish the failure from the injection event and downstream
  activity, not from input-box text in `capture-pane`. A capture cannot
  distinguish an editable draft, a last-input ghost, or an auto-suggestion.
  The dominant cause is the **target pane being in tmux copy-mode** (the user
  scrolled up to read, or a prior action left it there). In copy-mode,
  `send-keys` is consumed by copy-mode, not the app: the submit `Enter` copies
  the selection and exits instead of submitting (message sits un-submitted),
  and a literal `/` from `send-keys -l` opens copy-mode *search* (the
  "search-mode" symptom). A secondary cause is `send-keys -l` itself — typed
  keystrokes race the render tick and embedded newlines in a multi-line
  briefing submit early. `tmux_send_submit` (used by the initial seed and the
  exceptional `mailbox-send --inject` path) (1) **leaves copy-mode first**
  (`send-keys -X cancel` when `#{pane_in_mode}` is 1) and (2) injects via
  **bracketed paste** (`load-buffer` + `paste-buffer -p`, which reaches the app
  tty even from copy-mode and lands atomically), then sleeps before the submit
  Enter. If you hand-roll an injection: cancel copy-mode, use `paste-buffer -p`
  (not `send-keys -l`), sleep ~0.4 s, press Enter, wait ~0.5 s, then press Enter
  again. The delayed double-submit applies to both Claude and Codex textareas.
  Diagnose with
  `tmux display-message -p -t <pane> '#{pane_in_mode}'` (1 = in copy-mode). If
  your installation pre-dates this fix, update the plugin and refresh the
  `formation` symlink from your plugin install.
- **Mailbox has a new entry but the worker isn't reading it**: the relay
  daemon may have died. Check with `ps aux | grep mailbox_relay | grep
  <worker_id>`. If absent, restart it manually (the lib path is derived
  from `formation` itself so this works regardless of where the repo lives):
  ```bash
  LIB="$(dirname "$(readlink -f "$(command -v formation)")")/../lib"
  STATE="${FORMATION_HOME:-$HOME/.formation}/formation"
  READY="$STATE/<worker_id>.relay_ready"
  PIDFILE="$STATE/<worker_id>.relay_pid"
  rm -f "$READY" "$PIDFILE"
  FORMATION_RELAY_READY_FILE="$READY" \
    nohup bash "$LIB/mailbox_relay.sh" <worker_id> <pane_id> \
    > /tmp/formation_relay_<worker_id>.log 2>&1 &
  PID=$!
  for _ in $(seq 1 40); do
    [[ "$(cat "$READY" 2>/dev/null)" == "$PID" ]] && break
    sleep 0.05
  done
  source "$LIB/mailbox_notify.sh"
  if [[ "$(cat "$READY" 2>/dev/null)" == "$PID" ]] &&
     mailbox_relay_alive "$PID" <worker_id>; then
    printf '%s\n' "$PID" > "$PIDFILE"
  else
    kill "$PID" 2>/dev/null || true
    wait "$PID" 2>/dev/null || true
    rm -f "$READY"
    echo "relay failed to become ready; inspect the log" >&2
  fi
  ```
  Do not publish the pidfile before the ready marker matches the child PID;
  doing so recreates the startup race where a sender defers to a relay that has
  not anchored its mailbox high-water yet. Tail
  `/tmp/formation_relay_<worker_id>.log` to confirm events are firing. If the
  log shows `mode=polling`, install `inotify-tools` for lower-latency delivery.
