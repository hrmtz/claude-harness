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
