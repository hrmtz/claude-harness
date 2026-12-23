#!/usr/bin/env python3
"""Cost of the SessionStart sweep when there is nothing to recover (#583).

Runs the hook from this checkout in an isolated HOME for a project folder with
(a) no earlier transcripts, (b) 8 earlier transcripts already swept (cursor at the
end), and (c) one earlier transcript of the given size never swept but with no
notification (a pre-existing file). Prints p50/p95 wall time in ms.

Usage: start_cost.py [--runs 30] [--mib 20]
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HOOK = Path(__file__).resolve().parents[2] / "plugins/harness-core/hooks/credential_notification_scrub.py"


def name(index):
    return f"{index:08x}-0000-4000-8000-{index:012x}.jsonl"


def run(home, current):
    payload = {"hook_event_name": "SessionStart", "session_id": current.name[:-6],
               "transcript_path": str(current), "source": "startup"}
    start = time.perf_counter()
    subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload).encode(), capture_output=True,
                   env={"HOME": str(home), "PATH": os.environ["PATH"], "HARNESS_CHASSIS": "claude"}, timeout=60)
    return (time.perf_counter() - start) * 1000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=30)
    ap.add_argument("--mib", type=int, default=20)
    a = ap.parse_args()
    row = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "x" * 1000}}) + "\n"
    for case in ("none", "swept8", "unswept"):
        home = Path(tempfile.mkdtemp())
        folder = home / ".claude/projects/-work"
        folder.mkdir(parents=True)
        current = folder / name(99)
        if case == "swept8":
            for index in range(1, 9):
                (folder / name(index)).write_text(row * 1000)
            run(home, current)  # first start sweeps them and saves the cursors
        elif case == "unswept":
            with (folder / name(1)).open("w") as out:
                out.write(row * (a.mib * 1024 * 1024 // len(row)))
        times = []
        for _ in range(a.runs):
            if case == "unswept":
                shutil.rmtree(home / ".claude/state", ignore_errors=True)  # never swept, each time
            times.append(run(home, current))
        times.sort()
        print(json.dumps({"case": case, "runs": a.runs, "mib": a.mib if case == "unswept" else None,
                          "p50_ms": round(statistics.median(times), 1),
                          "p95_ms": round(times[int(len(times) * 0.95) - 1], 1),
                          "load1": round(os.getloadavg()[0], 2)}), flush=True)
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
