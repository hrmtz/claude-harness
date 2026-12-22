#!/usr/bin/env python3
"""Collect the capture shim's per-call directories into one JSONL.

A call whose PATH starts with a non-system directory ran with stand-in tools
(test_guard_scanner_failclosed.py and similar break python3, jq, grep or sleep
to prove today's guard refuses). The binary has no such dependencies, so those
calls are reported separately as "env-fault", not as equivalence evidence.

usage: collect_capture.py CAPTURE_DIR OUT_JSONL
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_diff import kind, refusal_line  # noqa: E402

SYSTEM_PATH = {"/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"}


def read(d, name, binary=False):
    with open(os.path.join(d, name), "rb") as f:
        data = f.read()
    return data if binary else data.decode("utf-8", "replace")


def main():
    cap, out_path = sys.argv[1], sys.argv[2]
    rows = []
    for name in sorted(os.listdir(cap)):
        d = os.path.join(cap, name)
        if not os.path.isdir(d) or not os.path.exists(os.path.join(d, "new.rc")):
            continue
        env = dict(kv.split("=", 1) for kv in read(d, "env").split("\0") if "=" in kv)
        first = env.get("PATH", "").split(":")[0]
        old = {"exit": int(read(d, "old.rc") or 1), "stdout": read(d, "old.out"), "stderr": read(d, "old.err")}
        new = {"exit": int(read(d, "new.rc") or 1), "stdout": read(d, "new.out"), "stderr": read(d, "new.err")}
        match = old["exit"] == new["exit"] and old["stdout"] == new["stdout"] and (
            old["exit"] != 2 or refusal_line(old["stderr"]) == refusal_line(new["stderr"]))
        try:
            ids = json.loads(read(d, "new.explain"))["ids"] or []
        except (ValueError, KeyError):
            ids = []
        row = {"id": name, "env_fault": first not in SYSTEM_PATH, "old_kind": kind(old), "new_kind": kind(new),
               "match": match, "new_ids": ids,
               "cli": "agy-env" if env.get("ANTIGRAVITY_CONVERSATION_ID") else
                      "grok" if env.get("GROK_SESSION_ID") or env.get("GROK_HOOK_EVENT") else "claude-shape"}
        if not match:
            row.update(old=old, new=new, payload=read(d, "stdin")[:2000], cwd=read(d, "cwd"), path0=first)
        rows.append(row)
    with open(out_path, "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    eq = [r for r in rows if not r["env_fault"]]
    print(f"calls={len(rows)} env_fault={len(rows) - len(eq)} "
          f"mismatch={sum(not r['match'] for r in eq)} env_fault_mismatch={sum(not r['match'] for r in rows if r['env_fault'])}")


if __name__ == "__main__":
    main()
