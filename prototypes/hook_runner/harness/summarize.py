#!/usr/bin/env python3
"""Gate tables (markdown) from diff.jsonl, capture.jsonl and measure.json.

Per-rule counts come from today's guard only: hooks.log lines and its own
deny/refusal texts (run_diff.old_ids). The binary's own IDs are used only to
report where the two attributions disagree.

usage: summarize.py --out DIR   (reads DIR/*.jsonl, writes DIR/gates.md)
"""
import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
CATALOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "guard", "catalog.json")
SCANNER_IDS = ["exec.tmux", "exec.systemctl", "exec.pkill", "exec.fail", "sops.nested", "sops.uninspectable",
               "value.leak", "value.leak (body file)", "symlink.credential", "allow.meta", "allow.template", "refuse.input.size",
               "refuse.input.invalid", "refuse.command.parse", "refuse.bodyfile.read",
               "refuse.bodyfile.scan", "refuse.sops.scan"]


def load(path):
    return [json.loads(l) for l in open(path)] if os.path.exists(path) else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    diff = load(os.path.join(args.out, "diff.jsonl"))
    cap = load(os.path.join(args.out, "capture.jsonl"))
    rules = [f"P{i + 1:02d}" for i in range(len(json.load(open(CATALOG))["guard_patterns"]))] + SCANNER_IDS
    lines = ["## Decisions, old guard vs harness-check", "",
             "| input set | calls | allow | deny | refuse | mismatches |", "|---|---:|---:|---:|---:|---:|"]
    for name, rows in [("gate inputs (corpus + hippo297 + synthetic)", diff),
                       ("existing guard tests, captured", [r for r in cap if not r["env_fault"]]),
                       ("existing tests with stand-in tools on PATH (env-fault)", [r for r in cap if r["env_fault"]])]:
        k = collections.Counter(r["old_kind"] for r in rows)
        lines.append(f"| {name} | {len(rows)} | {k['allow']} | {k['deny']} | {k['refuse']} | "
                     f"{sum(not r['match'] for r in rows)} |")
    by_src = collections.defaultdict(collections.Counter)
    for r in diff:
        for rid in set(r["old_ids"]):
            by_src[rid][r["source"]] += 1
        # Old's #361 log line does not say where the value was; the input set
        # does: body-file cases put the value only in the file.
        if r["intent"] in ("value.bodyfile",) or r["intent"].endswith(":bodyfile"):
            if "value.leak" in r["old_ids"]:
                by_src["value.leak (body file)"][r["source"]] += 1
    for r in cap:
        for rid in set(r["new_ids"]):
            by_src[rid]["tests (binary ids)"] += 1
    disagree = collections.Counter()
    for r in diff:
        o = {i for i in r["old_ids"] if i in rules}
        # The binary names the exempted rule and the body-file path; old cannot.
        n = {{"value.bodyfile": "value.leak"}.get(i, i.split(":")[0]) for i in r["new_ids"]}
        n = {i for i in n if i in rules}
        for rid in o ^ n:
            disagree[rid] += 1
    lines += ["", "## Per-rule counts (attributed from the old guard's hooks.log and texts)", "",
              "| rule | corpus | hippo297 | synthetic | total | id disagreements | existing tests |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    low = []
    for rid in rules:
        c = by_src[rid]
        total = c["corpus"] + c["hippo297"] + c["synthetic"]
        if total < 20:
            low.append(rid)
        lines.append(f"| {rid} | {c['corpus']} | {c['hippo297']} | {c['synthetic']} | {total} | "
                     f"{disagree[rid]} | {c['tests (binary ids)']} |")
    lines += ["", f"Rules under 20: {', '.join(low) or 'none'}"]
    cli = collections.Counter(r["cli"] for r in diff)
    lines += ["", "CLI payload shapes: " + ", ".join(f"{k} {v}" for k, v in sorted(cli.items()))]
    m = os.path.join(args.out, "measure.json")
    if os.path.exists(m):
        ms = json.load(open(m))
        lines += ["", "## Cost per call (medians, alternating rounds in one container)", "",
                  "| sample | old ms | new ms | old PIDs | new PIDs | old peak KiB | new peak KiB |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        for name, s in ms["samples"].items():
            lines.append(f"| {name} | {s['old']['wall_ms']['median']} | {s['new']['wall_ms']['median']} | "
                         f"{s['old']['pids']['median']} | {s['new']['pids']['median']} | "
                         f"{round(s['old']['mem_kib']['median'])} | {round(s['new']['mem_kib']['median'])} |")
        a = ms["all_cases"]
        lines += ["", "All gate inputs once each: "
                  f"PIDs old median {a['old']['pids']['median']} (max {a['old']['pids']['max']}), "
                  f"new median {a['new']['pids']['median']} (max {a['new']['pids']['max']}); "
                  f"peak KiB old median {round(a['old']['mem_kib']['median'])} (max {round(a['old']['mem_kib']['max'])}), "
                  f"new median {round(a['new']['mem_kib']['median'])} (max {round(a['new']['mem_kib']['max'])})",
                  "", "| parallel wait (baseline allow) | old median ms | new median ms |", "|---|---:|---:|"]
        for k, v in ms["parallel"].items():
            lines.append(f"| {k} | {v['old']['median']} | {v['new']['median']} |")
    open(os.path.join(args.out, "gates.md"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
