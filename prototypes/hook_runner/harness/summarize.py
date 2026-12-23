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
The started lists are written before anything runs: cases.jsonl (gate),
capture/started.tsv (one line per guard call the shim began) and
capture_tests_started.txt (the existing tests). Every started item must have
every file; nothing outside them may appear. The gate FAILS on:
  - a missing file: stdin, old/new out, err, rc, explain, old.ids (gate),
    env/cwd/test (capture), fault and fault.rc and the @fault twin for
    stand-in calls (fault.rc must be 0); old.rc alone may be missing, and
    only as a pinned difference (a test killed today's guard)
  - a comparison that is not byte-equal, unless allowed_differences.json
    pins its id with exactly that old and new (exit, sha256 of stdout,
    sha256 of stderr) and the change class (old kind -> new kind); an
    unused pin
  - an answer that is neither allow nor block for its host ("other"), on
    either side, equal or not. Hosts: agy (ANTIGRAVITY_CONVERSATION_ID, or
    an agy-shaped payload) blocks only on exit 0 with a JSON deny on
    stdout; exit 2 is a hook failure, which agy lets through (allow).
    Others block on exit 2 or a JSON deny on exit 0.
  - a pinned difference where old blocks and new does not, unless its pin
    has reason no-dependency and names its twin "<id>@fault", and that twin
    blocks; any no-dependency pin without its twin
  - an @fault twin that does not block where today's guard blocked
  - a .explain whose exit, stdout or stderr is not the call's, whose kind
    is not the answer's, or whose ids do not fit the kind (allow: only
    allow.* ids); value.leak vs value.bodyfile not what today's value scan
    says about the command alone (credential_patterns.sh, GNU grep)
  - an id that `harness-check rules` does not list (allow.meta and
    allow.template may carry ":P<nn>"); a listed id on fewer than 20
    distinct gate payloads; on a byte-equal gate comparison, ids that
    differ from today's guard's attribution (old.ids)
  - guard sources whose sha256 differs from those the binary's catalog was
    generated from (drift); a missing baseline.txt
  - an existing test failing under the shim but not in the baseline, or a
    started test without both outcomes; a failed go test; an ERE corpus
    built from other than the started lists, or a go test log whose line
    count is not the corpus's

usage: summarize.py --out DIR [--allowed FILE] [--hooks DIR]
"""
import argparse
import collections
import hashlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_diff import payload_bytes  # noqa: E402

MIN_UNIQUE = 20
GATE_FILES = ("stdin", "old.out", "old.err", "old.rc", "old.ids", "new.out", "new.err", "new.rc", "new.explain")
CAPTURE_FILES = ("stdin", "env", "cwd", "test", "old.out", "old.err", "old.rc",
                 "new.out", "new.err", "new.rc", "new.explain")
TWIN_FILES = ("fault", "fault.rc", "new_fault.out", "new_fault.err", "new_fault.rc", "new_fault.explain")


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


def json_deny(out):
    try:
        obj = json.loads(out)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    hso = obj.get("hookSpecificOutput")
    return obj.get("decision") == "deny" or (isinstance(hso, dict) and hso.get("permissionDecision") == "deny")


def kind(a, agy=False):
    """allow / block / other, by the host's protocol."""
    rc, out, _ = a
    if rc is None:
        return "block"  # no answer: only a test that killed today's guard (pinned)
    if out is None:
        return "other"
    if agy:
        if rc == 2:
            return "allow"  # agy lets a failed hook through
        if rc == 0 and not out.strip():
            return "allow"
        return "block" if rc == 0 and json_deny(out) else "other"
    if rc == 2:
        return "block"
    if rc != 0:
        return "other"
    if not out.strip():
        return "allow"
    return "block" if json_deny(out) else "other"


def agy_host(env, payload):
    """lib.sh is_agy_hook's discriminators, read as the host would be."""
    if env.get("ANTIGRAVITY_CONVERSATION_ID"):
        return True
    try:
        obj = json.loads(payload)
    except ValueError:
        return False
    return isinstance(obj, dict) and ("toolCall" in obj or ("conversationId" in obj and "hookEventName" in obj))


def explain_of(d, side, fails, cid):
    raw = read(os.path.join(d, side + ".explain"))
    if raw is None:
        return None
    try:
        e = json.loads(raw)
        e["ids"] = e["ids"] or []
        return e
    except (ValueError, KeyError, TypeError):
        fails.append(f"{cid}: {side}.explain unreadable")
        return None


def need(d, names, cid, fails):
    missing = [n for n in names if not os.path.exists(os.path.join(d, n))]
    # old.rc alone may be missing (a test killed today's guard); the pin decides
    for n in missing:
        if n != "old.rc":
            fails.append(f"{cid}: {n} missing")


def comparisons(out, fails):
    """Every comparison: dicts with id, set, old, new, ids, explain, old_ids, payload key, standin, agy, equal."""
    comps = _comparisons(out, fails)
    for c in comps:
        c["equal"] = None not in c["old"] and None not in c["new"] and c["old"] == c["new"]
    return comps


def started_captures(out, fails):
    rows = read(os.path.join(out, "capture", "started.tsv"))
    if rows is None:
        fails.append("capture/started.tsv missing")
        return []
    return [tuple(l.split("\t", 1)) for l in rows.decode("utf-8", "replace").splitlines() if l]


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
        if not os.path.isdir(d):
            fails.append(f"{cid}: started, no directory")
            continue
        if os.path.exists(os.path.join(d, "error")):
            fails.append(f"{cid}: harness error")
        standin = bool(c.get("stubs"))
        need(d, GATE_FILES + (TWIN_FILES if standin else ()), cid, fails)
        data = payload_bytes(c)
        if read(os.path.join(d, "stdin")) not in (None, data):
            fails.append(f"{cid}: stdin is not the case's payload")
        key = sha(data)
        old = answer(d, "old")
        try:
            old_ids = json.loads(read(os.path.join(d, "old.ids")) or b"null")
        except ValueError:
            old_ids = None
        agy = c["cli"] in ("agy", "agy-env") or agy_host(c["env"], data)
        e = explain_of(d, "new", fails, cid)
        comps.append({"id": cid, "set": "gate inputs" + (" with stand-in tools" if standin else ""),
                      "old": old, "new": answer(d, "new"), "explain": e, "ids": e["ids"] if e else [],
                      "old_ids": old_ids or [], "key": key, "standin": standin, "agy": agy, "payload": data})
        if standin:
            twin(d, cid, "gate inputs, @fault twins", comps[-1], key, comps, fails)
    cap = os.path.join(out, "capture")
    if not os.path.isdir(cap):
        fails.append("capture/ missing")
        return comps
    started = started_captures(out, fails)
    names = {n for n, _ in started}
    dirs = sorted(n for n in os.listdir(cap) if os.path.isdir(os.path.join(cap, n)))
    for n in sorted(set(dirs) - names):
        fails.append(f"capture/{n}: a call directory not in the started list")
    by_test = collections.defaultdict(list)
    for name, test in sorted(started):
        by_test[test].append(name)
    for test, ns in sorted(by_test.items()):
        for i, name in enumerate(ns):
            d = os.path.join(cap, name)
            cid = f"capture/{test}#{i:04d}"
            if not os.path.isdir(d):
                fails.append(f"{cid}: started ({name}), no directory")
                continue
            standin = os.path.exists(os.path.join(d, "standin"))
            need(d, CAPTURE_FILES + (TWIN_FILES if standin else ()), cid, fails)
            if read(os.path.join(d, "test")) not in (None, test.encode()):
                fails.append(f"{cid}: test file disagrees with the started list")
            env = dict(kv.split("=", 1) for kv in (read(os.path.join(d, "env")) or b"").decode(
                "utf-8", "replace").split("\0") if "=" in kv)
            data = read(os.path.join(d, "stdin")) or b""
            old = answer(d, "old")
            e = explain_of(d, "new", fails, cid)
            comps.append({"id": cid, "set": "existing tests" + (" with stand-in tools" if standin else ""),
                          "old": old, "new": answer(d, "new"), "explain": e, "ids": e["ids"] if e else [],
                          "old_ids": None, "key": None, "standin": standin, "agy": agy_host(env, data),
                          "payload": data})
            if standin:
                twin(d, cid, "existing tests, @fault twins", comps[-1], None, comps, fails)
    return comps


def twin(d, cid, set_name, base, key, comps, fails):
    if read(os.path.join(d, "fault.rc")) != b"0":
        fails.append(f"{cid}: stand-in tools faults.py cannot map (fault.rc "
                     f"{read(os.path.join(d, 'fault.rc'))!r}), so no @fault twin")
        return
    fault = (read(os.path.join(d, "fault")) or b"").decode()  # empty: no stand-in shadows a tool
    e = explain_of(d, "new_fault", fails, cid + "@fault")
    comps.append({"id": cid + "@fault", "set": set_name, "old": base["old"], "new": answer(d, "new_fault"),
                  "explain": e, "ids": e["ids"] if e else [], "old_ids": None,
                  "key": key and sha((key + "\0" + fault).encode()), "standin": False, "twin": True,
                  "agy": base["agy"], "payload": base["payload"]})


def check_explain(c, fails):
    e, new = c["explain"], c["new"]
    if e is None or None in new:
        return
    rc, out, err = new
    as_text = (lambda b: b.decode("utf-8", "replace"))
    if e.get("exit") != rc or e.get("stdout") != as_text(out) or e.get("stderr") != as_text(err):
        fails.append(f"{c['id']}: explain (exit {e.get('exit')}) is not the call's answer (exit {rc})")
    k = kind(new, c["agy"])
    ek = e.get("kind")
    want = {"allow": ("allow",), "block": ("deny", "refuse")}.get(k, ())
    # a refusal outside agy's protocol (agy payload, exit 2) is a refuse the host lets through
    if c["agy"] and k == "allow" and rc == 2:
        want = ("refuse",)
    if ek not in want:
        fails.append(f"{c['id']}: explain kind {ek!r} but the answer is {k}")
    deciding = [i for i in c["ids"] if not i.startswith("allow.")]
    if (ek == "allow") == bool(deciding):
        fails.append(f"{c['id']}: explain ids {c['ids']} do not fit kind {ek!r}")


VALUE_SCAN = r'''
source "$1/credential_patterns.sh" || exit 3
while IFS= read -r -d '' c; do
    if printf '%s' "$c" | grep -oE -f <(printf '%s\n' "${PATTERNS[@]%|*}") \
            | grep -qvE "$ALLOWLIST_REGEX|://user:pass(word)?@"; then echo 1; else echo 0; fi
done
'''


def check_value_ids(comps, hooks, fails):
    """value.leak iff today's value scan finds a value in the command alone."""
    todo = [c for c in comps if {"value.leak", "value.bodyfile"} & set(c["ids"])]
    if not todo:
        return
    from ere_lines import command
    cmds = [command(c["payload"])[0] or b"" for c in todo]
    p = subprocess.run(["bash", "-c", VALUE_SCAN, "_", hooks], input=b"".join(x.replace(b"\0", b"") + b"\0"
                                                                             for x in cmds),
                       capture_output=True)
    res = p.stdout.split()
    if p.returncode != 0 or len(res) != len(todo):
        fails.append(f"value scan of {len(todo)} commands failed (rc {p.returncode})")
        return
    for c, r in zip(todo, res):
        want = "value.leak" if r == b"1" else "value.bodyfile"
        if want not in c["ids"]:
            fails.append(f"{c['id']}: ids {c['ids']} but today's value scan says {want}")


def decide(out, allowed, hooks):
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
    stricter = collections.Counter()

    for c in comps:
        old, new, agy = c["old"], c["new"], c["agy"]
        ko, kn = kind(old, agy), kind(new, agy)
        for side, k, a in (("old", ko, old), ("new", kn, new)):
            if k == "other" and None not in a:
                fails.append(f"{c['id']}: {side} answer is neither allow nor block (exit {a[0]}"
                             f"{', agy' if agy else ''})")
        stats[c["set"]]["calls"] += 1
        if c["equal"]:
            stats[c["set"]]["byte-equal"] += 1
        else:
            pin = pins.get(c["id"])
            missing = [f"{s}.{e}" for s, a in (("old", old), ("new", new))
                       for e, v in zip(("rc", "out", "err"), a) if v is None]
            change = f"{ko}->{kn}"
            if pin is None:
                fails.append(f"{c['id']}: differs ({', '.join(missing) + ' missing' if missing else 'bytes'}), "
                             f"not pinned: old {pinform(old)} new {pinform(new)} ({change})")
            elif pin["old"] != pinform(old) or pin["new"] != pinform(new):
                fails.append(f"{c['id']}: differs from its pin: old {pinform(old)} new {pinform(new)}")
            elif pin.get("reason") not in reasons:
                fails.append(f"{c['id']}: pin reason {pin.get('reason')!r} not in reasons")
            elif pin.get("change") != change:
                fails.append(f"{c['id']}: pin change {pin.get('change')!r}, the answers are {change}")
            else:
                used[c["id"]] += 1
                stats[c["set"]]["pinned: " + pin["reason"]] += 1
                stats[c["set"]]["change: " + change] += 1
                if pin["reason"] == "no-dependency" and pin.get("twin") != c["id"] + "@fault":
                    fails.append(f"{c['id']}: no-dependency pin does not name its twin {c['id']}@fault")
                if ko == "block" and kn != "block":
                    t = by_id.get(pin.get("twin") or "")
                    if not (pin["reason"] == "no-dependency" and c["standin"] and t
                            and t["id"] == c["id"] + "@fault" and kind(t["new"], agy) == "block"):
                        fails.append(f"{c['id']}: pinned difference lets through what today's guard blocks "
                                     "(and no blocking @fault twin named in the pin)")
        if c.get("twin"):
            if ko == "block" and kn != "block":
                fails.append(f"{c['id']}: @fault twin {kn} where today's guard blocks"
                             f"{' (agy reads only a JSON deny)' if agy else ''}")
            elif ko != "block" and kn == "block":
                stricter[c["set"]] += 1
        check_explain(c, fails)
        for i in c["ids"]:
            base, _, rule = i.partition(":")
            if not (i in rule_set or (base in ("allow.meta", "allow.template") and rule in rule_set)):
                fails.append(f"{c['id']}: unknown id {i!r}")
    for pid in pins:
        if not used[pid]:
            fails.append(f"pin {pid} matches no differing comparison")
    if os.path.isdir(hooks):
        check_value_ids(comps, hooks, fails)
    else:
        fails.append(f"{hooks}: guard hooks not found (value id check, drift)")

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

    # Drift: the guard files of this run vs those the binary was generated from.
    sb, sr = read(os.path.join(out, "sources_binary.txt")), read(os.path.join(out, "sources_repo.txt"))
    if sb is None or sr is None or not sb.strip():
        fails.append("sources_binary.txt or sources_repo.txt missing")
    elif sb != sr:
        fails.append("guard sources differ from those the binary's catalog was generated from (drift): "
                     + ", ".join(sorted(set(sr.decode().splitlines()) - set(sb.decode().splitlines()))))
    baseline = read(os.path.join(out, "baseline.txt"))
    if baseline is None:
        fails.append("baseline.txt missing")

    started_tests = (read(os.path.join(out, "capture_tests_started.txt")) or b"").decode().split()
    if not started_tests:
        fails.append("capture_tests_started.txt missing or empty")
    tests = read(os.path.join(out, "capture_tests.json"))
    if tests is None:
        fails.append("capture_tests.json missing")
        tests = {}
    else:
        tests = json.loads(tests)
    for t in started_tests:
        if t not in tests:
            fails.append(f"{t}: started, no outcome in capture_tests.json")
    for t in sorted(set(tests) - set(started_tests)):
        fails.append(f"{t}: outcome for a test not in the started list")
    for t in sorted({test for _, test in started_captures(out, [])} - set(started_tests)):
        fails.append(f"{t}: guard calls from a test not in the started list")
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
    ere = read(os.path.join(out, "ere_payloads.json"))
    m = re.search(rb"\b([0-9]+) lines, [0-9]+ rule hits", gt or b"")
    if ere is None:
        fails.append("ere_payloads.json missing")
    else:
        ere = json.loads(ere)
        n_cases = len([1 for c in comps if c["id"].startswith("gate/") and not c.get("twin")])
        n_caps = len(started_captures(out, []))
        if ere["cases"] != n_cases or ere["captures"] != n_caps:
            fails.append(f"ERE corpus from {ere['cases']} cases and {ere['captures']} captured calls, "
                         f"started {n_cases} and {n_caps}")
        if not m or int(m.group(1)) != ere["lines"]:
            fails.append(f"go test ERE log {m.group(1).decode() if m else 'missing'} lines, corpus {ere['lines']}")

    lines += ["## Baseline", "", "```", (baseline or b"").decode().strip(), "```", "",
              "Guard sources (sha256, as the binary's catalog was generated and as in this run's repo):", "",
              "```", (sr or b"").decode().strip(), "```", ""]
    lines += ["## Comparisons (exit code, full stdout, full stderr; byte for byte)", "",
              "| set | calls | byte-equal | pinned (reason: calls) | pinned (old kind -> new kind: calls) |",
              "|---|---:|---:|---|---|"]
    for s, st in stats.items():
        p = "; ".join(f"{k[8:]}: {v}" for k, v in sorted(st.items()) if k.startswith("pinned: ")) or "-"
        ch = "; ".join(f"{k[8:]}: {v}" for k, v in sorted(st.items()) if k.startswith("change: ")) or "-"
        lines.append(f"| {s} | {st['calls']} | {st['byte-equal']} | {p} | {ch} |")
    lines += ["", "Kinds are read by each host's protocol (agy: only exit 0 with a JSON deny blocks). "
              "@fault twins that block where today's guard lets the call through: "
              + (", ".join(f"{s}: {n}" for s, n in stricter.items()) or "none"), ""]
    lines += ["## Rule and path ids the binary reported (from its .explain files)", "",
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
    if m:
        lines += ["", "ERE corpus: " + m.group(0).decode()]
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
    ap.add_argument("--hooks", default="/repo/plugins/harness-core/hooks")
    args = ap.parse_args()
    fails, lines = decide(args.out, json.load(open(args.allowed)), args.hooks)
    head = ["# Gate: " + ("PASS" if not fails else f"FAIL ({len(fails)})"), ""]
    head += [f"- {f}" for f in fails[:300]] + ([""] if fails else [])
    text = "\n".join(head + lines + measure_lines(args.out)) + "\n"
    open(os.path.join(args.out, "gates.md"), "w").write(text)
    print("\n".join(head[:40]))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
