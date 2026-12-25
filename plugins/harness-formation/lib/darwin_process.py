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


def listed_pids(root, worker, started):
    """Follow parent links across setsid/setpgid, excluding this monitor and ps."""
    table = subprocess.check_output(["/bin/ps", "-axo", "pid=,ppid="], timeout=5)
    children = collections.defaultdict(list)
    listed = set()
    monitor = os.getpid()
    for row in table.splitlines():
        pid, parent = map(int, row.split())
        if parent == monitor and pid != worker:
            continue
        children[parent].append(pid)
        listed.add(pid)
    if root not in listed or process_start(root) != started:
        raise ValueError("lost the worker pane")
    pending = [root]
    seen = set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            raise ValueError("invalid process tree")
        seen.add(pid)
        pending.extend(children[pid])
    if monitor not in seen or worker not in seen:
        raise ValueError("lost the worker pane or command")
    return seen - {monitor}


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


def footprint_bytes(pid):
    """Physical footprint including compressed pages, 0 if exited, None if unreadable."""
    usage = (ctypes.c_uint64 * 12)()
    if libc.proc_pid_rusage(pid, 0, ctypes.byref(usage)):
        return 0 if ctypes.get_errno() == errno.ESRCH else None
    return usage[9]  # <sys/resource.h> rusage_info_v0.ri_phys_footprint


def libproc_pids(root, worker, started, budget=1.0):
    """Walk the tree without a subprocess when the listing is late (#722)."""
    deadline = time.monotonic() + budget
    if process_start(root) != started:
        raise ValueError("lost the worker pane")
    monitor = os.getpid()
    pending, seen = [root], set()
    while pending:
        if time.monotonic() > deadline:
            raise TimeoutError("libproc tree walk exceeded its time budget")
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        if pid == monitor:
            if worker in child_pids(pid):
                pending.append(worker)
        else:
            yield pid
            pending.extend(child_pids(pid))
    if monitor not in seen or worker not in seen:
        raise ValueError("lost the worker pane or command")


def tree_footprint(pids, limit):
    """A partial sum proves an overrun, but cannot prove the tree is under the cap."""
    total = unread = 0
    for pid in pids:
        size = footprint_bytes(pid)
        if size is None:
            unread += 1
        else:
            total += size
            if total > limit:
                return total
    if unread:
        raise OSError(f"cannot read the footprint of {unread} processes")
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


def footprint_log_path():
    # Spawn points this at $FORMATION_HOME/formation/<worker>.footprint.log.
    # The relay log is opened without O_APPEND, so notices do not share it (#840).
    explicit = os.environ.get("FORMATION_FOOTPRINT_LOG", "")
    if explicit.startswith("/") and "\n" not in explicit:
        return explicit
    worker = os.environ.get("FORMATION_SELF", "")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", worker) is None:
        worker = "footprint"
    return os.path.join(os.path.expanduser("~"), ".formation", "formation",
                        f"{worker}.footprint.log")


def write_footprint_notice(notice):
    """Append one supervisor notice. A failed write must not stop the worker."""
    path = footprint_log_path()
    try:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, mode=0o700, exist_ok=True)
        flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        fd = os.open(path, flags, 0o600)
        try:
            # str(OSError) can carry surrogate-escaped paths. Strict UTF-8
            # would raise ValueError, and supervise treats that as a stop.
            os.write(fd, f"formation: {notice}\n".encode("utf-8", "backslashreplace"))
        finally:
            os.close(fd)
    except (OSError, ValueError):
        pass


def supervise(mib, command):
    limit = mib << 20
    interval = float(os.environ.get("FORMATION_RSS_INTERVAL_S", "1"))
    if not math.isfinite(interval) or interval <= 0:
        sys.exit("formation: invalid FORMATION_RSS_INTERVAL_S")
    root = os.getpid()
    if command[:1] == ["--pane"]:
        pane, sessions, root = prove_pane(os.getpid())
        if len(command) < 3 or root is None or pane != command[1] or sessions >= 2:
            sys.exit("formation: cannot bind memory monitor to worker pane")
        command = command[2:]
    started = process_start(root)
    if started is None:
        sys.exit("formation: cannot identify memory monitor root")
    # The pane stderr stays free for the limit stop (#840).
    write_footprint_notice(
        f"monitoring worker tree footprint, {mib} MiB every {interval:g}s")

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
            # A stalled listing must neither end the worker nor hide an overrun
            # (#722). Both walks charge the same footprint, including compression.
            total, now = None, "ps"
            try:
                total = tree_footprint(listed_pids(root, child.pid, started), limit)
            except failures as error:
                try:
                    total = tree_footprint(libproc_pids(root, child.pid, started), limit)
                    now = "libproc"
                except failures as fallback:
                    now, reason = "none", f"{error}; libproc: {fallback}"
                else:
                    reason = str(error)
            if now != state:
                if now == "libproc":
                    notice = f"primary sample failed, walking the worker tree with libproc: {reason}"
                elif now == "none":
                    notice = f"cannot measure worker footprint, keeping the worker unmonitored and retrying: {reason}"
                else:
                    notice = f"worker footprint measurement recovered after {missed} samples"
                # The worker pane is this process's stderr. A notice there is
                # drawn over the TUI (#840). A failed log write is not a stop.
                write_footprint_notice(notice)
                state = now
            missed = 0 if now == "ps" else missed + 1
            if total is not None and total > limit:
                with contextlib.suppress(OSError):
                    print("formation: worker tree footprint exceeded limit", file=sys.stderr)
                return 137
            try:
                status = child.wait(timeout=interval)
                return status if status >= 0 else 128 - status
            except subprocess.TimeoutExpired:
                pass
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        # Signal setup or waiting on the worker failed; measurements are caught above.
        print(f"formation: cannot monitor worker footprint: {error}", file=sys.stderr)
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
        if sys.argv[1] == "start":
            print(process_start(int(sys.argv[2])) or "")
            sys.exit(0)
        if sys.argv[1] == "relay":
            sys.exit(0 if relay_alive(int(sys.argv[2]), sys.argv[3]) else 1)
        if sys.argv[1] == "supervise":
            sys.exit(supervise(int(sys.argv[2]), sys.argv[3:]))
        pane, sessions, _ = prove_pane(int(sys.argv[2]))
        print(pane, sessions)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"formation: {error}")
