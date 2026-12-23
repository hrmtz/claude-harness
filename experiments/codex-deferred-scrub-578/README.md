# #578: deferred credential scrub in Codex code mode

`repro.py` runs `codex exec` (codex-cli 0.179.0) once per mode against a loopback model, in a private HOME and CODEX_HOME. The model asks for one shell command that prints a synthetic DSN-shaped canary. PostToolUse runs this tree's `credential_value_scrub.sh` from a copy of `plugins/harness-core` whose `RESULT_TIMEOUT` is cut from 600 s to 20 s. The records hold counts, row types and id shapes, never the canary or any rollout text.

```
CODEX_REAL_BIN=/opt/homebrew/bin/codex python3 repro.py plain code
```

## Cause

In code mode the PostToolUse Bash event carries the inner `exec_command` id (`exec-…`, 41 chars). In the rollout that id appears only as `item.id` of an `event_msg/item_completed` row. The output is in the `response_item/custom_tool_call_output` of the outer `exec` call (`call_…`) of the same turn. `wait_for_result` matched only rows whose call id equals the hook id, so it never found the row: the pass timed out and left `queued` + `retry`, and the canary stayed in the rollout. In a live session this is the FAILED notice about 600 s after the detection, which matches the reported 10:20:33 → 10:30:36 and 18:19:33 → 18:31:06 gaps. #662 does not touch this lookup.

`item_completed` carries the output too (`aggregated_output`). It is already written when the hook runs, so the hook's immediate whole-file pass redacts it. In every trial the canary left over at exit was only in `custom_tool_call_output`.

## Results (mac host, load1 about 5)

| hook | mode | trials | canary at exit / after wait | deferred state |
|---|---|---|---|---|
| origin/dev 754eb29 | code | 3 | 1 / 1 each | `queued` + `retry` (3/3) |
| origin/dev 754eb29 | plain | 1 | 0 / 0 | `done` |
| fix | code | 3 | 0 / 0 each | `done` (3/3) |
| fix | plain | 2 | 0 / 0 each | `done` (2/2) |

Records: `results/before_754eb29.jsonl` and `results/after_fix.jsonl`.
