#!/usr/bin/env python3
"""Footprint state notices stay off the worker pane (#840).

The macOS supervisor appends "recovered", libproc and "cannot measure"
notices to the footprint log. Stderr keeps the limit stop only.
Usage: test_footprint_notices.py [darwin_process.py]
"""
import contextlib
import importlib.util
import io
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path


NOTICES = (
    "primary sample failed, walking the worker tree with libproc: ps down",
    "cannot measure worker footprint, keeping the worker unmonitored and retrying: "
    "ps down; libproc: libproc down",
    "worker footprint measurement recovered after 2 samples",
)
START = "monitoring worker tree footprint"
STOP = "worker tree footprint exceeded limit"


class FakeChild:
    def __init__(self):
        self.pid = os.getpid()
        self.returncode = None

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired(["fixture"], timeout or 0)
        return self.returncode

    def kill(self):
        self.returncode = -9


def load(script):
    spec = importlib.util.spec_from_file_location("darwin_process", script)
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    return host


def run_supervise(host, log_path):
    """Drive ps -> libproc -> unreadable -> ps, then one overrun."""
    child = FakeChild()
    step = {"n": 0}
    os.environ["FORMATION_FOOTPRINT_LOG"] = str(log_path)
    os.environ["FORMATION_RSS_INTERVAL_S"] = "0.01"

    def listed(root, worker, started):
        step["n"] += 1
        if step["n"] in (1, 2):
            raise OSError("ps down")
        return [1]

    def walked(root, worker, started):
        if step["n"] == 1:
            return [1]
        raise OSError("libproc down")

    def total(pids, limit):
        if step["n"] >= 4:
            child.returncode = 0
            return limit + 1
        return 1

    def refuse_stop(*args):
        raise AssertionError("notice path must not stop the tree")

    host.subprocess.Popen = lambda command: child
    host.listed_pids = listed
    host.libproc_pids = walked
    host.tree_footprint = total
    host.stop_tree = refuse_stop
    stderr = io.StringIO()
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)}
    try:
        with contextlib.redirect_stderr(stderr):
            rc = host.supervise(64, [sys.executable, "-c", "pass"])
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    text = log_path.read_text() if log_path.exists() else ""
    return rc, stderr.getvalue(), text


def check(name, ok, detail=""):
    print(f"   {'ok' if ok else 'WRONG'}: {name}{detail}")
    return ok


def main():
    if sys.platform != "darwin":
        print("SKIP: the footprint monitor is macOS only")
        return 0
    script = sys.argv[1] if len(sys.argv) > 1 else str(
        Path(__file__).resolve().parents[1] / "lib" / "darwin_process.py")
    host = load(script)
    for key in list(os.environ):
        if key.startswith("TMUX"):
            del os.environ[key]
    checks = []
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        os.environ["HOME"] = str(home)
        os.environ["HISTFILE"] = "/dev/null"
        log_path = home / "footprint.log"
        rc, err, log = run_supervise(host, log_path)
        checks.append(check("limit stop still exits 137", rc == 137, f" (rc={rc})"))
        checks.append(check("limit stop stays on stderr", STOP in err and STOP not in log))
        checks.append(check("startup line is in the log, not on stderr",
                            START in log and START not in err))
        for notice in NOTICES:
            checks.append(check(f"log has {notice.split(':')[0]}", notice in log and log.count(notice) == 1))
            checks.append(check(f"stderr lacks {notice.split(':')[0]}", notice not in err))
        blocked = home / "blocked"
        blocked.write_text("not a directory")
        rc2, err2, log2 = run_supervise(host, blocked / "footprint.log")
        checks.append(check("unwritable log still stops at the limit",
                            rc2 == 137 and STOP in err2, f" (rc={rc2})"))
        checks.append(check("unwritable log does not fall back to the pane",
                            START not in err2 and all(notice not in err2 for notice in NOTICES)
                            and log2 == ""))
        weird = home / "weird.log"
        if hasattr(host, "write_footprint_notice"):
            os.environ["FORMATION_FOOTPRINT_LOG"] = str(weird)
            raised = False
            try:
                host.write_footprint_notice("sample failed \udcff")
            except (OSError, ValueError, UnicodeError):
                raised = True
            weird_text = weird.read_text(encoding="utf-8") if weird.exists() else ""
            checks.append(check("undecodable notice is logged and does not raise",
                                not raised and weird_text.startswith("formation: sample failed ")
                                and weird_text.endswith("\n") and "\udcff" not in weird_text))
        else:
            checks.append(check("undecodable notice is logged and does not raise",
                                False, " (no log writer)"))
        if not all(checks):
            print("--- stderr ---")
            print(err.rstrip())
            print("--- log ---")
            print(log.rstrip())
            print("--- unwritable stderr ---")
            print(err2.rstrip())
    print(f"{'PASS' if all(checks) else 'FAIL'} {sum(checks)}/{len(checks)} footprint notice checks")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
