"""Darwin process checks for the local Formation host."""

import collections
import contextlib
import ctypes
import errno
import math
import os
import re
import signal
import subprocess
import sys
import time

libc = ctypes.CDLL(None, use_errno=True)


def process_parent(pid):
    row = subprocess.check_output(
        ["/bin/ps", "-ww", "-o", "pid=,ppid=,comm=", "-p", str(pid)], timeout=5,
    )
    current, parent, command = row.split(None, 2)
    if int(current) != pid or not command.strip():
        raise ValueError("unreadable process ancestry")
    return int(parent), os.path.basename(command.strip()) in (b"tmux", b"tmux: server")


def pane_snapshot(server):
    # Retry a partial listing as a whole. Never mix identities across snapshots.
    for attempt in range(3):
        panes, partial = {}, []
        rows = subprocess.check_output(
            ["tmux", "list-panes", "-a", "-F", "#{pid} #{pane_id} #{pane_pid} #{pane_dead}"],
            text=True, timeout=5,
        )
        for row in rows.splitlines():
            fields = row.split()
            if len(fields) != 4:
                partial.append(fields)
                continue
            actual, pane, root, dead = fields
            if actual != server or not re.fullmatch(r"%[0-9]+", pane):
                raise ValueError("tmux server or pane mismatch")
            if not root.isdecimal() or dead not in ("0", "1"):
                partial.append(fields)
            elif dead == "0":
                panes[int(root)] = pane
        if (rows and not partial) or attempt == 2:
            return panes, partial
        time.sleep(0.02)


def prove_pane(pid):
    """Find the nearest live pane and count intervening process sessions (#335)."""
    mux = os.environ.get("TMUX")
    claimed = os.environ.get("TMUX_PANE")
    if mux:
        socket, server, _ = mux.rsplit(",", 2)
        if not socket or not server.isdecimal() or int(server) <= 1:
            raise ValueError("invalid tmux server pid")
        panes, partial = pane_snapshot(server)

    sessions = set()
    for _ in range(64):
        if pid == 1 and not mux and not claimed:
            return "-", 0, None
        if pid <= 1:
            break
        parent, is_tmux = process_parent(pid)
        # Dropping both environment variables in a pane must not grant operator access.
        if is_tmux:
            break
        if mux:
            # Darwin ps 'sess' is not a session ID (it can print zero).
            sid = os.getsid(pid)
            if sid <= 0:
                raise ValueError("invalid process session")
            if pid in panes:
                if any(str(pid) in row or panes[pid] in row for row in partial):
                    break
                if parent != int(server) or (claimed and claimed != panes[pid]):
                    break
                if not process_parent(parent)[1]:
                    break
                return panes[pid], len(sessions - {sid}), pid
            sessions.add(sid)
        pid = parent
    raise ValueError("cannot prove the caller's pane on this tmux server")


def process_args(pid):
    # KERN_PROCARGS2 preserves argument boundaries even in paths with spaces.
    mib = (ctypes.c_int * 3)(1, 49, pid)
    data = ctypes.create_string_buffer(os.sysconf("SC_ARG_MAX"))
    size = ctypes.c_size_t(len(data))
    if libc.sysctl(mib, 3, data, ctypes.byref(size), None, 0):
        return 0, b""
    # argc, executable path, padding, then argv and environment. Never log the buffer.
    return ctypes.c_int.from_buffer(data).value, data[4:size.value].partition(b"\0")[2].lstrip(b"\0")


def relay_alive(pid, worker):
    argc, data = process_args(pid)
    if argc != 4:
        return False
    args = data.split(b"\0", 4)
    return (len(args) == 5 and os.path.basename(args[0]) == b"bash"
            and os.path.basename(args[1]) == b"mailbox_relay.sh"
            and args[2] == os.fsencode(worker) and re.fullmatch(rb"%[0-9]+", args[3]) is not None)


def process_start(pid):
    # Darwin <sys/resource.h>: rusage_info_v0, ri_proc_start_abstime at byte 80.
    usage = (ctypes.c_uint64 * 12)()
    if libc.proc_pid_rusage(pid, 0, ctypes.byref(usage)):
        return None
    return usage[10]


def tree_rss(root, worker):
    """Follow parent links across setsid/setpgid, excluding this monitor and ps."""
    table = subprocess.check_output(["/bin/ps", "-axo", "pid=,ppid=,rss="], timeout=5)
    children = collections.defaultdict(list)
    rss = {}
    monitor = os.getpid()
    for row in table.splitlines():
        pid, parent, kib = map(int, row.split())
        if parent == monitor and pid != worker:
            continue
        children[parent].append(pid)
        rss[pid] = kib
    pending = [root]
    seen = set()
    while pending:
        pid = pending.pop()
        if pid in seen or pid not in rss or rss[pid] < 0:
            raise ValueError("invalid process tree")
        seen.add(pid)
        pending.extend(children[pid])
    if monitor not in seen or worker not in seen:
        raise ValueError("lost the worker pane or command")
    return sum(rss[pid] for pid in seen if pid != monitor)


def child_pids(parent):
    # A failed ps must not prevent cleanup. libproc selects by real PPID.
    capacity = 16
    while True:
        pids = (ctypes.c_int * capacity)()
        count = libc.proc_listchildpids(parent, pids, ctypes.sizeof(pids))
        if count < 0:
            raise OSError("cannot enumerate worker descendants")
        if count < capacity:
            return pids[:count]
        capacity *= 2


def resident_kib(pid):
    """RSS in KiB, 0 for a process that has exited, None if unreadable."""
    usage = (ctypes.c_uint64 * 12)()
    if libc.proc_pid_rusage(pid, 0, ctypes.byref(usage)):
        return 0 if ctypes.get_errno() == errno.ESRCH else None
    return usage[8] // 1024  # ri_resident_size, bytes


def tree_rss_libproc(root, worker, started, limit, budget=1.0):
    """The tree_rss() sum without a subprocess, for when the listing is late (#722).

    A partial sum is a lower bound: return it as soon as the readable part
    exceeds the limit. A walk that cannot read or reach every process and stays
    at or below the limit is no reading (raises), so the worker is kept.
    """
    deadline = time.monotonic() + budget
    if process_start(root) != started:
        raise ValueError("lost the worker pane")
    monitor = os.getpid()
    pending, seen, total, unread = [root], set(), 0, 0
    while pending:
        if time.monotonic() > deadline:
            raise TimeoutError(f"libproc tree walk exceeded its time budget below the limit ({total} KiB)")
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        children = child_pids(pid)
        if pid == monitor:
            children = [child for child in children if child == worker]
        else:
            kib = resident_kib(pid)
            if kib is None:
                unread += 1
            else:
                total += kib
                if total > limit:
                    return total
        pending.extend(children)
    if monitor not in seen or worker not in seen:
        raise ValueError("lost the worker pane or command")
    if unread:
        raise OSError(f"cannot read RSS of {unread} processes, {total} KiB below the limit")
    return total


def stop_tree(root, started):
    """Freeze parents before enumerating, then kill leaves first."""
    monitor = os.getpid()
    # tmux may already have closed the pane. Never signal a recycled pane pid.
    pending = [monitor]
    if root != monitor and process_start(root) == started:
        pending.append(root)
    seen = set()
    stopped = []
    try:
        while pending:
            pid = pending.pop()
            if pid <= 1 or pid in seen:
                continue
            seen.add(pid)
            if pid != monitor:
                try:
                    os.kill(pid, signal.SIGSTOP)
                except ProcessLookupError:
                    continue
                stopped.append(pid)
            pending.extend(child_pids(pid))
    finally:
        for pid in reversed(stopped):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def supervise(mib, command):
    interval = float(os.environ.get("FORMATION_RSS_INTERVAL_S", "1"))
    if not math.isfinite(interval) or interval <= 0:
        sys.exit("formation: invalid FORMATION_RSS_INTERVAL_S")
    root = os.getpid()
    if command[:1] == ["--pane"]:
        pane, sessions, root = prove_pane(os.getpid())
        if len(command) < 3 or root is None or pane != command[1] or sessions >= 2:
            sys.exit("formation: cannot bind RSS monitor to worker pane")
        command = command[2:]
    started = process_start(root)
    if started is None:
        sys.exit("formation: cannot identify RSS monitor root")
    print(f"formation: monitoring worker tree RSS, {mib} MiB every {interval:g}s", file=sys.stderr)

    def interrupt(signum, frame):
        sys.exit(128 + signum)

    child = subprocess.Popen(command)
    failures = (OSError, ValueError, subprocess.SubprocessError)
    state, missed = "ps", 0
    try:
        # Ctrl-C in an interactive pane belongs to the CLI.
        signal.signal(signal.SIGINT, signal.SIG_IGN if os.isatty(0) else interrupt)
        signal.signal(signal.SIGHUP, interrupt)
        signal.signal(signal.SIGTERM, interrupt)
        while True:
            # A late or failed listing says nothing about the worker: on a stalled
            # host it hits every monitor at once (#722). Measure the same tree with
            # libproc instead, so a stalled listing is no escape from the limit.
            # Only a reading above the limit stops the worker. If both paths fail,
            # the worker runs unmonitored for as long as that lasts, never ended
            # for it; each change of state is reported once.
            total, now = None, "ps"
            try:
                total = tree_rss(root, child.pid)
            except failures as error:
                try:
                    total, now = tree_rss_libproc(root, child.pid, started, mib * 1024), "libproc"
                except failures as fallback:
                    now, reason = "none", f"{error}; libproc: {fallback}"
                else:
                    reason = str(error)
            if now != state:
                if now == "libproc":
                    notice = f"process listing failed, measuring worker RSS with libproc: {reason}"
                elif now == "none":
                    notice = f"cannot measure worker RSS, keeping the worker unmonitored and retrying: {reason}"
                else:
                    notice = f"worker RSS listing recovered after {missed} samples"
                # A closed stderr must not turn a notice into a stop.
                with contextlib.suppress(OSError):
                    print(f"formation: {notice}", file=sys.stderr)
                state = now
            missed = 0 if now == "ps" else missed + 1
            if total is not None and total > mib * 1024:
                print("formation: worker tree RSS exceeded limit", file=sys.stderr)
                return 137
            try:
                status = child.wait(timeout=interval)
                return status if status >= 0 else 128 - status
            except subprocess.TimeoutExpired:
                pass
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        # Signal setup or waiting on the worker failed; measurements are caught above.
        print(f"formation: cannot monitor worker RSS: {error}", file=sys.stderr)
        return 70
    finally:
        if child.returncode is None:
            for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, signal.SIG_IGN)
            try:
                stop_tree(root, started)
            finally:
                child.kill()
                child.wait()


if __name__ == "__main__":
    try:
        if sys.argv[1] == "relay":
            sys.exit(0 if relay_alive(int(sys.argv[2]), sys.argv[3]) else 1)
        if sys.argv[1] == "supervise":
            sys.exit(supervise(int(sys.argv[2]), sys.argv[3:]))
        pane, sessions, _ = prove_pane(int(sys.argv[2]))
        print(pane, sessions)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"formation: {error}")
