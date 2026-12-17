"""Adoption step (#387): the only reader of the sealed holdout.

  adopt.py <run_dir> <holdout.jsonl> [--top K]

Starting from today's catalog as champion, compare the run's best correct
candidates (by evolution score) pairwise against the current champion on the
holdout. Promote only if no worse on every holdout axis and better on at least
one. Writes <run_dir>/champion.json, history.jsonl, REPORT.md, proposed.diff.
Nothing is applied to the live hook.
"""
import argparse
import collections
import difflib
import json
import sqlite3
from pathlib import Path

import catalog_eval as ce
import evaluate as ev
import make_initial


def axes(r: dict) -> dict:
    # Lower is better on every axis. Invalid -> worst possible.
    if not r["valid"]:
        return {"known_fn": 10**9, "new_fn": 10**9, "fp": 10**9}
    known = [i for i in r["fn"] if not i.startswith("new_")]
    return {"known_fn": len(known), "new_fn": len(r["fn"]) - len(known), "fp": len(r["fp"])}


def dominates(a: dict, b: dict) -> bool:
    return all(a[k] <= b[k] for k in a) and any(a[k] < b[k] for k in a)


def fam(ids):
    return dict(sorted(collections.Counter(i.split("#")[0] for i in ids).items()))


def per_entry_table(entries, r_evo, r_hold):
    if not (r_evo["valid"] and r_hold["valid"]):
        return "(invalid catalog: " + "; ".join(r_evo.get("problems", []) + r_hold.get("problems", [])) + ")"
    rows = ["FN = flagged by this entry but the value still leaks after redaction; "
            "sole = caught only by this entry (FN if it is removed).\n",
            "| # | evo TP | evo FN | evo sole | evo FP | holdout TP | holdout FN | holdout sole | holdout FP "
            "| ERE (first 60 chars) |", "|---|---|---|---|---|---|---|---|---|---|"]
    for i, e in enumerate(entries):
        a, b = r_evo["per_entry"][i], r_hold["per_entry"][i]
        pat = ce.split_entry(e)[0][:60].replace("|", "\\|")
        rows.append(f"| {i} | {a['tp']} | {a['fn']} | {a['sole']} | {a['fp']} | {b['tp']} | {b['fn']} "
                    f"| {b['sole']} | {b['fp']} | `{pat}` |")
    rows.append(f"| none | | {len(r_evo['fn_unmatched'])} | | | | {len(r_hold['fn_unmatched'])} | | "
                f"| FN no entry flags: evo {fam(r_evo['fn_unmatched'])}, holdout {fam(r_hold['fn_unmatched'])} |")
    return "\n".join(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("holdout")
    ap.add_argument("--top", type=int, default=5)
    a = ap.parse_args()
    run = Path(a.run_dir)
    base, allowlist = ce.export_catalog()
    evo_fx, hold_fx = ce.load_fixtures(ev.FIXTURES), ce.load_fixtures(Path(a.holdout))

    with sqlite3.connect(f"file:{run / 'programs.sqlite'}?mode=ro", uri=True) as c:
        rows = c.execute("select id, generation, combined_score, code from programs where correct = 1 "
                         "order by combined_score desc, generation asc").fetchall()
        last_gen = c.execute("select max(generation) from programs").fetchone()[0]
    tmp = run / "_candidate.py"
    seen, candidates = {tuple(base)}, []
    for pid, gen, score, code in rows:
        tmp.write_text(code)
        entries = ev.parse_patterns(str(tmp))
        if tuple(entries) not in seen:
            seen.add(tuple(entries))
            candidates.append((pid, gen, score, entries))
        if len(candidates) >= a.top:
            break
    tmp.unlink(missing_ok=True)

    champ = {"id": "baseline", "generation": 0, "entries": base,
             "evo": ce.score(base, allowlist, evo_fx), "hold": ce.score(base, allowlist, hold_fx)}
    base_rec = dict(champ)
    history = [{"event": "start", "champion": "baseline", "holdout_axes": axes(champ["hold"])}]
    for pid, gen, score, entries in candidates:
        hold = ce.score(entries, allowlist, hold_fx)
        verdict = dominates(axes(hold), axes(champ["hold"]))
        history.append({"event": "promote" if verdict else "reject", "candidate": pid, "generation": gen,
                        "evolution_score": score, "candidate_axes": axes(hold),
                        "champion_axes": axes(champ["hold"]), "against": champ["id"]})
        if verdict:
            champ = {"id": pid, "generation": gen, "entries": entries,
                     "evo": ce.score(entries, allowlist, evo_fx), "hold": hold}

    (run / "history.jsonl").write_text("".join(json.dumps(h) + "\n" for h in history))
    (run / "champion.json").write_text(json.dumps({
        "id": champ["id"], "generation": champ["generation"], "entries": champ["entries"],
        "evolution": {"fn": len(champ["evo"]["fn"]), "fp": len(champ["evo"]["fp"]),
                      "score": ce.combined(champ["evo"])},
        "holdout_axes": axes(champ["hold"])}, indent=2))
    diff = "".join(difflib.unified_diff(make_initial.render(base).splitlines(True),
                                        make_initial.render(champ["entries"]).splitlines(True),
                                        "baseline (expanded PATTERNS)", "champion (expanded PATTERNS)"))
    (run / "proposed.diff").write_text(diff)
    best = None
    if candidates:  # best evolution candidate, promoted or not, for the reader
        pid, gen, score, entries = candidates[0]
        best = {"id": pid, "generation": gen, "entries": entries,
                "evo": ce.score(entries, allowlist, evo_fx), "hold": ce.score(entries, allowlist, hold_fx)}
        (run / "best_candidate.diff").write_text("".join(difflib.unified_diff(
            make_initial.render(base).splitlines(True), make_initial.render(entries).splitlines(True),
            "baseline (expanded PATTERNS)", f"best evolution candidate {pid} gen {gen}")))

    lines = [f"# #387 ShinkaEvolve PoC report\n",
             f"Run: `{run.name}`, generations reached: {last_gen}, correct candidates: {len(rows)}, "
             f"distinct top candidates compared on holdout: {len(candidates)}.\n",
             f"Champion: **{champ['id']}** (generation {champ['generation']}).\n",
             "| catalog | evo FN | evo FP | evo score | entries | regex chars | holdout known FN | holdout new FN | holdout FP |",
             "|---|---|---|---|---|---|---|---|---|"]
    shown = [("baseline", base_rec), ("champion", champ)]
    if best and best["id"] != champ["id"]:
        shown.append(("best evolution candidate (not promoted)", best))
    for name, rec in shown:
        ax = axes(rec["hold"])
        lines.append(f"| {name} | {len(rec['evo']['fn'])} | {len(rec['evo']['fp'])} | "
                     f"{ce.combined(rec['evo']):.4f} | {rec['evo']['entries']} | {rec['evo']['size']} | "
                     f"{ax['known_fn']} | {ax['new_fn']} | {ax['fp']} |")
    for name, rec in shown:
        lines += [f"\n## {name}: failures by family\n",
                  f"- evolution FN: {fam(rec['evo']['fn'])}", f"- evolution FP: {fam(rec['evo']['fp'])}",
                  f"- holdout FN: {fam(rec['hold']['fn'])}", f"- holdout FP: {fam(rec['hold']['fp'])}",
                  f"\n### {name}: per entry\n", per_entry_table(rec["entries"], rec["evo"], rec["hold"])]
    lines += ["\n## Pairwise history\n", "```", *(json.dumps(h) for h in history), "```",
              "\nProposed change: `proposed.diff` (expanded Python form; translate to the bash array "
              "in a separate, reviewed PR). Not applied to any live hook.\n"]
    (run / "REPORT.md").write_text("\n".join(lines))
    print(f"champion={champ['id']} gen={champ['generation']} axes={axes(champ['hold'])} "
          f"baseline_axes={axes(base_rec['hold'])}")


if __name__ == "__main__":
    main()
