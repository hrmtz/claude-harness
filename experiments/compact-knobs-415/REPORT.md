# Per-worker auto-compaction in four CLIs (#415)

**All four CLIs compacted at the lower setting. None compacted at the default.**
Codex and Antigravity accept token counts directly. Grok accepts a whole
percentage. Kimi Code 2.10.1 needs a separate configuration directory to set
its ratio per worker. These results cover the installed CLIs on 2026-12-18.
This experiment leaves Formation and user configurations unchanged.

## Launch settings

[Formation at ba470e8](https://github.com/hrmtz/claude-harness/blob/ba470e8903d6614eadb5b6ca1ec6fe0eb3babaa8/plugins/harness-formation/bin/formation#L1739-L1742)
restricts `formation spawn --compact-window` to local Claude workers.
To extend it, pass the following arguments or environment variables to the
worker command in its pane. Preserve the launcher, isolation flags,
permissions, model selection and bootstrap. Leave the override unset by default.

| Installed CLI | Change to the worker command | Unit and bounds |
|---|---|---|
| Codex 0.179.0 | Insert `-c model_auto_compact_token_limit=100000` before the prompt | Integer tokens. Use a positive value. Capped at 90% of the resolved model window. |
| Grok 1.0.112 (`87734434fd21`) | Prefix `grok --no-leader` with `env GROK_AUTO_COMPACT_THRESHOLD_PERCENT=50` | Integer percent, 0–100 inclusive. The fallback is 85% when no other tier supplies a value. |
| Kimi Code 2.10.1 | Prefix `kimi` with `env KIMI_CODE_HOME="$worker_home"` and configure `$worker_home/config.toml` as below | Ratio, 0.50–0.99 inclusive. The default is 0.85. A separate token reserve can trigger earlier. |
| Antigravity CLI 1.6.0 | Prefix `agy --no-server` with `env AGY_CLI_AUTO_COMPACT_OVERRIDE=100000` | Tokens, decimal K/M or percent. An eligible model with known capacity W accepts 1–W tokens. |

### Codex

The [configuration reference](https://developers.openai.com/codex/config-reference/)
defines the threshold and its scope. The default scope `total` counts the
active context. `body_after_prefix` counts growth after a carried prefix.
The [0.179.0 schema](https://github.com/openai/codex/blob/def35dcf1e9d26e96d542cbe87d9db15d088cb6b/codex-rs/core/config.schema.json#L9505-L9529)
declares a signed 64-bit integer. In disposable homes, `codex features list`
loaded both endpoints, zero and −1, and rejected values one beyond either
endpoint and 1.25. Zero has no documented off semantics. The
[model implementation](https://github.com/openai/codex/blob/def35dcf1e9d26e96d542cbe87d9db15d088cb6b/codex-rs/protocol/src/openai_models.rs#L606-L629)
takes the smaller of the configured limit and `floor(0.9 × W)` when W is
known. Without an override the model can supply a lower limit.

`auto_compact_token_limit` and `max_context_window` are model metadata fields.
`model_context_window` changes the assumed capacity. Keep that capacity intact
when selecting a trigger. This version labels `-c` deprecated in `--help`
and still applies it. The experiment used the ordinary mid-turn trigger.
Background and end-of-turn compaction have separate settings.

### Grok

For a token target T, the equivalent percentage is `100 × T / W`. Only whole
percentages are expressible, so the launcher needs the active model window
and an explicit rounding policy for fractional results. The
[public resolver](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/util/config/resolve/compaction.rs#L36-L85)
checks the environment first, then `[model.<id>]` and `[session]`
`auto_compact_threshold_percent` in `config.toml`, then remote values.
That source snapshot differs from the installed build. The installed
`~/.grok/docs/user-guide/26-config-reference.md` (model and session entries)
also gives 0–100. The probe exercised 50.

`[model.<id>].compaction_at_tokens` controls the `x-compaction-at` request
header. An integer sends that count, `true` derives it from the percent and
window, and `false` omits it. The local server saw **10000 in both arms**.
Only the 50% arm compacted. A service could act on the header independently.

### Kimi Code

Use this section in a private, already provisioned worker configuration.

```toml
[loop_control]
compaction_trigger_ratio = 0.5
```

`kimi doctor config` accepted 0.50 and 0.99 and rejected 0.49 and 1.0,
matching the [2.10.1 schema](https://github.com/MoonshotAI/kimi-code/blob/a0315bcad0ffa29985da02296cf2f2f53a1a45b4/packages/agent-core-v2/src/agent/loop/loopControlConfig.ts#L5-L12).
The [trigger](https://github.com/MoonshotAI/kimi-code/blob/a0315bcad0ffa29985da02296cf2f2f53a1a45b4/packages/agent-core-v2/src/agent/fullCompaction/strategy.ts#L66-L149)
uses `max_input_size` when present, otherwise `max_context_size`, as W.
It fires at usage ≥ `ratio × W` or, for `0 < R < W`, at usage ≥ `W − R`.
R is `loop_control.reserved_context_size`, a nonnegative token count with
a default of 50,000. With W = 200,000 the effective trigger moves from
150,000 to 100,000. The binary's `compactionControl` belongs to the bundled
Anthropic tool runner. Kimi uses `full_compaction` for lifecycle events.

**Keep the normal Kimi home unless a worker profile is provisioned.**
[`KIMI_CODE_HOME`](https://github.com/MoonshotAI/kimi-code/blob/a0315bcad0ffa29985da02296cf2f2f53a1a45b4/docs/en/configuration/env-vars.md#L15-L23)
relocates the whole data root, including provider setup, hooks and sessions.
A blank home would drop the normal harness configuration. This build has
no single-setting launch flag or [ratio environment binding](https://github.com/MoonshotAI/kimi-code/blob/a0315bcad0ffa29985da02296cf2f2f53a1a45b4/packages/agent-core-v2/src/agent/loop/configSection.ts#L6-L32).
[Upstream change #6493](https://github.com/MoonshotAI/kimi-code/commit/00449b36fa10aca2b205a45bcbbff1a24747a364)
adds `KIMI_LOOP_COMPACTION_TRIGGER_RATIO=0.5` outside this release.
Retest on a build containing that change before using the variable.

### Antigravity

The [CLI release notes](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.15)
describe eligible models and show where to check the resolved threshold
in `/context` or `/model`. The [settings schema](https://antigravity.google/schemas/v1/settings.json)
lists neither `compact_threshold` nor `compaction_config` as CLI settings.
The parser in the installed Linux build (`e294d1a19a868e19a0f6defe478c36ec`,
`store.AutoCompactOverride` and `store.parseOverrideTokens`) accepts unsigned
token counts up to 2³²−1 and checks the model cap when known. `100K` and
`0.1M` both mean 100,000. Percentages require a known W and must be greater
than 0 and at most 100. Scaled values round down and must yield at least
one token. These bounds come from parser inspection. The runtime pair
used the plain token count.

## Evidence and reproduction

Run [probe.py](probe.py) with Python 3, Git and the installed binaries on Linux.
Pass a CLI name to run only that pair.

```sh
python3 experiments/compact-knobs-415/probe.py
```

Each pair used fresh temporary homes and workspaces, the same four tiny file
reads and the same loopback model replies. The mock reported 2,000, 4,000,
6,000 and then **120,000 input tokens** with one output token per step. The
files themselves are small. Only the override changed within each pair.
Codex used the Responses API with the `gpt-5.4-mini` label. Grok and Kimi used
a Chat Completions model named `fixture`. These three windows were fixed at
200,000. Antigravity used its [local gateway](https://docs.cloud.google.com/gemini/enterprise/docs/ai-developer-tools/connect-enterprise-gateway)
with the `gemini-3.8-flash` label and its own window. No paid model ran.

All eight runs exited 0. We saw all four file markers in each run's requests
or tool output. Default runs had zero compaction events. Each low run
completed one compaction and passed the synthetic summary marker
`NOTE_REPORT_415` into the final model request.
The counts exclude Grok's auxiliary title and suggestion calls.

| CLI | Model requests, default → low | Native evidence in the low run |
|---|---:|---|
| Codex | 5 → 6 | `sessions/**/rollout-*.jsonl` recorded `type=compacted`. |
| Grok | 5 → 7 | `--output-format streaming-json` emitted `auto_compact_started` then `auto_compact_completed`. |
| Kimi | 5 → 6 | `agents/main/wire.jsonl` recorded `full_compaction.begin` with `source=auto`, `context.apply_compaction` and `full_compaction.complete`. |
| agy | 5 → 6 | `--output-format stream-json` emitted `step_update` with `step_type=checkpoint` and `state=DONE`. |

These are single paired checks of the native decision in headless mode.
They establish earlier compaction under synthetic usage. They do not measure
hosted model behavior, summary quality, consumption or savings. No interactive
worker, global configuration change or Formation code change is needed.
