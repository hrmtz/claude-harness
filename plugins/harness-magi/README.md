# harness-magi

Review skills for Claude Code.

| Skill | State on Claude Code |
|---|---|
| `dual-magi-review` | Works. Three reviewer agents plus one from another model family, for design documents |
| `bug-hunt` | Works. Adversarial review of an implementation diff |
| `magi-battle` | Works. Red team against blue team on a design that already passed review |
| `ultramagi` | Works. The whole loop: design, review, build, review, ship |
| `magi` | **Stops with `ABORT`.** This one-shot preflight needs a runner that proves the reviewers were independent. Only [`harness-magi-codex`](../harness-magi-codex/README.md) has one |

The first four are instructions for the agent, not mechanical gates. The rest of
this page describes the `magi` preflight.

## Why "Magi"?

Named after Evangelion's Magi supercomputer system: three personalities
(Melchior, Balthasar, Caspar) decide together. The contract defines three
independent perspectives; prose-only `Task` dispatch is not accepted as proof
that they ran independently.

- **MELCHIOR** (technical): silent failure modes, per-unit cost reality, alternative idioms
- **BALTHASAR** (operational): recovery cost, monitoring blind spots, peak resource envelope, concurrent-task collisions
- **CASPAR** (commercial): walltime / cost vs alternative, ROI-driven pivots, pre-commit cut lines

Corroborated findings carry the most weight. Unsupported single-persona
findings remain explicit questions. A grounded minority CRITICAL, security,
data-loss, or irreversibility finding retains veto power.

## When to invoke

Trigger on **any one** of:

- Walltime ≥ 2h
- ≥ 100M row DML
- Non-reversible / 6h+ rollback
- New layer / pipeline / service
- ≥ $10 confirmed spend
- Single script with > 1h sleep / poll loops

**Skip** for debug, fix, 1-line edits, ad-hoc queries, doc / memory changes, and changes already approved by a prior Magi pass.

## Install

```bash
# in Claude Code
/plugin marketplace add hrmtz/claude-harness
/plugin install harness-magi@claude-harness
```

Each skill's triggers are in its `skills/<name>/SKILL.md`.

## What's inside

```
skills/magi/
├── SKILL.md                          protocol + trigger conditions + output format
└── templates/
    ├── melchior_prompt.md            technical persona prompt
    ├── balthasar_prompt.md           operational persona prompt
    └── caspar_prompt.md              commercial persona prompt
```

The persona prompts define the three lanes. `references/review-contract.md`
defines the structured artifact consumed by the deterministic companion gate.

## Output

For an optional second opinion on individual findings, see the
[`jev-verdict` adapter](skills/dual-magi-review/adapters/jev-verdict.md)
and its [synthetic calibration](../../docs/jev-verdict.md). Explicit approval
is required to send public excerpts to TypeSafe. Keep every finding for synthesis.

The `magi` gate needs a provider-specific structural runner, which only the
Codex companion ships.

## Anti-patterns

- **"I already thought about it"** — that's exactly when blind spots hide. Confidence correlates poorly with completeness.
- **Single agent doing all three perspectives** — defeats the point. *Independence* is what surfaces divergent observations.
- **Running Magi after starting** — sunk cost biases the synthesis. Pre-flight only.
- **Magi for trivial changes** — don't dilute the protocol.

## Related

- `formation` — long-running peer pane workers; complements Magi for changes needing both pre-flight AND multi-hour observability
- `harness-core` (this marketplace) — defense-in-depth runtime hooks for credential / command safety
