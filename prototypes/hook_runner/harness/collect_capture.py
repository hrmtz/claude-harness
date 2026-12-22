#!/usr/bin/env python3
"""Collect the capture shim's per-call directories into one JSONL, and the
baseline-vs-shim test outcomes into one JSON.

Every started call is a row. A call whose old or new answer is missing is a
row with match=false and "incomplete" set, never dropped. Calls made with
stand-in tools first on PATH carry the harness-check fault they were replayed
with (faults.py); they are compared exactly like the others.

usage: collect_capture.py CAPTURE_DIR LOG_DIR OUT_JSONL OUT_TESTS_JSON
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_diff import answer_ids_old, kind, same, show, text  # noqa: E402

FAILURE = re.compile(rb"^(?:FAIL|ERROR):.*|^not ok\b.*|^FAIL\b.*|.*\bFAILED\b.*", re.M)


def read(d, name):
    try:
        with open(os.path.join(d, name), "rb") as f:
            return f.read()
    except OSError:
        return None


def result(d, side):
    rc = read(d, f"{side}.rc")
    if rc is None or not rc.strip().isdigit():
        return None
    return {"exit": int(rc), "stdout": read(d, f"{side}.out") or b"", "stderr": read(d, f"{side}.err") or b""}


def failures(log):
    return sorted({text(m.group(0))[:200] for m in FAILURE.finditer(log)})


def main():
    cap, logs, out_path, tests_path = sys.argv[1:5]
    rows = []
    for name in sorted(os.listdir(cap)):
        d = os.path.join(cap, name)
        if not os.path.isdir(d):
            continue
        env = dict(kv.split("=", 1) for kv in text(read(d, "env") or b"").split("\0") if "=" in kv)
        old, new = result(d, "old"), result(d, "new")
        fault = text(read(d, "fault") or b"")
        stubs = os.path.join(d, "stubs")
        row = {"id": name, "test": text(read(d, "test") or b""), "fault": fault,
               "fault_rc": text(read(d, "fault.rc") or b""),
               "stubs": sorted(os.listdir(stubs)) if os.path.isdir(stubs) else [],
               "env_fault": bool(fault) or text(read(d, "fault.rc") or b"0") not in ("", "0"),
               "cli": "agy-env" if env.get("ANTIGRAVITY_CONVERSATION_ID") else
                      "grok" if env.get("GROK_SESSION_ID") or env.get("GROK_HOOK_EVENT") else "claude-shape"}
        if old is None or new is None:
            row.update(incomplete=[s for s, r in (("old", old), ("new", new)) if r is None], match=False,
                       old_kind="missing" if old is None else kind(old),
                       new_kind="missing" if new is None else kind(new), old_ids=[])
        else:
            row.update(match=same(old, new), old_kind=kind(old), new_kind=kind(new), old_ids=answer_ids_old(old))
        try:
            row["new_ids"] = json.loads(read(d, "new.explain") or b"{}").get("ids") or []
        except ValueError:
            row["new_ids"] = []
        if not row["match"]:
            row.update(old=show(old), new=show(new), payload=text(read(d, "stdin") or b"")[:2000],
                       cwd=text(read(d, "cwd") or b""))
        rows.append(row)
    with open(out_path, "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    tests = {}
    for side in ("base", "shim"):
        for line in open(os.path.join(logs, side, "rc.tsv")):
            t, rc = line.rstrip("\n").split("\t")
            log = read(os.path.join(logs, side), t + ".log") or b""
            tests.setdefault(t, {})[side] = {"rc": int(rc), "failures": failures(log)}
    with open(tests_path, "w") as f:
        json.dump(tests, f, indent=1)
    print(f"calls={len(rows)} replayed_faults={sum(r['env_fault'] for r in rows)} "
          f"incomplete={sum(bool(r.get('incomplete')) for r in rows)} mismatch={sum(not r['match'] for r in rows)}")


if __name__ == "__main__":
    main()
