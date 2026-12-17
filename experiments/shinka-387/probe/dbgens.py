"""Print (generation, correct, score) for every program in a run's DB (read-only)."""
import sqlite3
import sys

db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
print(db.execute("select generation, correct, round(combined_score, 3) from programs "
                 "order by generation").fetchall())
