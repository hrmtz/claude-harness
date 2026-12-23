#!/usr/bin/env python3
"""A late process listing must not end a memory-monitored worker (#722).

Runs several real supervise() monitors at once on a scaled clock: every
duration is multiplied by SCALE, so the 5 s listing limit becomes 0.1 s, the
1 s interval 0.02 s, and a 10 s or 60 s host stall 0.2 s or 1.2 s. During the
stall every listing runs a stand-in that sleeps past the (scaled) limit, so
subprocess raises a real TimeoutExpired. On the first listing after the stall
one worker reports an RSS above its limit. Expected: the missed samples end
nobody, and only that one worker is stopped (137).

Usage: test_rss_stall.py [darwin_process.py]  (defaults to this checkout's lib)
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCALE = 0.02
WORKERS = 4
OVERRUN = 2
LIMIT_MIB = 512

# Runs inside each monitor process. Never prints the process table.
MONITOR = r"""
import json, os, runpy, subprocess, sys, time
script, slow, events, stall_from, stall_until, inflate, scale = sys.argv[1:8]
stall_from, stall_until = float(stall_from), float(stall_until)
inflate, scale = inflate == "1", float(scale)
real = subprocess.check_output
inflated = [False]
def note(kind):
    with open(events, "a") as f:
        f.write(json.dumps({"t": time.time(), "event": kind}) + "\n")
def check_output(args, **kwargs):
    if list(args[:2]) != ["/bin/ps", "-axo"]:
        return real(args, **kwargs)
    kwargs["timeout"] = kwargs["timeout"] * scale
    now = time.time()
    if stall_from <= now < stall_until:
        note("late")
        return real([slow, *args[1:]], **kwargs)
    table = real(args, **kwargs)
    if not inflate or now < stall_until:
        note("ok")
        return table
    # Report the worker command far above the limit, as a real overrun would.
    rows = []
    for row in table.splitlines():
        pid, parent, kib = row.split()
        if int(parent) == os.getpid():
            kib = b"%d" % (int(kib) + 4 * 1024 * 1024)
        rows.append(b" ".join([pid, parent, kib]))
    note("over")
    return b"\n".join(rows)
subprocess.check_output = check_output
sys.argv = [script, "supervise", sys.argv[8], *sys.argv[9:]]
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as error:
    note(f"exit {error.code}")
    raise
"""


def scenario(script, stall_s, home):
    run = Path(tempfile.mkdtemp(dir=home))
    slow = run / "slowps"
    # Sleeps far past the scaled 0.1 s limit, so subprocess kills it.
    slow.write_text('#!/bin/bash\nsleep 1\nexec /bin/ps "$@"\n')
    slow.chmod(0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith("TMUX")}
    env.update(HOME=str(home), HISTFILE="/dev/null", FORMATION_RSS_INTERVAL_S=str(SCALE))
    start = time.time()
    stall_from, stall_until = start + 0.3, start + 0.3 + stall_s * SCALE
    # Workers outlive the stall by about 1.5 scaled minutes.
    lifetime = stall_until - start + 90 * SCALE
    procs = []
    for i in range(WORKERS):
        events = run / f"events.{i}"
        argv = [sys.executable, "-I", "-c", MONITOR, script, str(slow), str(events), str(stall_from), str(stall_until),
                "1" if i == OVERRUN else "0", str(SCALE), str(LIMIT_MIB), "/bin/sleep", f"{lifetime:.2f}"]
        procs.append(subprocess.Popen(argv, env=env, stderr=subprocess.PIPE, text=True))
    results = []
    for i, proc in enumerate(procs):
        _, err = proc.communicate(timeout=lifetime + 30)
        rows = [json.loads(line) for line in (run / f"events.{i}").read_text().splitlines()]
        results.append((proc.returncode, rows, err))
    return start, stall_until, results


def check(script, stall_s, home):
    start, stall_until, results = scenario(script, stall_s, home)
    print(f"-- stall {stall_s} s (scaled {stall_s * SCALE:.2f} s), {WORKERS} workers, worker {OVERRUN} overruns after it")
    passed = 0
    for i, (rc, rows, err) in enumerate(results):
        late = sum(r["event"] == "late" for r in rows)
        end = rows[-1]["t"] - start
        print(f"   worker {i}: late listings={late} rc={rc} at +{end:.2f}s "
              f"events={[r['event'] for r in rows if r['event'] != 'ok'][:3]}...")
        want = 137 if i == OVERRUN else 0
        ok = rc == want and late >= 1
        if i == OVERRUN:
            # Stopped only by the real reading, after the stall.
            ok = ok and any(r["event"] == "over" for r in rows) and rows[-1]["t"] >= stall_until
        else:
            ok = ok and "cannot measure worker RSS" in err and "recovered after" in err
        if not ok:
            print("   stderr:", err.strip().splitlines()[-1:])
        passed += ok
    print(f"   {passed}/{WORKERS} workers as expected")
    return passed == WORKERS


def main():
    if sys.platform != "darwin":
        print("SKIP: the RSS monitor is macOS only")
        return 0
    script = sys.argv[1] if len(sys.argv) > 1 else str(
        Path(__file__).resolve().parents[1] / "lib" / "darwin_process.py")
    with tempfile.TemporaryDirectory() as home:
        results = [check(script, stall, Path(home)) for stall in (10, 60)]
    print(f"{'PASS' if all(results) else 'FAIL'} {sum(results)}/{len(results)} stall scenarios")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
