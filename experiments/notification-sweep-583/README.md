# Pending Monitor rows after interrupted sessions and during long turns (#583)

Baseline on origin/dev 44c2a70, mac host, Claude Code 2.1.352, `probe.py` (loopback
model, isolated HOME and CLAUDE_CONFIG_DIR, the registered Stop and SessionEnd sweep).
The Monitor fixture prints a synthetic canary; each delivered canary lands as 6 copies
in the transcript. Counts are copies of the canary value; times are from its first
appearance in the transcript until the last copy is redacted (sampled every 25 ms).

| case | n | copies left at the end | redacted | plaintext window |
|---|---|---|---|---|
| normal (turn ends, Stop/SessionEnd run) | 3 | 0/6 each | 6/6 each | 1.86-2.04 s |
| long (the reply after the canary waits 8 s) | 3 | 0/6 each | 6/6 each | 9.78-10.04 s |
| killed (SIGKILL after the canary is in the transcript) | 3 | **6/6 each** | 0 | not bounded |
| killed, then a fresh session in the same project and config | 3 | **6/6 each** | 0 | not bounded |
| killed, then a fresh session in another project (control) | 3 | 6/6 each | 0 | not bounded |
| clean fixture output (control) | 3 | no canary | 0 markers | - |

Every transcript stayed valid JSONL (33/33 rows after a kill, 40/40 otherwise).
The plaintext window of a finished turn grows with the turn: no upper bound.

```bash
PROBE_TMP="$(mktemp -d)" python3 experiments/notification-sweep-583/probe.py --trials 3 --delay 8 --out baseline.jsonl
```

## After the SessionStart sweep (this branch)

Same probe; the registered SessionStart hook is now added from hooks.json.

| case | n | copies left at the end | new session wall time |
|---|---|---|---|
| killed, then a fresh session in the same project and config | 3 | **0/6 each** (6/6 redacted) | 2.55-2.94 s |
| killed, then a fresh session in another project (control) | 3 | 6/6 each, untouched | 1.51-1.56 s |
| killed, no new session | 3 | 6/6 each (nothing has run yet) | - |
| normal | 3 | 0/6 each, plaintext 1.73-1.78 s | - |
| clean fixture output (control) | 3 | no canary, 0 markers | - |

Cost of the hook itself when there is nothing to recover (`start_cost.py`, 30 runs,
mac host, load1 4.4): no earlier transcript p50 70.9 ms, 8 already swept p50 72.5 ms,
one never-swept 20 MiB transcript without notifications p50 82.5 ms.
