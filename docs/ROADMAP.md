# claude-harness — architecture, open work, decisions

> The view across plugins. What each plugin contains is in its README and its `hooks/hooks.json`.

---

## 1. Architecture

### Workflow phases

```mermaid
graph LR
    subgraph plan["①  Planning"]
        magi[harness-magi<br/>3-perspective<br/>preflight review]
    end
    subgraph kick["②  Pre-kickoff"]
        rails_pre[harness-rails<br/>preflight CLI<br/>algo fitness]
        core_block[harness-core<br/>bash_command_guard<br/>PreToolUse]
        rails_gate[harness-rails<br/>preflight_gate hook<br/>PreToolUse]
    end
    subgraph flight["③  In-flight"]
        rails_beat[harness-rails<br/>heartbeat helper]
        rails_watch[harness-rails<br/>cron watcher]
        core_scrub[harness-core<br/>credential_value_scrub<br/>PostToolUse]
    end
    subgraph done["④  Failure / completion"]
        rails_emit[harness-rails<br/>Discord + gh issue<br/>auto-emit]
    end
    plan --> kick --> flight --> done
    rails_watch -.detect anomaly.-> rails_emit
```

`harness-formation` runs beside these phases: it starts and coordinates other agents. The Kimi, Grok and
Codex ports reuse the same hooks.

| Phase | Question being answered | Plugins responsible |
|---|---|---|
| Planning | "Should we do this in this form?" | harness-magi |
| Pre-kickoff | "Will this fit / is the command safe?" | harness-rails preflight, harness-core bash guard, harness-rails preflight_gate |
| In-flight | "Is it diverging from plan?" | harness-rails heartbeat+watcher, harness-core scrubbers |
| Failure / completion | "Notify, don't auto-correct" | harness-rails emit |

### Composition rules

- **harness-formation needs harness-core** for its identity guard. The other plugins can be installed alone; one advisory hook of harness-rails loads `lib.sh` from harness-core.
- **Layered**: each plugin maps to a different level of the 4-level rail model below — they're not redundant, they're complementary.
- **Missing tools**: optional integrations (Discord, gh) are skipped. Guards refuse the call when something they need is missing.

### 4-level rail model

> Detailed in [`PHILOSOPHY_RAIL_LEVELS.md`](./PHILOSOPHY_RAIL_LEVELS.md). Summarized here for cross-reference.

```
level 1   memory.md / CLAUDE.md note      "be careful about X"
level 2   protocol step in CLAUDE.md      "in step N, check X"
level 3   inline check in script          if (X is true) { warn() }
level 4   external rail (cron / hook)     watcher pings the script's state
```

Mapping plugin components to levels:

| Component | Level | Why this level |
|---|---|---|
| harness-core hooks | 4 | Hook fires regardless of agent attention |
| harness-magi skill | 2 | Invoked when the operator (or CLAUDE.md trigger) calls it |
| harness-rails preflight CLI | 3 | Inline check inside the operator's script |
| harness-rails heartbeat helper | 3 | Inline write inside the long-running job |
| harness-rails cron watcher | 4 | External; fires even if the job is silent / dead |
| harness-rails preflight_gate hook | 4 | PreToolUse blocks before the dangerous bash runs |

The lesson from the 23h HNSW incident ([INCIDENT_23H_HNSW.md](./INCIDENT_23H_HNSW.md)): **level 1-2 alone is insufficient for long-running ops**. By hour 8, the agent has forgotten the principle written in memory 8 hours ago. Level 3-4 is what catches the silent drift.

---

## 2. Open work

The [issue tracker](https://github.com/hrmtz/claude-harness/issues) is the list. Two things exist in the
repository but are not in use:

- **Go port of the Bash command guard**: `prototypes/hook_runner`, with its test bench. No host uses it; the
  shell guard is the live one. See the [cutover design](./designs/harness_lightening_stage7b_cutover.md).
- **Unregistered hooks**: `admission_reminder.sh`, `long_task_advisor.sh`, `check_early_check_timer.sh`,
  `code_review_suggest.sh` and `formation_suggest.sh`. The scripts remain; no manifest registers them.

Planned without a date: a CLAUDE.md skeleton (`harness-claude-md-template`).

### Not planned

- **Auto-kill in harness-rails** — the operator decides; auto-correction would hide failure modes
- **Sharing memory entries** — they are personal observations, not portable rules
- **Hosting persona-specific Claude variants** — this is a harness, not a fork

---

## 3. Decisions log

ADR-flavored notes on key choices. Each is one paragraph, linked back to the artifact that records it where applicable.

### Marketplace, not standalone scripts

Plugin install gives version management, upgrade path, and a stable `/plugin install` UX. The marginal cost of `plugin.json` + `.claude-plugin/marketplace.json` was small; the long-term cost of telling users to `git clone && cp` would be larger. (Initial commit `26df710`.)

### formation ships bundled

`formation` ships a runtime daemon + binary outside the Claude Code plugin sandbox, but it is still part of this repository now. The plugin owns the CLI, skill, mailbox relay, and runtime docs as a single install surface.

### Personas retained, not depersonalized

The 真田 / 松岡 / 仗助 / Magi persona stack is **load-bearing dispatch shorthand**, not decoration. Removing it would make the harness slower to invoke under cognitive load. Documented as a fork-time decision in [CLAUDE_HARNESS_DISTILLED.md](./CLAUDE_HARNESS_DISTILLED.md) §7.

### Auto-kill rejected for harness-rails

The watcher emits to Discord + gh issue and stops there. Auto-correction would hide divergence from the operator and remove the cognitive moment that's the actual point. (See harness-rails README "design philosophy" section.)

### Persona templates as separate files in harness-magi

Templates live as standalone markdown under `templates/` rather than embedded in SKILL.md. Operators can adapt MELCHIOR/BALTHASAR/CASPAR for their domain (e.g., add a per-domain checklist) without forking the whole skill.

### Trigger patterns in preflight_gate come from incidents

Each pattern represents an actual past incident. Adding speculative triggers would dilute the signal — when the gate fires, the operator should believe it.

### Hook for Magi triggers — partly done

`pipeline_preflight_gate.sh` asks for a review acknowledgement before orchestrator and production-script launches. Other Magi triggers (DDL on big tables and so on) stay manual, because a hook lacks the context to avoid false positives.

### Credential transform-exfil (GAP #3) — taint correlator rejected, below-waterline

The HMAC value sensor catches a *known* secret crossing any egress channel, but is structurally blind to an `encode`/`encrypt`-then-exfil (the literal never appears). A proposed SOURCE→EGRESS session-taint correlator to cover this was **rejected by a 4-reviewer / 2-family dual-magi round (unanimous DON'T-BUILD)**. Two independent reasons are fatal: (1) the "opaque egress" trigger is **non-identifiable**, not merely hard to calibrate — a transformed secret and routine high-entropy dev output (git SHAs, JWTs, base64 data-URIs, terraform state, gzip dumps) are the *same* byte distribution, so no threshold separates them; a warn-only signal with non-zero FP is net-negative (it trains the single operator to dismiss alerts and dilutes the FP-safe hash-match channel). (2) On a single-uid self-owned box, a transform-then-exfil adversary has user-level code-exec and trivially defeats every source/window/channel — the **same below-waterline class as [crypto-identity for agents](./design/credleak-taint-correlator.md)**, which was also declined. Transform-exfil is therefore an **accepted limitation**, documented (not coded), classed with crypto-identity. The only buildable, FP-safe residue is a few *deterministic same-command* Bash patterns (`sops exec-env … 'curl …'`), most of which `bash_command_guard.sh` already blocks. Full review record: [credleak-taint-correlator.md](./design/credleak-taint-correlator.md).

---

## 4. Cross-references

| Read first | When |
|---|---|
| [INDEX.md](./INDEX.md) | Doc table of contents |
| [CLAUDE_HARNESS_DISTILLED.md](./CLAUDE_HARNESS_DISTILLED.md) | Why this exists at all (philosophy + memory + persona + SOPS) |
| [PHILOSOPHY_RAIL_LEVELS.md](./PHILOSOPHY_RAIL_LEVELS.md) | The 4-level rail model in depth |
| [INCIDENT_23H_HNSW.md](./INCIDENT_23H_HNSW.md) | The motivating case study for harness-rails |
| Plugin READMEs | Per-plugin install + customize |
