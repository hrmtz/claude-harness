# formation — per-CLI launch details

Read with [SKILL.md](SKILL.md). This file holds the per-CLI spawn rules: memory
limits, local Qwen offload, compact windows, fixed Claude accounts, choosing
the CLI and reviewer, and each CLI's permission and launch behaviour.

## Worker memory limit

Each new worker CLI and its test processes get an 8192 MiB limit by default.
For a larger build, use `formation spawn --memory-mib 12288 brief.md builder`.
On Linux with a usable systemd user scope, cgroup v2 `MemoryMax` covers the
whole worker process tree. A `systemd-run` probe that exits 124 or 137 is
retried once. A second timeout does not apply the tree limit; the per-process
`RLIMIT_AS` fallback says the probe timed out. Any other probe failure is a
refusal and uses that fallback immediately, with no retry. In that mode,
limit test concurrency and allow room for runtimes that reserve large address
ranges, such as WebAssembly.
On macOS, `--memory-mib` overrides `FORMATION_WORKER_MEMORY_MIB` (default
8192). Every `FORMATION_RSS_INTERVAL_S` seconds (default 1), the supervisor
sums `ri_phys_footprint` across the worker's pane tree, including compressed
memory and children in other process sessions (#736). It uses `ps` only for
parent links. A late or failed sample triggers a libproc-only walk (#722).
A measured overrun stops the tree and prints that reason on stderr. If both
walks fail, the worker keeps running unmonitored until a retry succeeds.
State changes and the startup line go to
`$FORMATION_HOME/formation/<worker>.footprint.log`, not the worker pane.
Peaks between samples can go undetected. These limits apply to all CLIs, including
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

Spawn it from a staging directory outside the live tool repositories (claude-harness, dgx-spark, hippocampus-mcp, dotfiles and any worktree inside them), for example a fresh directory under /private/tmp; copy the inputs in and the results back. The macOS adapter refuses those checkouts because the host runs them. The adapter handles reports,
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

For local launches with `~/.config/harness/claude_accounts.json`, Claude uses `--account <label>`
first, then the `orchestrator` role for `--orchestrator` or `worker` otherwise.
An unassigned role uses the default `~/.claude`. A missing file preserves
the usual single-account launch. Quota never switches a pane's account.
An unknown label, missing directory, account that is not logged in, or
`--account` on another CLI exits 2 before launch. A login is a regular
`.credentials.json` that is not a symlink, or, when that file is absent, a
regular `.claude.json` that is not a symlink and whose `oauthAccount` is a
non-empty object. Formation does not read `.credentials.json` or print
tokens. `formation status` shows the selected
label as `[claude@acct-b]`. A local `[claude@acct-b?]` means the running
Claude process uses a different config directory. An unavailable process
or environment leaves the label unmarked. With [`--host`](remote.md), the remote host
resolves explicit labels and otherwise keeps its login environment.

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

## Permission, sandbox and launch behaviour per CLI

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
  On a new working directory Kimi 2.10+ stops at `Trust this project?` before
  the input box exists. Spawn then exits 10 with `kimi trust dialog for <dir>`,
  keeps the pane, and does not paste the seed. `--trust-cwd` answers that one
  dialog with a single Enter on the selected `Trust and continue` row, for
  that directory only, then seeds once. Without the flag, spawn never types
  into the dialog. Other CLIs and `spawn --host` refuse `--trust-cwd`.
  Use `--trust-cwd` only for worktrees of our own repositories, never for
  downloaded or third-party code, because trusting a folder lets its project
  config run.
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
