#!/usr/bin/env python3
"""Added dispatcher cost of the #651 size gate, per event and path (synthetic payloads).

Runs the dispatcher before (origin/dev, copied next to the new one so it resolves
the same checkout) and after, N times each, interleaved, and prints p50/p99 in ms.

Usage: dispatch_cost.py --old <old harness-hook> [--runs 60] [--out results.jsonl]
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
NEW = ROOT / "plugins/harness-core/bin/harness-hook"

CASES = {
    # name: (script, payload)
    "pre_gated_small": ("hooks/subaruedit_hex_codec_guard.py",
                        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo ok"}}),
    "pre_gated_60k": ("hooks/subaruedit_hex_codec_guard.py",
                      {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": "echo " + "a" * 60_000}}),
    "pre_not_gated": ("hooks/fat_output_advisor.sh",
                      {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo ok"}}),
    "post_gated_small": ("hooks/fabricated_user_turn_guard.py",
                         {"hook_event_name": "PostToolUse", "session_id": "s", "tool_use_id": "t",
                          "tool_name": "Bash", "tool_input": {"command": "echo ok"}, "tool_response": "ok"}),
    "post_gated_1mb": ("hooks/fabricated_user_turn_guard.py",
                       {"hook_event_name": "PostToolUse", "session_id": "s", "tool_use_id": "t",
                        "tool_name": "Bash", "tool_input": {"command": "cat big"},
                        "tool_response": "x" * 1_000_000}),
    "stop_not_gated": ("hooks/context_lifecycle.py",
                       {"hook_event_name": "Stop", "session_id": "s", "transcript_path": "/nonexistent"}),
}


def once(dispatcher, script, data, env):
    start = time.perf_counter()
    subprocess.run(["bash", str(dispatcher), "harness-core", script], input=data, env=env,
                   capture_output=True, timeout=60)
    return (time.perf_counter() - start) * 1000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", required=True, type=Path)
    ap.add_argument("--runs", type=int, default=60)
    ap.add_argument("--out")
    a = ap.parse_args()
    old = NEW.parent / "harness-hook.before-651"
    shutil.copyfile(a.old, old)
    scratch = Path(tempfile.mkdtemp())
    env = {"HOME": str(scratch), "TMPDIR": str(scratch), "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
           "FABRICATED_USER_TURN_GUARD_STATE_DIR": str(scratch / "futg")}
    try:
        for name, (script, payload) in CASES.items():
            data = json.dumps(payload).encode()
            times = {"before": [], "after": []}
            for _ in range(a.runs):
                for label, dispatcher in (("before", old), ("after", NEW)):
                    times[label].append(once(dispatcher, script, data, env))
            row = {"case": name, "bytes": len(data), "runs": a.runs, "load1": round(os.getloadavg()[0], 2)}
            for label, values in times.items():
                values.sort()
                row[f"{label}_p50_ms"] = round(statistics.median(values), 1)
                row[f"{label}_p99_ms"] = round(values[min(len(values) - 1, int(len(values) * 0.99))], 1)
            row["added_p50_ms"] = round(row["after_p50_ms"] - row["before_p50_ms"], 1)
            print(json.dumps(row), flush=True)
            if a.out:
                with open(a.out, "a") as f:
                    f.write(json.dumps(row) + "\n")
    finally:
        old.unlink()
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    main()
