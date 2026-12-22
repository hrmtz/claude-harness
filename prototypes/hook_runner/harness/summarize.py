#!/usr/bin/env python3
"""Gate tables (markdown) and the gate verdict, from the files the stages write.

The gate FAILS (exit 1; the first lines of gates.md say why) when any of these holds:
  - a gate input or a captured call differs from today's guard (bytes, see
    run_diff.same) and harness/allowed_differences.json does not list it
  - a case or call lacks a result from either side (incomplete, harness error)
  - an answer is neither allow, deny nor refuse (other / errorN) and is not listed
  - a rule, scanner, exemption or refusal path is hit fewer than 20 times
    by the gate inputs, counted from today's guard (hooks.log and its texts)
  - on any gate input the binary's rule ids differ from that attribution
  - an existing test fails under the capture shim but not in the baseline
  - diff rows do not cover every case, or go test did not pass

usage: summarize.py --out DIR [--allowed FILE]
"""
import argparse
import collections
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG = os.path.join(HERE, "..", "guard", "catalog.json")
PATH_IDS = ["exec.tmux", "exec.systemctl", "exec.pkill", "exec.fail", "sops.nested", "sops.uninspectable",
            "value.leak", "value.leak (body file)", "symlink.credential", "allow.meta", "allow.template",
            "refuse.input.size", "refuse.input.invalid", "refuse.command.parse", "refuse.cwd",
            "refuse.bodyfile.read", "refuse.bodyfile.scan", "refuse.sops.scan", "refuse.symlink.scan",
            "refuse.symlink.classify", "refuse.scrub", "refuse.deobf", "refuse.match", "refuse.valuescan", "refuse.serialize",
            "refuse.internal", "refuse.timeout"]
KINDS = ("allow", "deny", "refuse")
MIN_HITS = 20


def load(path):
    return [json.loads(l) for l in open(path)] if os.path.exists(path) else []


def norm_new(ids):
    """The binary also names the exempted rule and the body-file path; old cannot."""
    return {{"value.bodyfile": "value.leak"}.get(i, i.split(":")[0]) for i in ids}


def listed(row, allowed):
    """The allowed_differences entry that covers this row, or None."""
    for entry in allowed:
        m = entry["match"]
        if any(m.get(k) and row.get(k) != m[k] for k in ("source", "intent", "test")):
            continue
        if "incomplete" in m and row.get("incomplete", []) != m["incomplete"]:
            continue
        if m.get("kinds") and [row["old_kind"], row["new_kind"]] not in m["kinds"]:
            continue
        old, new = row.get("old") or {}, row.get("new") or {}
        if m.get("old_text") and not re.search(m["old_text"], (old.get("stdout") or "") + (old.get("stderr") or "")):
            continue
        if m.get("new_text") and not re.search(m["new_text"], (new.get("stdout") or "") + (new.get("stderr") or "")):
            continue
        return entry
    return None


def decide(out, allowed):
    """Everything the gate checks; returns (failures, markdown lines)."""
    fails, lines = [], []
    cases = load(os.path.join(out, "cases.jsonl"))
    diff = load(os.path.join(out, "diff.jsonl"))
    cap = load(os.path.join(out, "capture.jsonl"))
    if [r["id"] for r in diff] != [c["id"] for c in cases]:
        fails.append(f"diff has {len(diff)} rows for {len(cases)} cases")
    rules = [f"P{i + 1:02d}" for i in range(len(json.load(open(CATALOG))["guard_patterns"]))] + PATH_IDS

    lines += ["## Decisions, old guard vs harness-check", "",
              "| input set | calls | allow | deny | refuse | other / error / missing | mismatches | of them listed |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    used = collections.Counter()
    for name, rows in [("gate inputs", [r for r in diff if not r.get("fault")]),
                       ("gate inputs with stand-in tools (replayed as faults)", [r for r in diff if r.get("fault")]),
                       ("existing guard tests, captured", [r for r in cap if not r["env_fault"]]),
                       ("existing tests with stand-in tools (replayed as faults)", [r for r in cap if r["env_fault"]])]:
        k = collections.Counter(r["old_kind"] for r in rows)
        odd = [r for r in rows if r["old_kind"] not in KINDS or r["new_kind"] not in KINDS]
        n_bad = n_listed = 0
        for r in rows:
            if r["match"] and r in odd and not listed(r, allowed):
                fails.append(f"{name}: {r['id']} answered {r['old_kind']} / {r['new_kind']}")
            if r["match"]:
                continue
            n_bad += 1
            entry = listed(r, allowed)
            if entry:
                n_listed += 1
                used[entry["id"]] += 1
            else:
                fails.append(f"{name}: unlisted mismatch {r['id']} ({r['old_kind']} -> {r['new_kind']})")
        lines.append(f"| {name} | {len(rows)} | {k['allow']} | {k['deny']} | {k['refuse']} | {len(odd)} | "
                     f"{n_bad} | {n_listed} |")

    by_src = collections.defaultdict(collections.Counter)
    disagree = collections.Counter()
    for r in diff:
        for rid in set(r["old_ids"]):
            by_src[rid][r["source"]] += 1
        if (r["intent"] == "value.bodyfile" or r["intent"].endswith(":bodyfile")) and "value.leak" in r["old_ids"]:
            by_src["value.leak (body file)"][r["source"]] += 1
        o = set(r["old_ids"]) & set(rules)
        n = norm_new(r["new_ids"]) & set(rules)
        for rid in sorted(o ^ n):
            disagree[rid] += 1
            fails.append(f"id disagreement on {r['id']}: {rid} (old {sorted(o)}, new {sorted(n)})")
    tests_ids = collections.Counter(i for r in cap for i in norm_new(r["new_ids"]))
    tests_ids["value.leak (body file)"] = sum("value.bodyfile" in r["new_ids"] for r in cap)
    lines += ["", "## Per-path counts (attributed from the old guard's hooks.log and texts)", "",
              "| rule / path | corpus | hippo297 | synthetic | total | id disagreements | existing tests (binary ids) |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for rid in rules:
        c = by_src[rid]
        total = c["corpus"] + c["hippo297"] + c["synthetic"]
        if total < MIN_HITS:
            fails.append(f"{rid} hit {total} times (< {MIN_HITS})")
        lines.append(f"| {rid} | {c['corpus']} | {c['hippo297']} | {c['synthetic']} | {total} | "
                     f"{disagree[rid]} | {tests_ids[rid]} |")

    tests_path = os.path.join(out, "capture_tests.json")
    if os.path.exists(tests_path):
        tests = json.load(open(tests_path))
        lines += ["", "## Existing tests: baseline vs under the capture shim", "",
                  "| test | baseline rc | shim rc | baseline failures | failures only under the shim |",
                  "|---|---:|---:|---:|---:|"]
        for t, v in tests.items():
            extra = sorted(set(v["shim"]["failures"]) - set(v["base"]["failures"]))
            if extra or v["shim"]["rc"] != v["base"]["rc"]:
                fails.append(f"{t} fails under the shim (rc {v['base']['rc']} -> {v['shim']['rc']}, "
                             f"{len(extra)} new failures)")
            lines.append(f"| {t} | {v['base']['rc']} | {v['shim']['rc']} | {len(v['base']['failures'])} | {len(extra)} |")
    elif cap:
        fails.append("capture_tests.json missing")

    lines += ["", "## Listed differences (harness/allowed_differences.json)", "", "| id | rows | why |", "|---|---:|---|"]
    for e in allowed:
        lines.append(f"| {e['id']} | {used[e['id']]} | {e['why']} |")

    ex = os.path.join(out, "ere_excluded.tsv")
    if os.path.exists(ex):
        reasons = collections.Counter(l.rstrip("\n").split("\t")[1] for l in open(ex) if "\t" in l)
        lines += ["", "ERE corpus exclusions: " + (", ".join(f"{v} {k}" for k, v in reasons.items()) or "none")]
    gt = os.path.join(out, "go_test.txt")
    if os.path.exists(gt):
        t = open(gt).read()
        if re.search(r"^(--- )?FAIL", t, re.M) or "ok  \tharnesscheck/guard" not in t:
            fails.append("go test did not pass")
    return fails, lines


def measure_lines(out):
    m = os.path.join(out, "measure.json")
    if not os.path.exists(m):
        return []
    ms = json.load(open(m))
    lines = ["", "## Cost per call (medians, alternating rounds in one container)", "",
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
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--allowed", default=os.path.join(HERE, "allowed_differences.json"))
    args = ap.parse_args()
    fails, lines = decide(args.out, json.load(open(args.allowed)))
    head = ["# Gate: " + ("PASS" if not fails else f"FAIL ({len(fails)})"), ""]
    head += [f"- {f}" for f in fails[:200]] + ([""] if fails else [])
    text = "\n".join(head + lines + measure_lines(args.out)) + "\n"
    open(os.path.join(args.out, "gates.md"), "w").write(text)
    print(text)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
