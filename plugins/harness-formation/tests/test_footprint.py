#!/usr/bin/env python3
"""Exercise both macOS tree walks with real RSS below the cap (#736).

Usage: test_footprint.py [darwin_process.py] (pass an older monitor as a control).
"""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

LIMIT_MIB = 64

# A release kernel can decline MADV_PAGEOUT. Keep the nonvolatile object
# charged but remove its page mappings in that case, without host pressure.
CHILD = r"""
import ctypes as c, errno, mmap, os, subprocess, sys, time
from pathlib import Path
home = Path.home()
lib = c.CDLL(None, use_errno=True)
task = c.c_uint.in_dll(lib, "mach_task_self_")
size = int(sys.argv[1]) << 20
addr = c.c_void_p()
assert lib.mach_vm_allocate(task, c.byref(addr), c.c_uint64(size), 1 | 2) == 0  # ANYWHERE | PURGABLE
c.memset(addr, 0x78, size)
if lib.madvise(addr, size, 10):  # MADV_PAGEOUT
    assert c.get_errno() in (errno.ENOTSUP, errno.EINVAL)
    assert lib.mprotect(addr, size, 0) == 0  # PROT_NONE
pages = (c.c_uint8 * (size // mmap.PAGESIZE))()
assert lib.mincore(addr, size, pages) == 0
out = sum(bool(p & 0x20) for p in pages)  # MINCORE_PAGED_OUT
ps = int(subprocess.check_output(["/bin/ps", "-o", "rss=", "-p", str(os.getpid())]))
usage = (c.c_uint64 * 12)()
assert lib.proc_pid_rusage(os.getpid(), 0, c.byref(usage)) == 0
(home / "sample").write_text(f"{ps} {usage[8]} {usage[9]} {out} {len(pages)}")
(home / "ready").touch()
for _ in range(1000):
    if (home / "end").exists():
        sys.exit(0)
    time.sleep(0.01)
sys.exit("monitor did not sample the worker")
"""


def run(host, home, fallback, mib):
    real = subprocess.check_output
    calls = 0

    def listing(args, **kwargs):
        nonlocal calls
        assert args[:2] == ["/bin/ps", "-axo"]
        # Never sample the short resident peak while the child touches the pages.
        deadline = time.monotonic() + 10
        while not (home / "ready").exists():
            assert time.monotonic() < deadline, "child did not prepare the allocation"
            time.sleep(0.01)
        calls += 1
        if calls == 3:
            (home / "end").touch()
        if fallback:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        return real(args, **kwargs)

    notices = io.StringIO()
    notice_path = home / "notices.log"
    os.environ.update(HOME=str(home), HISTFILE="/dev/null", FORMATION_RSS_INTERVAL_S="0.05",
                      FORMATION_FOOTPRINT_LOG=str(notice_path))
    with patch.object(subprocess, "check_output", listing), contextlib.redirect_stderr(notices):
        rc = host.supervise(LIMIT_MIB, [sys.executable, "-IB", "-c", CHILD, str(mib)])
    ps, rss, footprint, out, pages = map(int, (home / "sample").read_text().split())
    limit = LIMIT_MIB << 20
    over = mib > LIMIT_MIB
    path = "libproc" if fallback else "ps"
    err = notices.getvalue()
    log = notice_path.read_text() if notice_path.exists() else ""
    ok = (max(ps * 1024, rss) < limit and footprint >= mib << 20 and (footprint > limit) == over
          and "unmonitored" not in log and "unmonitored" not in err
          and ("with libproc" in log) == fallback and "with libproc" not in err
          and ("exceeded limit" in err) == over and "exceeded limit" not in log
          and (rc == 137 and calls == 1 if over else rc == 0 and calls >= 3))
    print(f"{path} {mib} MiB: ps RSS={ps} KiB, libproc RSS={rss // 1024} KiB, "
          f"footprint={footprint // 1024} KiB, paged out={out}/{pages}, "
          f"limit={LIMIT_MIB} MiB, rc={rc} -> {'ok' if ok else 'WRONG'}")
    if not ok:
        print(err.strip())
        print(log.strip())
    return ok


def main():
    if sys.platform != "darwin":
        print("SKIP: the footprint monitor is macOS only")
        return 0
    script = sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "lib/darwin_process.py"
    spec = importlib.util.spec_from_file_location("darwin_process", script)
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    for key in list(os.environ):
        if key.startswith("TMUX"):
            del os.environ[key]
    checks = []
    for fallback in (False, True):
        for mib in (80, 16):
            with tempfile.TemporaryDirectory() as directory:
                checks.append(run(host, Path(directory), fallback, mib))
    print(f"{'PASS' if all(checks) else 'FAIL'} {sum(checks)}/{len(checks)} footprint checks")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
