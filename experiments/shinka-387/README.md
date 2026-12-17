# #387 ShinkaEvolve PoC: evolving the credential-shape catalog

Nothing here changes a live hook. See `PROBE.md` for ShinkaEvolve's real interface.

| file | role |
|---|---|
| `export_catalog.sh` | prints the live `PATTERNS` + `ALLOWLIST_REGEX` (NUL-separated) |
| `make_initial.py` | writes `initial.py`: `PATTERNS` expanded to a Python list in one EVOLVE-BLOCK |
| `catalog_eval.py` | scorer: `grep -E` detection + allowlist, `sed -E` redaction, validity, 2.0s stress gate |
| `evaluate.py` | Shinka evaluator (evolution fixtures only; parses, never executes the candidate) |
| `gen_fixtures.py` | synthetic fixtures, fixed seeds (`evolution` -> `fixtures/`, `holdout` -> outside the worktree) |
| `controls.py` | positive / negative / isolation controls |
| `run_evo.py` | the budgeted run + stop rule |
| `adopt.py` | the only holdout reader: champion record, `REPORT.md`, `proposed.diff` |

```
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python <ShinkaEvolve checkout>
.venv/bin/python gen_fixtures.py evolution fixtures/evolution.jsonl
.venv/bin/python gen_fixtures.py holdout ~/sanada_backup_persistent/shinka387_holdout/holdout.jsonl
.venv/bin/python make_initial.py && .venv/bin/python controls.py
LOCAL_OPENAI_API_KEY=local .venv/bin/python run_evo.py runs/<name> local/<model>@http://127.0.0.1:<port>/v1
.venv/bin/python adopt.py runs/<name> ~/sanada_backup_persistent/shinka387_holdout/holdout.jsonl
```

Scoring (FN gate > FP > size): a positive is caught only if `grep -E` flags it
(after the hook's allowlist) and no 8-character run of the secret survives the
`sed -E` output (a partial redaction that leaves the tail visible is an FN). A negative is a false positive if `grep -E` flags it or `sed -E` changes
it. `combined_score = 0` on any FN or invalid catalog, else
`1000 - FP - chars/(chars+10000)`.

Promotion (adopt.py): pairwise against the current champion, starting from
today's catalog, on holdout axes known-family FN, new-family FN, FP. Promote
only when no worse on all and better on one. Size is not a holdout axis, so a
pure simplification is reported but not promoted.
