"""One budgeted ShinkaEvolve run over the #387 catalog (evolution fixtures only).

  run_evo.py <results_dir> <llm_model>
  e.g. run_evo.py runs/r1 local/qwen3.8-flash-next@http://127.0.0.1:18080/v1

Budget: GENERATIONS proposals, serial. Stop rule: STALL generations without a
new best combined_score -> SIGINT the runner (the DB keeps every program).
"""
import os
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path

from shinka.core import EvolutionConfig, ShinkaEvolveRunner
from shinka.database import DatabaseConfig
from shinka.launch import LocalJobConfig

HERE = Path(__file__).resolve().parent
GENERATIONS = int(os.environ.get("SHINKA387_GENERATIONS", 30))  # proposals after gen 0
STALL = 10

TASK = """You are improving a credential-shape regex catalog used to redact secrets
from AI-agent transcripts and to refuse plaintext backups. Each entry is
'ERE|replacement'. The ERE runs under POSIX `grep -E` / `sed -E` on both GNU and
BSD/macOS, so do not use \\w \\s \\d \\b or lookarounds; use bracket expressions
and [[:space:]]. Never use '~'. Keep a <REDACTED...> marker in every replacement.
PATTERNS must stay a plain list of string literals: the evaluator reads it with
ast.literal_eval and never runs code, so no variables, f-strings, concatenation,
comprehensions or *unpacking (any of these scores 0).

Objective, in strict order:
1. Zero false negatives: every known credential shape must still be detected and
   its value removed by the replacement. A single miss scores 0.
2. Fewer false positives on ordinary text (identifiers, URLs with ports or
   versions, prose, module names).
3. A smaller catalog (fewer, shorter regexes); merge duplicates.

Coverage beyond the scored fixtures is welcome when it targets documented
provider token formats with a distinctive prefix. The feedback lists false
negatives and false positives by family, with one example each, and per-entry
true/false positive counts."""


def stall_state(db: Path) -> tuple[int, int]:
    """(generation of the first best correct score, last attempted generation).

    A generation counts as attempted when it left a program row (correct or not)
    or a failed-proposal row in attempt_log: a proposal that never produced an
    evaluable program writes no programs row (r2 gens 4/6/13/19/20)."""
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as c:
        rows = c.execute("select generation, combined_score from programs "
                         "where correct = 1 order by generation").fetchall()
        last = c.execute("select max(g) from (select max(generation) g from programs "
                         "union all select max(generation) from attempt_log)").fetchone()[0] or 0
    best, best_gen = None, 0
    for gen, score in rows:
        if best is None or score > best:
            best, best_gen = score, gen
    return best_gen, last


def stop_watcher(db: Path, pid: int):
    while True:
        time.sleep(30)
        if not db.exists():
            continue
        try:
            best_gen, last = stall_state(db)
        except sqlite3.Error:
            continue
        if last - best_gen >= STALL:
            print(f"[stop rule] no new best since gen {best_gen} (now gen {last}); stopping", flush=True)
            os.kill(pid, signal.SIGINT)
            return


def main():
    out, model = sys.argv[1], sys.argv[2]
    threading.Thread(target=stop_watcher, args=(Path(out) / "programs.sqlite", os.getpid()),
                     daemon=True).start()
    ShinkaEvolveRunner(
        evo_config=EvolutionConfig(
            task_sys_msg=TASK, language="python", init_program_path=str(HERE / "initial.py"),
            results_dir=out, num_generations=GENERATIONS + 1,
            patch_types=["diff", "full"], patch_type_probs=[0.6, 0.4],
            max_patch_resamples=2, max_patch_attempts=1, max_novelty_attempts=1,
            llm_models=[model], llm_dynamic_selection="fixed",
            llm_kwargs={"temperatures": [0.7], "max_tokens": 16000},
            embedding_model=None, meta_rec_interval=None, use_text_feedback=True,
            max_api_costs=0.01,  # local model prices at 0; any paid model stops at once
        ),
        job_config=LocalJobConfig(eval_program_path=str(HERE / "evaluate.py"), time="00:05:00"),
        db_config=DatabaseConfig(num_islands=2, archive_size=20, num_archive_inspirations=2,
                                 num_top_k_inspirations=2),
        max_evaluation_jobs=1, max_proposal_jobs=1, max_db_workers=1, verbose=True,
    ).run()


if __name__ == "__main__":
    main()
