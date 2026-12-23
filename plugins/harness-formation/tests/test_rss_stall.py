#!/usr/bin/env python3
"""A late process listing must not end a memory-monitored worker (#722).

Runs real supervise() monitors at once on a scaled clock: every duration is
multiplied by SCALE, so the 5 s listing limit becomes 0.1 s, the 1 s interval
0.02 s, and a 10 s or 60 s host stall 0.2 s or 1.2 s. During the stall every
listing runs a stand-in that sleeps past the scaled limit, so subprocess raises
a real TimeoutExpired. Workers are real processes; an overrun is a real
allocation, seen by both the listing and libproc.

Scenarios (each prints k/n workers as expected):
  stall-N    all workers miss listings together; on the first sample after the
             stall one worker truly exceeds its limit. Only it is stopped (137).
  escape     a worker allocates during the stall: libproc stops it before the
             stall ends, so a stalled listing is no escape from the limit.
  blind-N    libproc fails too: nobody is stopped during the stall (one notice
             each); the overrun is stopped on the first listing after it.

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
LIMIT_MIB = 64
ALLOC_MIB = 128

# The worker command: sleep, optionally allocate (touching every page), sleep.
CHILD = r"""
import sys, time
alloc_at, end = float(sys.argv[1]), float(sys.argv[2])
if alloc_at:
    time.sleep(max(0, alloc_at - time.time()))
    data = b"x" * (int(sys.argv[3]) << 20)
time.sleep(max(0, end - time.time()))
"""

# The monitor process. Never prints the process table.
MONITOR = r"""
import importlib.util, json, subprocess, sys, time
script, slow, events, stall_from, stall_until, blind, scale, mib = sys.argv[1:9]
stall_from, stall_until, scale = float(stall_from), float(stall_until), float(scale)
spec = importlib.util.spec_from_file_location("darwin_process", script)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
real = subprocess.check_output
def note(kind):
    with open(events, "a") as f:
        f.write(json.dumps({"t": time.time(), "event": kind}) + "\n")
def check_output(args, **kwargs):
    if list(args[:2]) != ["/bin/ps", "-axo"]:
        return real(args, **kwargs)
    kwargs["timeout"] = kwargs["timeout"] * scale
    if stall_from <= time.time() < stall_until:
        note("late")
        return real([slow, *args[1:]], **kwargs)
    return real(args, **kwargs)
subprocess.check_output = check_output
if blind == "1":
    def broken(*args):
        raise OSError("fixture: libproc unavailable")
    host.tree_rss_libproc = broken
rc = host.supervise(int(mib), sys.argv[9:])
note(f"exit {rc}")
sys.exit(rc)
"""


def run(script, home, stall_s, workers, blind=False):
    """workers: list of allocation offsets, as a fraction of the stall (None = never)."""
    work = Path(tempfile.mkdtemp(dir=home))
    slow = work / "slowps"
    slow.write_text('#!/bin/bash\nsleep 1\nexec /bin/ps "$@"\n')
    slow.chmod(0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith("TMUX")}
    env.update(HOME=str(home), HISTFILE="/dev/null", FORMATION_RSS_INTERVAL_S=str(SCALE))
    start = time.time()
    stall_from = start + 0.5
    stall_until = stall_from + stall_s * SCALE
    end = stall_until + 1.5
    procs = []
    for i, at in enumerate(workers):
        alloc_at = 0 if at is None else stall_from + at * (stall_until - stall_from)
        child = [sys.executable, "-I", "-c", CHILD, f"{alloc_at:.3f}", f"{end:.3f}", str(ALLOC_MIB)]
        argv = [sys.executable, "-I", "-c", MONITOR, script, str(slow), str(work / f"events.{i}"),
                str(stall_from), str(stall_until), "1" if blind else "0", str(SCALE), str(LIMIT_MIB), *child]
        procs.append(subprocess.Popen(argv, env=env, stderr=subprocess.PIPE, text=True))
    results = []
    for i, proc in enumerate(procs):
        _, err = proc.communicate(timeout=60)
        path = work / f"events.{i}"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        late = sum(r["event"] == "late" for r in rows)
        at = (rows[-1]["t"] if rows else time.time()) - stall_from
        results.append({"rc": proc.returncode, "late": late, "at": at, "err": err})
    return stall_until - stall_from, results


def report(name, span, results, expect):
    print(f"-- {name}: stall {span:.2f} s scaled, {len(results)} workers (times from stall start)")
    passed = 0
    for i, (r, (want, why)) in enumerate(zip(results, expect)):
        ok = why(r, span)
        print(f"   worker {i}: late listings={r['late']} rc={r['rc']} at {r['at']:+.2f}s"
              f" -> {'ok' if ok else 'WRONG'} ({want})")
        if not ok:
            print("      stderr:", r["err"].strip().splitlines()[-2:])
        passed += ok
    print(f"   {passed}/{len(results)} as expected")
    return passed == len(results)


def survived(notice):
    def check(r, span):
        return (r["rc"] == 0 and r["late"] >= 1 and r["at"] > span
                and r["err"].count(notice) == 1 and r["err"].count("recovered after") == 1)
    return check


def stopped(during):
    def check(r, span):
        return r["rc"] == 137 and r["late"] >= 1 and ((r["at"] < span) if during else (r["at"] >= span))
    return check


def lower_bound(script):
    """An unreadable process never hides an overrun, and never passes as a full reading."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("darwin_process", script)
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    worker = subprocess.Popen(["/bin/sh", "-c", "/bin/sleep 5 & wait"])
    try:
        time.sleep(0.3)
        me, started, limit = os.getpid(), host.process_start(os.getpid()), 1024
        leaf = host.child_pids(worker.pid)[0]
        real = host.resident_kib
        cases = []
        cases.append(host.tree_rss_libproc(me, worker.pid, started, 10 ** 9) == host.tree_rss(me, worker.pid))
        host.resident_kib = lambda pid: None if pid == worker.pid else real(pid)
        try:
            host.tree_rss_libproc(me, worker.pid, started, limit)
            cases.append(False)
        except OSError:
            cases.append(True)  # incomplete and below the limit: no reading
        host.resident_kib = lambda pid: None if pid == worker.pid else limit + 1 if pid == leaf else real(pid)
        cases.append(host.tree_rss_libproc(me, worker.pid, started, limit) > limit)
        try:
            host.tree_rss_libproc(me, worker.pid, started + 1, limit)
            cases.append(False)
        except ValueError:
            cases.append(True)  # recycled root
    finally:
        worker.kill()
        worker.wait()
    print(f"-- libproc lower bound: {sum(cases)}/{len(cases)} (agrees with listing, incomplete refused,"
          " partial overrun stops, recycled root refused)")
    return all(cases)


def main():
    if sys.platform != "darwin":
        print("SKIP: the RSS monitor is macOS only")
        return 0
    script = sys.argv[1] if len(sys.argv) > 1 else str(
        Path(__file__).resolve().parents[1] / "lib" / "darwin_process.py")
    if not lower_bound(script):
        print("FAIL libproc lower bound")
        return 1
    fallback = "measuring worker RSS with libproc"
    blind = "keeping the worker unmonitored"
    keep = ("survives", survived(fallback))
    checks = []
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        for stall in (10, 60):
            # Allocate just after the stall: the first good sample sees it.
            span, results = run(script, home, stall, [None, None, 1.05, None])
            checks.append(report(f"stall-{stall}", span, results,
                                 [keep, keep, ("stopped after the stall", stopped(False)), keep]))
        span, results = run(script, home, 60, [0.3, None])
        checks.append(report("escape", span, results, [("stopped during the stall", stopped(True)), keep]))
        for stall in (10, 60):
            span, results = run(script, home, stall, [0.3, None], blind=True)
            checks.append(report(f"blind-{stall}", span, results,
                                 [("stopped after the stall", stopped(False)), ("survives", survived(blind))]))
    print(f"{'PASS' if all(checks) else 'FAIL'} {sum(checks)}/{len(checks)} stall scenarios")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
