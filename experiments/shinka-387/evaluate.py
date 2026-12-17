"""ShinkaEvolve evaluator for #387. Reads only the evolution fixture set.

Shinka calls: python evaluate.py --program_path <candidate.py> --results_dir <dir>
The candidate is parsed, never imported or executed: only the literal value of
its PATTERNS assignment is read (ast.literal_eval).
"""
import argparse
import ast
import collections
import json
import os
from pathlib import Path

import catalog_eval as ce

FIXTURES = ce.HERE / "fixtures" / "evolution.jsonl"


def parse_patterns(path: str) -> list[str]:
    tree = ast.parse(Path(path).read_text())
    found = [n.value for n in tree.body if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "PATTERNS" for t in n.targets)]
    if len(found) != 1:
        raise ValueError("expected exactly one top-level PATTERNS = [...] assignment")
    value = ast.literal_eval(found[0])
    if not isinstance(value, list) or not all(isinstance(e, str) for e in value):
        raise ValueError("PATTERNS must be a list of strings")
    return value


def families(ids):
    return dict(collections.Counter(i.split("#")[0] for i in ids))


def evaluate(program_path: str) -> tuple[dict, bool, str | None]:
    try:
        entries = parse_patterns(program_path)
    except (SyntaxError, ValueError) as exc:
        return {"combined_score": 0.0, "text_feedback": f"parse error: {exc}"}, False, str(exc)
    _, allowlist = ce.export_catalog()
    fixtures = ce.load_fixtures(FIXTURES)
    r = ce.score(entries, allowlist, fixtures)
    if not r["valid"]:
        msg = "; ".join(r["problems"][:10])
        return {"combined_score": 0.0, "text_feedback": "invalid catalog: " + msg}, False, msg
    by_id = {f["id"]: f for f in fixtures}
    example = lambda ids: {fam: next(by_id[i]["text"] for i in ids if i.startswith(fam + "#"))
                           for fam in families(ids)}
    public = {"false_negatives": len(r["fn"]), "false_positives": len(r["fp"]),
              "entries": r["entries"], "regex_chars": r["size"]}
    feedback = [f"FN by family: {families(r['fn'])}", f"FP by family: {families(r['fp'])}",
                f"one FN example per family: {example(r['fn'])}",
                f"one FP example per family: {example(r['fp'])}",
                "per-entry [index, true positives, false positives]: "
                + str([[i, p["tp"], p["fp"]] for i, p in enumerate(r["per_entry"])])]
    metrics = {"combined_score": ce.combined(r), "public": public,
               "private": {"fn_ids": r["fn"], "fp_ids": r["fp"]},
               "text_feedback": "\n".join(feedback)}
    if r["fn"]:
        return metrics, False, f"false negatives (hard gate): {families(r['fn'])}"
    return metrics, True, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--program_path", required=True)
    ap.add_argument("--results_dir", required=True)
    a = ap.parse_args()
    metrics, correct, error = evaluate(a.program_path)
    os.makedirs(a.results_dir, exist_ok=True)
    Path(a.results_dir, "metrics.json").write_text(json.dumps(metrics, indent=2))
    # correct.json last: Shinka treats it as the completion marker.
    Path(a.results_dir, "correct.json").write_text(json.dumps({"correct": correct, "error": error}))


if __name__ == "__main__":
    main()
