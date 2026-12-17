"""Stop-rule check: generations with no program row still advance the stall."""
import sqlite3
import tempfile
from pathlib import Path

from run_evo import STALL, stall_state


def db_with(programs, attempts):
    path = Path(tempfile.mkdtemp()) / "programs.sqlite"
    with sqlite3.connect(path) as c:
        c.execute("create table programs (generation int, combined_score real, correct int)")
        c.execute("create table attempt_log (generation int, stage text, status text)")
        c.executemany("insert into programs values (?, ?, ?)", programs)
        c.executemany("insert into attempt_log values (?, 'proposal', 'failed')", [(g,) for g in attempts])
    return path


# Gen 0 is the best; gens 1..STALL failed without leaving a program row.
best_gen, last = stall_state(db_with([(0, 969.8, 1)], range(1, STALL + 1)))
assert (best_gen, last) == (0, STALL) and last - best_gen >= STALL, (best_gen, last)
# Mixed: incorrect rows and failed attempts, best at gen 3.
best_gen, last = stall_state(db_with([(0, 1.0, 1), (3, 2.0, 1), (5, 0.0, 0)], [7, 9]))
assert (best_gen, last) == (3, 9), (best_gen, last)
# A later equal score is not a new best.
assert stall_state(db_with([(0, 1.0, 1), (4, 1.0, 1)], []))[0] == 0
print("PASS stall_state")
