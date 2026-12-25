#!/usr/bin/env python3
"""A late process listing must not end a memory-monitored worker (#722).

Runs real supervise() monitors at once. The test drives one timeline with flag
files, so a loaded host slows it down but does not change its order:

  1. every monitor has taken one normal listing;
  2. the stall flag is set: each listing now runs a stand-in that sleeps 1 s
     against a limit scaled from 5 s to 0.1 s (SCALE), so subprocess raises a
     real TimeoutExpired. Normal listings keep the real 5 s limit;
  3. the stall lasts at least stall_s * SCALE (10 s -> 0.2 s, 60 s -> 1.2 s)
     and until every monitor has missed at least one listing;
  4. the flag is cleared, and the run ends once every survivor has taken a
     normal listing again.

The monitor interval is 0.02 s. Overruns are real allocations (128 MiB against
a 64 MiB limit), measured by libproc with and without the listing.

Scenarios (each prints k/n workers as expected):
  stall-N    all workers miss listings together; just after the stall one
             worker truly exceeds its limit. Only it is stopped (137).
  escape     a worker allocates during the stall: libproc stops it while the
             stall lasts (the stall waits up to 10 s for that).
  blind-N    libproc fails too: nobody is stopped during the stall (one notice
             each, in the footprint log); the overrun is stopped on the first
             listing after it.

Usage: test_rss_stall.py [darwin_process.py]  (defaults to this checkout's lib)
"""
import importlib.util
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

# The worker command: allocate (touching every page) once its flag exists, exit at the end flag.
CHILD = r"""
import os, sys, time
alloc, end = sys.argv[1], sys.argv[2]
data = None
while not os.path.exists(end):
    if alloc and data is None and os.path.exists(alloc):
        data = b"x" * (int(sys.argv[3]) << 20)
    time.sleep(0.005)
"""

# The monitor process. Never prints the process table.
MONITOR = r"""
import importlib.util, json, os, subprocess, sys, time
script, slow, events, stall, blind, scale, mib = sys.argv[1:8]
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
    if os.path.exists(stall):
        note("late")
        kwargs["timeout"] = kwargs["timeout"] * float(scale)
        return real([slow, *args[1:]], **kwargs)
    table = real(args, **kwargs)
    note("ok")
    return table
subprocess.check_output = check_output
if blind == "1":
    def broken(*args):
        raise OSError("fixture: libproc unavailable")
    host.libproc_pids = broken
rc = host.supervise(int(mib), sys.argv[8:])
note(f"exit {rc}")
sys.exit(rc)
"""


def events(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def wait(condition, limit):
    deadline = time.time() + limit
    while not condition():
        if time.time() > deadline:
            return False
        time.sleep(0.01)
    return True


def run(script, home, stall_s, workers, blind=False):
    """workers: when each allocates: None (never), 'during' or 'after' the stall."""
    work = Path(tempfile.mkdtemp(dir=home))
    slow, stall, end = work / "slowps", work / "stall", work / "end"
    slow.write_text('#!/bin/bash\nsleep 1\nexec /bin/ps "$@"\n')
    slow.chmod(0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith("TMUX")}
    env.update(HOME=str(home), HISTFILE="/dev/null", FORMATION_RSS_INTERVAL_S=str(SCALE))
    logs = [work / f"events.{i}" for i in range(len(workers))]
    notices = [work / f"footprint.{i}.log" for i in range(len(workers))]
    allocs = [work / f"alloc.{i}" if when else None for i, when in enumerate(workers)]
    procs = []
    for i, alloc in enumerate(allocs):
        child = [sys.executable, "-I", "-c", CHILD, str(alloc or ""), str(end), str(ALLOC_MIB)]
        argv = [sys.executable, "-I", "-c", MONITOR, script, str(slow), str(logs[i]), str(stall),
                "1" if blind else "0", str(SCALE), str(LIMIT_MIB), *child]
        penv = dict(env)
        penv["FORMATION_FOOTPRINT_LOG"] = str(notices[i])
        procs.append(subprocess.Popen(argv, env=penv, stderr=subprocess.PIPE, text=True))

    def seen(i, kind, after=0.0):
        return any(r["event"] == kind and r["t"] >= after for r in events(logs[i]))

    def done(i):
        return procs[i].poll() is not None

    assert wait(lambda: all(seen(i, "ok") or done(i) for i in range(len(procs))), 30), "no first listing"
    stall.touch()
    stall_from = time.time()
    for i, when in enumerate(workers):
        if when == "during":
            time.sleep(0.3 * stall_s * SCALE)
            allocs[i].touch()
    wait(lambda: False, max(0.0, stall_from + stall_s * SCALE - time.time()))
    wait(lambda: all(seen(i, "late") or done(i) for i in range(len(procs))), 30)
    # An overrun during the stall should be stopped while it lasts; cap the wait.
    wait(lambda: all(done(i) for i, when in enumerate(workers) if when == "during"), 0 if blind else 10)
    stall.unlink()
    stall_until = time.time()
    for i, when in enumerate(workers):
        if when == "after":
            allocs[i].touch()
    wait(lambda: all(done(i) or (not workers[i] and seen(i, "ok", stall_until)) for i in range(len(procs))), 30)
    end.touch()
    results = []
    for i, proc in enumerate(procs):
        _, err = proc.communicate(timeout=30)
        rows = events(logs[i])
        late = sum(r["event"] == "late" for r in rows)
        at = (rows[-1]["t"] if rows else time.time()) - stall_from
        log = notices[i].read_text() if notices[i].exists() else ""
        results.append({"rc": proc.returncode, "late": late, "at": at, "err": err, "log": log})
    return stall_until - stall_from, results


def report(name, span, results, expect):
    print(f"-- {name}: stall {span:.2f} s, {len(results)} workers (times from stall start)")
    passed = 0
    for i, (r, (want, why)) in enumerate(zip(results, expect)):
        ok = why(r, span)
        print(f"   worker {i}: late listings={r['late']} rc={r['rc']} at {r['at']:+.2f}s"
              f" -> {'ok' if ok else 'WRONG'} ({want})")
        if not ok:
            print("      stderr:", r["err"].strip().splitlines()[-2:])
            print("      log:", r["log"].strip().splitlines()[-4:])
        passed += ok
    print(f"   {passed}/{len(results)} as expected")
    return passed == len(results)


def survived(notice):
    def check(r, span):
        return (r["rc"] == 0 and r["late"] >= 1 and r["at"] > span
                and r["log"].count(notice) == 1 and r["log"].count("recovered after") == 1
                and notice not in r["err"] and "recovered after" not in r["err"])
    return check


def stopped(during):
    def check(r, span):
        return (r["rc"] == 137 and r["late"] >= 1
                and ((r["at"] < span) if during else (r["at"] >= span))
                and "exceeded limit" in r["err"] and "exceeded limit" not in r["log"])
    return check


def lower_bound(script):
    """Both walks use the readable footprint as a strict lower bound."""
    spec = importlib.util.spec_from_file_location("darwin_process", script)
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    worker = subprocess.Popen(["/bin/sh", "-c", "/bin/sleep 5 & wait"])
    cases = []

    def case(name, ok, detail=""):
        print(f"   {'ok' if ok else 'WRONG'}: {name} {detail}".rstrip())
        cases.append(ok)

    def refused(error, walk, start):
        try:
            host.tree_footprint(walk(me, worker.pid, start), limit)
        except error:
            return True
        return False

    print("-- footprint lower bound")
    try:
        time.sleep(0.3)
        me, started, limit = os.getpid(), host.process_start(os.getpid()), 1 << 20
        leaf = host.child_pids(worker.pid)[0]
        args = me, worker.pid, started
        # Two live snapshots of a running tree can differ slightly.
        listed = host.tree_footprint(host.listed_pids(*args), 10 ** 9)
        walked = host.tree_footprint(host.libproc_pids(*args), 10 ** 9)
        case("agrees with the listing", min(listed, walked) > 0 and abs(listed - walked) <= max(limit, listed // 50),
             f"(listing {listed} bytes, libproc {walked} bytes)")
        for walk in (host.listed_pids, host.libproc_pids):
            name = walk.__name__
            sizes = {worker.pid: None, leaf: limit - 1}
            host.footprint_bytes = sizes.__getitem__
            case(f"{name} incomplete below the limit is no reading", refused(OSError, walk, started))
            sizes[leaf] = limit
            case(f"{name} incomplete at the limit is no reading", refused(OSError, walk, started))
            sizes[leaf] += 1
            total = host.tree_footprint(walk(*args), limit)
            case(f"{name} partial sum one byte over stops", total == limit + 1)
            case(f"{name} recycled root refused", refused(ValueError, walk, started + 1))
    except (AttributeError, TypeError) as error:
        case("this monitor has the libproc lower-bound path", False, f"({type(error).__name__})")
    finally:
        worker.kill()
        worker.wait()
    print(f"   {sum(cases)}/{len(cases)} as expected")
    return all(cases)


def main():
    if sys.platform != "darwin":
        print("SKIP: the footprint monitor is macOS only")
        return 0
    script = sys.argv[1] if len(sys.argv) > 1 else str(
        Path(__file__).resolve().parents[1] / "lib" / "darwin_process.py")
    fallback = "walking the worker tree with libproc"
    blind = "keeping the worker unmonitored"
    keep = ("survives", survived(fallback))
    checks = [lower_bound(script)]
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        for stall in (10, 60):
            span, results = run(script, home, stall, [None, None, "after", None])
            checks.append(report(f"stall-{stall}", span, results,
                                 [keep, keep, ("stopped after the stall", stopped(False)), keep]))
        span, results = run(script, home, 60, ["during", None])
        checks.append(report("escape", span, results, [("stopped during the stall", stopped(True)), keep]))
        for stall in (10, 60):
            span, results = run(script, home, stall, ["during", None], blind=True)
            checks.append(report(f"blind-{stall}", span, results,
                                 [("stopped after the stall", stopped(False)), ("survives", survived(blind))]))
    print(f"{'PASS' if all(checks) else 'FAIL'} {sum(checks)}/{len(checks)} checks (lower bound + 5 stall scenarios)")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
