#!/usr/bin/env python3
"""The gate verdict, from the raw files the stages leave in OUT_DIR. Dumb and
strict: it classifies nothing it does not have to.

A comparison is one call's old answer against one new answer: exit code,
full stdout bytes, full stderr bytes. Comparisons:
  gate/<case id>           cases.jsonl, files in calls/<case id>/ (old.*, new.*)
  gate/<case id>@fault     the same call, harness-check with the fault the
                           case's stand-in tools map to (new_fault.*)
  capture/<test>#<n>       n-th call of an existing test, files in capture/
  capture/<test>#<n>@fault likewise, for calls with stand-in tools
Every case in cases.jsonl and every directory in capture/ is a started call;
each must have all its files. The gate FAILS on:
  - a missing file (any old/new out, err, rc, explain, old.ids, fault.rc;
    a stand-in call without its @fault twin), or fault.rc not 0
  - a comparison that is not byte-equal, unless allowed_differences.json
    pins its id with exactly that old and new (exit, sha256 of stdout,
    sha256 of stderr; null for a file that is missing); an unused pin
  - a pinned difference where old blocks (deny/refuse/missing) and new
    allows, unless it is a same-environment stand-in comparison whose @fault
    twin blocks
  - an @fault twin that allows where the old guard blocked, or blocks where
    it allowed
  - an id in a .explain that `harness-check rules` does not list (allow.meta
    and allow.template may carry ":P<nn>", the rule they exempt)
  - a listed id the binary reports on fewer than 20 distinct gate payloads
  - on a byte-equal gate comparison, binary ids that differ from the
    attribution from today's guard (old.ids: hooks.log and texts)
  - an existing test failing under the shim but not in the baseline; a
    missing capture_tests.json, rules.txt or go_test.txt; a failed go test

usage: summarize.py --out DIR [--allowed FILE]
"""
import argparse
import collections
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_diff import payload_bytes  # noqa: E402

MIN_UNIQUE = 20


def read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def answer(d, side):
    """(exit, stdout, stderr); None for each file that is missing."""
    rc = read(os.path.join(d, side + ".rc"))
    if rc is not None:
        rc = int(rc) if rc.strip().lstrip(b"-").isdigit() else rc.decode("utf-8", "replace")
    return rc, read(os.path.join(d, side + ".out")), read(os.path.join(d, side + ".err"))


def sha(b):
    return None if b is None else hashlib.sha256(b).hexdigest()


def pinform(a):
    return [a[0], sha(a[1]), sha(a[2])]


def kind(a):
    """allow / block / other, for the safety checks only."""
    rc, out, _ = a
    if rc is None or rc == 2:
        return "block"
    if rc != 0 or out is None:
        return "other"
    if not out.strip():
        return "allow"
    try:
        obj = json.loads(out)
    except ValueError:
        return "other"
    hso = obj.get("hookSpecificOutput") if isinstance(obj, dict) else None
    if isinstance(obj, dict) and (obj.get("decision") == "deny" or
                                  (isinstance(hso, dict) and hso.get("permissionDecision") == "deny")):
        return "block"
    return "other"


def ids_of(d, side, fails, cid):
    raw = read(os.path.join(d, side + ".explain"))
    if raw is None:
        fails.append(f"{cid}: {side}.explain missing")
        return []
    try:
        return json.loads(raw)["ids"] or []
    except (ValueError, KeyError, TypeError):
        fails.append(f"{cid}: {side}.explain unreadable")
        return []


def comparisons(out, fails):
    """Every comparison: dicts with id, set, old, new, ids, old_ids, payload key, standin, equal."""
    comps = _comparisons(out, fails)
    for c in comps:
        c["equal"] = None not in c["old"] and None not in c["new"] and c["old"] == c["new"]
    return comps


def _comparisons(out, fails):
    comps = []
    cases_path = os.path.join(out, "cases.jsonl")
    if not os.path.exists(cases_path):
        fails.append("cases.jsonl missing")
        cases = []
    else:
        cases = [json.loads(l) for l in open(cases_path)]
    for c in cases:
        d = os.path.join(out, "calls", c["id"])
        cid = "gate/" + c["id"]
        if os.path.exists(os.path.join(d, "error")):
            fails.append(f"{cid}: harness error")
        key = sha(payload_bytes(c))
        old = answer(d, "old")
        try:
            old_ids = json.loads(read(os.path.join(d, "old.ids")) or b"null")
        except ValueError:
            old_ids = None
        if old_ids is None:
            fails.append(f"{cid}: old.ids missing")
        standin = bool(c.get("stubs"))
        comps.append({"id": cid, "set": "gate inputs" + (" with stand-in tools" if standin else ""),
                      "old": old, "new": answer(d, "new"), "ids": ids_of(d, "new", fails, cid),
                      "old_ids": old_ids or [], "key": key, "standin": standin})
        if standin:
            twin(d, cid, "gate inputs, @fault twins", old, key, comps, fails)
    cap = os.path.join(out, "capture")
    if not os.path.isdir(cap):
        fails.append("capture/ missing")
        return comps
    by_test = collections.defaultdict(list)
    for name in sorted(os.listdir(cap)):
        d = os.path.join(cap, name)
        if os.path.isdir(d):
            by_test[(read(os.path.join(d, "test")) or b"unknown").decode()].append(d)
    for test, dirs in sorted(by_test.items()):
        for n, d in enumerate(dirs):
            cid = f"capture/{test}#{n:04d}"
            standin = os.path.exists(os.path.join(d, "standin"))
            old = answer(d, "old")
            comps.append({"id": cid, "set": "existing tests" + (" with stand-in tools" if standin else ""),
                          "old": old, "new": answer(d, "new"), "ids": ids_of(d, "new", fails, cid),
                          "old_ids": None, "key": None, "standin": standin})
            if standin:
                twin(d, cid, "existing tests, @fault twins", old, None, comps, fails)
    return comps


def twin(d, cid, set_name, old, key, comps, fails):
    if read(os.path.join(d, "fault.rc")) != b"0":
        fails.append(f"{cid}: stand-in tools faults.py cannot map (fault.rc "
                     f"{read(os.path.join(d, 'fault.rc'))!r}), so no @fault twin")
        return
    fault = (read(os.path.join(d, "fault")) or b"").decode()
    comps.append({"id": cid + "@fault", "set": set_name, "old": old, "new": answer(d, "new_fault"),
                  "ids": ids_of(d, "new_fault", fails, cid + "@fault"), "old_ids": None,
                  "key": key and sha((key + "\0" + fault).encode()), "standin": False, "twin": True})


def decide(out, allowed):
    fails, lines = [], []
    rules_raw = read(os.path.join(out, "rules.txt"))
    if rules_raw is None:
        fails.append("rules.txt missing")
    rules = [l.split("\t")[0] for l in (rules_raw or b"").decode().splitlines() if l.strip()]
    rule_set = set(rules)
    comps = comparisons(out, fails)
    by_id = {c["id"]: c for c in comps}
    pins = allowed.get("pins", {})
    reasons = allowed.get("reasons", {})
    used = collections.Counter()
    stats = collections.defaultdict(collections.Counter)

    for c in comps:
        old, new = c["old"], c["new"]
        missing = [f"{s}.{e}" for s, a in (("old", old), ("new", new)) for e, v in zip(("rc", "out", "err"), a)
                   if v is None]
        equal = c["equal"]
        stats[c["set"]]["calls"] += 1
        if equal:
            stats[c["set"]]["byte-equal"] += 1
        else:
            pin = pins.get(c["id"])
            if pin is None:
                fails.append(f"{c['id']}: differs ({', '.join(missing) + ' missing' if missing else 'bytes'}), "
                             f"not pinned: old {pinform(old)} new {pinform(new)}")
            elif pin["old"] != pinform(old) or pin["new"] != pinform(new):
                fails.append(f"{c['id']}: differs from its pin: old {pinform(old)} new {pinform(new)}")
            elif pin.get("reason") not in reasons:
                fails.append(f"{c['id']}: pin reason {pin.get('reason')!r} not in reasons")
            else:
                used[c["id"]] += 1
                stats[c["set"]]["pinned: " + pin["reason"]] += 1
                if kind(old) == "block" and kind(new) != "block":
                    t = by_id.get(c["id"] + "@fault")
                    if not (c["standin"] and t and kind(t["new"]) == "block"):
                        fails.append(f"{c['id']}: pinned difference lets through what today's guard blocks "
                                     "(and no blocking @fault twin)")
        if c.get("twin") and (kind(old) == "block") != (kind(new) == "block"):
            fails.append(f"{c['id']}: @fault twin {kind(new)} where today's guard {kind(old)}")
        for i in c["ids"]:
            base, _, rule = i.partition(":")
            if not (i in rule_set or (base in ("allow.meta", "allow.template") and rule in rule_set)):
                fails.append(f"{c['id']}: unknown id {i!r}")
    for pid in pins:
        if not used[pid]:
            fails.append(f"pin {pid} matches no differing comparison")

    unique = collections.defaultdict(set)
    calls = collections.Counter()
    cap = collections.Counter()
    disagree = collections.Counter()
    for c in comps:
        names = {i.split(":")[0] for i in c["ids"]}
        for i in names:
            if c["key"]:
                unique[i].add(c["key"])
                calls[i] += 1
            else:
                cap[i] += 1
        if c["id"].startswith("gate/") and not c.get("twin") and c["equal"]:
            new = {"value.leak" if i == "value.bodyfile" else i for i in names} & rule_set
            old = set(c["old_ids"]) & rule_set
            for i in sorted(old ^ new):
                disagree[i] += 1
                fails.append(f"{c['id']}: binary id {i} disagrees with today's guard (old {sorted(old)}, "
                             f"new {sorted(new)})")
    for i in rules:
        if len(unique[i]) < MIN_UNIQUE:
            fails.append(f"{i}: {len(unique[i])} distinct gate payloads (< {MIN_UNIQUE})")

    tests = read(os.path.join(out, "capture_tests.json"))
    if tests is None:
        fails.append("capture_tests.json missing")
        tests = {}
    else:
        tests = json.loads(tests)
    for t, v in tests.items():
        if "base" not in v or "shim" not in v:
            fails.append(f"{t}: ran on one side only")
            continue
        extra = sorted(set(v["shim"]["failures"]) - set(v["base"]["failures"]))
        if extra or v["shim"]["rc"] != v["base"]["rc"]:
            fails.append(f"{t}: fails under the shim (rc {v['base']['rc']} -> {v['shim']['rc']}, {len(extra)} new)")
    gt = read(os.path.join(out, "go_test.txt"))
    if gt is None:
        fails.append("go_test.txt missing")
    elif re.search(rb"^(--- )?FAIL", gt, re.M) or b"ok  \tharnesscheck/guard" not in gt \
            or b"ok  \tharnesscheck/cmd/harness-check" not in gt:
        fails.append("go test did not pass")

    lines += ["## Comparisons (exit code, full stdout, full stderr; byte for byte)", "",
              "| set | calls | byte-equal | pinned (reason: calls) |", "|---|---:|---:|---|"]
    for s, st in stats.items():
        p = "; ".join(f"{k[8:]}: {v}" for k, v in sorted(st.items()) if k.startswith("pinned: ")) or "-"
        lines.append(f"| {s} | {st['calls']} | {st['byte-equal']} | {p} |")
    lines += ["", "## Rule and path ids the binary reported (from its .explain files)", "",
              "| id | distinct gate payloads | gate calls | existing-test calls | disagreements with today's guard |",
              "|---|---:|---:|---:|---:|"]
    for i in rules:
        lines.append(f"| {i} | {len(unique[i])} | {calls[i]} | {cap[i]} | {disagree[i]} |")
    lines += ["", "## Existing tests: baseline vs under the capture shim", "",
              "| test | baseline rc | shim rc | baseline failures | failures only under the shim |",
              "|---|---:|---:|---:|---:|"]
    for t, v in tests.items():
        if "base" in v and "shim" in v:
            extra = set(v["shim"]["failures"]) - set(v["base"]["failures"])
            lines.append(f"| {t} | {v['base']['rc']} | {v['shim']['rc']} | {len(v['base']['failures'])} | {len(extra)} |")
    lines += ["", "## Pin reasons (harness/allowed_differences.json)", "", "| reason | pins | why |", "|---|---:|---|"]
    per_reason = collections.Counter(p.get("reason") for p in pins.values())
    for r, why in reasons.items():
        lines.append(f"| {r} | {per_reason[r]} | {why} |")
    ex = read(os.path.join(out, "ere_excluded.tsv"))
    if ex is not None:
        n = collections.Counter(l.split(b"\t")[1].decode() for l in ex.splitlines() if b"\t" in l)
        lines += ["", "ERE corpus exclusions: " + (", ".join(f"{v} {k}" for k, v in n.items()) or "none")]
    return fails, lines


def measure_lines(out):
    m = os.path.join(out, "measure.json")
    if not os.path.exists(m):
        return []
    ms = json.load(open(m))
    lines = ["", "## Cost per call (medians, alternating rounds in one container; no stand-in tools)", "",
             "| sample | old ms | new ms | old PIDs | new PIDs | old peak KiB | new peak KiB |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for name, s in ms["samples"].items():
        lines.append(f"| {name} | {s['old']['wall_ms']['median']} | {s['new']['wall_ms']['median']} | "
                     f"{s['old']['pids']['median']} | {s['new']['pids']['median']} | "
                     f"{round(s['old']['mem_kib']['median'])} | {round(s['new']['mem_kib']['median'])} |")
    a = ms["all_cases"]
    lines += ["", f"All {a.get('n', '')} gate inputs without stand-in tools, once each: "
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
    head += [f"- {f}" for f in fails[:300]] + ([""] if fails else [])
    text = "\n".join(head + lines + measure_lines(args.out)) + "\n"
    open(os.path.join(args.out, "gates.md"), "w").write(text)
    print("\n".join(head[:40]))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
