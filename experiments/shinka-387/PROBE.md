# ShinkaEvolve probe (#387 step 0)

Source read: SakanaAI/ShinkaEvolve `main` @ `ac57460c52b1a8311c818b87c7ab41d9e5b62d31`
(2026-12-15), installed into `experiments/shinka-387/.venv` (uv, Python 3.12),
`shinka.__version__ == 0.0.8`. Apache-2.0.

## End-to-end run (zero cost)

`probe/run_probe.py` runs the bundled `examples/sine_approx_headless` task for
`num_generations=2` (gen 0 = initial program, gen 1 = one proposal) with
`llm_models=["local/stub@http://127.0.0.1:<port>/v1"]`. `probe/stub_llm.py` is a
stdlib OpenAI-compatible stub that always returns one fixed full rewrite.
Result: rc=0, 1 LLM call, gen 1 scored 0.178 vs initial 0.105, `best/` written.
No model, GPU or money used. The stub proves the wiring, not search quality.

```
LOCAL_OPENAI_API_KEY=stub .venv/bin/python probe/run_probe.py \
  <ShinkaEvolve>/examples/sine_approx_headless <port> <out_dir>
```

## Entry points

- Python: `shinka.core.ShinkaEvolveRunner(evo_config=EvolutionConfig, job_config=LocalJobConfig, db_config=DatabaseConfig, max_evaluation_jobs, max_proposal_jobs, max_db_workers).run()`
- CLI: `shinka_run --task-dir <dir> --results_dir <dir> --num_generations N --set evo.<key>=<val>` (also `shinka_launch` (hydra), `shinka_models`, `shinka_visualize`).

## Evaluator contract (from `shinka/core/wrap_eval.py`, example evaluators)

- Shinka runs `python <eval_program_path> --program_path <candidate file> --results_dir <dir>` as a local subprocess (`LocalJobConfig.time` is the wall cap).
- The evaluator writes `<results_dir>/metrics.json` then `<results_dir>/correct.json` (`{"correct": bool, "error": str|null}`; written last, marks completion).
- `metrics.json`: `combined_score` (float, maximised), `public` (dict, **shown to the LLM** next to the score), `private` (dict, stored only), optional `text_feedback` (shown to the LLM only when `use_text_feedback=True`).
- `run_shinka_eval(program_path, results_dir, experiment_fn_name, num_runs, ...)` is a helper that imports the candidate as a module and calls a function. We do **not** use it: importing would execute candidate code. Our evaluator parses the candidate with `ast.literal_eval` on the `PATTERNS` assignment only.

## Candidate representation

- A candidate is a whole source file; mutation is limited to `EVOLVE-BLOCK-START` / `EVOLVE-BLOCK-END` regions (`shinka/edit/apply_full.py`, `apply_diff.py`). Patch types: `diff`, `full`, `cross`.
- Supported languages (`shinka/utils/languages.py`): python, cpp, cuda, go, rust, swift, json/json5, julia, markdown, fortran, wolfram, verilog. **Bash is not supported.**
- Consequence for #387: the evolved file is `initial.py` holding `PATTERNS = [ r'regex|replacement', ... ]` inside one EVOLVE-BLOCK, expanded from today's bash array (variables such as `WORD_START`, `DB_SCHEME`, PEM fragments are inlined to their literal values). The evaluator still matches with the hook's matcher, `grep -E` (bash ERE), not Python `re`. The proposed diff is translated back to the bash array by hand/script at report time. This is a representation adapter, not a design contradiction: the issue asks for "the same matcher the hook uses", which holds.

## LLM backends (`shinka/llm/providers/`)

- `anthropic`, `openai`, `gemini`, `deepseek`, Azure OpenAI, AWS Bedrock (via model name tables in `pricing.csv`).
- **OpenAI-compatible base_url: yes.** Model name `local/<model>@http(s)://host:port/v1[?api_key_env=VAR]` (`shinka/local_openai_config.py`), uses `chat.completions`. Key env defaults to `LOCAL_OPENAI_API_KEY`.
- `headless/<agent>` drives a subscription CLI through `npx -y @roberttlange/headless`: an npm dependency outside the venv, so out of scope here.
- Embeddings default to `text-embedding-3-small`; set `embedding_model=None` to avoid a second provider (novelty filtering by embedding is then off).

## Cost knobs

- `num_generations` (each generation after 0 = one proposal), `max_proposal_jobs` / `max_evaluation_jobs` (concurrency), `max_patch_resamples`, `max_patch_attempts`, `max_novelty_attempts`.
- `max_api_costs` (USD hard cap, priced from `pricing.csv`; local models price at 0).
- `meta_rec_interval` (extra meta-LLM call every N generations; `None` disables), `llm_kwargs.max_tokens`, `embedding_model=None`.
- Stop rule: none built in beyond `num_generations` / `max_api_costs`; the "no champion change in N generations" stop has to come from our side. (`shinka/utils/eval_stop.py` is early stopping of repeated stochastic evaluation of one program, not a run stop rule.) Plan: a watcher reads `programs.sqlite` and stops the runner after N generations without a new best.

## What the LLM sees (holdout isolation)

Prompts contain: the task system message, the parent program, inspiration programs, `combined_score` + `public` metrics, and `text_feedback` if enabled. `private` metrics are not shown. The evolution evaluator never references the holdout path; holdout is read only by the separate adoption script.

## Observed during the probe

The live scrubber (`credential_value_scrub.sh`) fired on printing `shinka/local_openai_config.py`: the code line `api_key_env_name = api_key_env_values[0].strip()` matches the `LABEL_PREFIX` + `VALUE_PATTERN` assignment shape. It is a false positive on public source code (no secret). It is an `ASSIGNMENT_PREFIXES` FP, outside the `PATTERNS` array this PoC evolves, but it is a good negative-fixture shape (code identifier on the right-hand side).
