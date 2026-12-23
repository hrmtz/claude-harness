#!/usr/bin/env python3
"""Cost of the SessionStart sweep when there is nothing to recover (#583).

Runs the hook from this checkout in an isolated HOME for a project folder with
(a) no earlier transcripts, (b) 8 earlier transcripts already swept (cursor at the
end), and (c) one earlier transcript of the given size never swept but with no
notification (a pre-existing file), (d) 300 transcripts from before the rollout
(never seen: skipped without a notice), and (e) the worst allowed case: 8 transcripts
of killed sessions, each with two delivered canaries and 31 MiB of unswept rows (8 files,
just under 256 MiB: both limits reached), plus a ninth left over. Prints p50/p95 wall time of the hook in ms; for
(e) also when the background sweep finished. The canary is synthetic.

Usage: start_cost.py [--runs 30] [--mib 20] [--cases ...]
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
import hashlib

HOOK = Path(__file__).resolve().parents[2] / "plugins/harness-core/hooks/credential_notification_scrub.py"


def name(index):
    return f"{index:08x}-0000-4000-8000-{index:012x}.jsonl"


CANARY = "SERVICE_" + "TOKEN=" + "aB2" * 12  # synthetic, as in probe.py


def dead(home, path):
    child = subprocess.Popen(["true"])
    child.wait()
    folder = home / ".claude/state/credential_scrub/notifications"
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(os.fsencode(str(path))).hexdigest()
    (folder / f"{digest}.live").write_text(f"{child.pid} gone")


def delivered():
    prompt = ("<task-notification>\n<task-id>t</task-id>\n<tool-use-id>launch</tool-use-id>\n"
              f"<event>{CANARY}</event>\n</task-notification>")
    return json.dumps({"type": "queue-operation", "operation": "enqueue", "content": prompt}) + "\n"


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
    ap.add_argument("--cases", nargs="+", default=["none", "swept8", "unswept", "unseen300", "caps"])
    a = ap.parse_args()
    row = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "x" * 1000}}) + "\n"
    for case in a.cases:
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
        elif case == "unseen300":
            for index in range(1, 301):
                (folder / name(index)).write_text(delivered() + row * 10)
        if case == "caps":
            times, finished = [], []
            for _ in range(min(a.runs, 3)):
                shutil.rmtree(home / ".claude", ignore_errors=True)
                folder.mkdir(parents=True)
                for index in range(1, 10):
                    path = folder / name(index)
                    with path.open("w") as out:
                        out.write(delivered())
                        out.write(row * (31 * 1024 * 1024 // len(row)))
                        out.write(delivered())
                    dead(home, path)
                began = time.perf_counter()
                times.append(run(home, current))
                while any(CANARY.encode() in (folder / name(i)).read_bytes() for i in range(2, 10)):
                    time.sleep(0.5)
                    if time.perf_counter() - began > 600:
                        break
                finished.append(round(time.perf_counter() - began, 1))
            times.sort()
            print(json.dumps({"case": case, "runs": len(times), "hook_ms": [round(t, 1) for t in times],
                              "background_done_s": finished, "load1": round(os.getloadavg()[0], 2)}),
                  flush=True)
            shutil.rmtree(home, ignore_errors=True)
            continue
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
