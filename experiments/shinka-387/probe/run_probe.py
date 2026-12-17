"""Run ShinkaEvolve's bundled sine example for 2 generations against stub_llm.py."""
import sys
from pathlib import Path
from shinka.core import EvolutionConfig, ShinkaEvolveRunner
from shinka.database import DatabaseConfig
from shinka.launch import LocalJobConfig

task = Path(sys.argv[1])  # ShinkaEvolve/examples/sine_approx_headless
port, out = sys.argv[2], sys.argv[3]
runner = ShinkaEvolveRunner(
    evo_config=EvolutionConfig(
        patch_types=["full"], patch_type_probs=[1.0], num_generations=2,
        max_patch_resamples=1, max_patch_attempts=1, language="python",
        llm_models=[f"local/stub@http://127.0.0.1:{port}/v1"], llm_dynamic_selection="fixed",
        llm_kwargs={"temperatures": [0.0], "max_tokens": 512},
        embedding_model=None, meta_rec_interval=None, max_novelty_attempts=1,
        init_program_path=str(task / "initial.py"), results_dir=out, max_api_costs=0.01,
    ),
    job_config=LocalJobConfig(eval_program_path=str(task / "evaluate.py"), time="00:01:00"),
    db_config=DatabaseConfig(num_islands=1, archive_size=4, num_archive_inspirations=0, num_top_k_inspirations=0),
    max_evaluation_jobs=1, max_proposal_jobs=1, max_db_workers=1, verbose=True,
)
runner.run()
