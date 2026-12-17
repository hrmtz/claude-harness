"""Positive / negative controls for the #387 evaluator. Exit 1 on any failure.

positive: the live bash catalog and initial.py score identically, twice.
negative: removing one entry raises FN; every leave-one-out is listed.
isolation: no evolution-side file names the sealed holdout location.
"""
import json
import sys
import tempfile
from pathlib import Path

import catalog_eval as ce
import evaluate as ev

HOLDOUT_MARK = "shinka387_holdout"
failures = []


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


entries, allowlist = ce.export_catalog()
fixtures = ce.load_fixtures(ev.FIXTURES)
live = ce.score(entries, allowlist, fixtures)
from_py = ce.score(ev.parse_patterns(str(ce.HERE / "initial.py")), allowlist, fixtures)
again = ce.score(entries, allowlist, fixtures)
check(live == from_py == again, f"positive: bash catalog == initial.py == rerun "
      f"(score {ce.combined(live)!r}, FN {len(live['fn'])}, FP {len(live['fp'])})")
check(live["valid"] and not live["fn"], "positive: baseline passes the FN hard gate")

with tempfile.TemporaryDirectory() as tmp:  # the evaluator entry point end to end
    sys.argv = ["evaluate.py", "--program_path", str(ce.HERE / "initial.py"), "--results_dir", tmp]
    ev.main()
    m = json.loads(Path(tmp, "metrics.json").read_text())
    c = json.loads(Path(tmp, "correct.json").read_text())
check(m["combined_score"] == ce.combined(live) and c["correct"], "positive: evaluate.py reproduces the score")

loo = []
for i in range(len(entries)):
    r = ce.score(entries[:i] + entries[i + 1:], allowlist, fixtures)
    loo.append((i, len(r["fn"]), len(r["fp"]), ce.combined(r)))
akia = next(i for i, e in enumerate(entries) if e.startswith("AKIA"))
check(loo[akia][1] > 0 and loo[akia][3] < ce.combined(live), f"negative: without entry {akia} (AKIA) FN={loo[akia][1]}")
print("leave-one-out [index, FN, FP] where removal costs no FN (redundant or uncovered):",
      [[i, fn, fp] for i, fn, fp, _ in loo if fn == 0])

evolution_side = ["evaluate.py", "catalog_eval.py", "initial.py", "run_evo.py", "export_catalog.sh"]
leaks = [n for n in evolution_side if (ce.HERE / n).exists() and HOLDOUT_MARK in (ce.HERE / n).read_text()]
check(not leaks, f"isolation: holdout path absent from evolution-side files {leaks}")
sys.exit(1 if failures else 0)
