"""Match local Claude panes to account mismatches and recorded MCP failures."""

import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from claude_accounts import PRIMARY, load_config, unique_keys
if sys.platform == "darwin":
    from darwin_process import process_args

MAX_SESSION_BYTES = 64 * 1024
STATUS_SCAN_SECONDS = 1.5


def dial_scan():
    plugin = Path(__file__).resolve().parents[1]
    if plugin.parent.name == "harness-formation":
        # Installed plugins have independent versions but share a marketplace and Codex build.
        core = plugin.parent.parent / "harness-core"
        build = plugin.name.partition("+codex.")[2]
        candidates = sorted(core.glob("*/hooks/mcp_failed_notice.py"), reverse=True)
        candidates.sort(key=lambda p: p.parents[1].name == plugin.name or
                        bool(build and p.parents[1].name.endswith("+codex." + build)), reverse=True)
    else:
        candidates = [plugin.parent / "harness-core/hooks/mcp_failed_notice.py"]
    for path in candidates:
        if path.is_file():
            sys.path.insert(0, str(path.parent))
            from mcp_failed_notice import DialScan
            return DialScan()


def config_dir(pid):
    """An unreadable environment is unknown. An unset variable selects PRIMARY."""
    start = 0
    if sys.platform == "darwin":
        argc, data = process_args(pid)
        for _ in range(argc):
            start = data.find(b"\0", start) + 1
            if not start:
                return None
        # Protected processes can return just argv, even on successful sysctl.
        if argc <= 0 or start == len(data):
            return None
    elif sys.platform == "linux":
        limit = os.sysconf("SC_ARG_MAX")
        with open(f"/proc/{pid}/environ", "rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            return None
    else:
        return None
    key = b"CLAUDE_CONFIG_DIR="
    while start < len(data):
        end = data.find(b"\0", start)
        if end < 0:
            return None
        if data.startswith(key, start):
            value = os.fsdecode(data[start + len(key):end])
            return Path(value) if value else PRIMARY
        start = end + 1
    return PRIMARY


def claude_processes(roots):
    # One snapshot for all panes. Never ask ps for arguments or environments.
    table = subprocess.check_output(["ps", "-eo", "pid=,ppid=,stat=,lstart=,comm="],
                                    env=dict(os.environ, TZ="UTC", LC_ALL="C"), timeout=2)
    parents, candidates, workers = {}, {}, {}
    for row in table.splitlines():
        fields = row.split(None, 8)
        if len(fields) != 9 or not fields[0].isdigit() or not fields[1].isdigit():
            continue
        pid, parent, state, *started, command = fields
        if state.startswith(b"Z"):
            continue
        parents[int(pid)] = int(parent)
        if os.path.basename(command.strip()) == b"claude":
            candidates[int(pid)] = b" ".join(started).decode("ascii")
    for pid, started in candidates.items():
        ancestor = pid
        for _ in range(64):
            if ancestor in roots:
                # Multiple independent Claude sessions in one pane are ambiguous.
                workers[ancestor] = (pid, started) if ancestor not in workers else None
                break
            ancestor = parents.get(ancestor)
            if not ancestor or ancestor in candidates:
                break
    return workers


def session_project(config, pid, started):
    # The registry's session_id names a Formation launch, not a Claude conversation.
    path = config / "sessions" / f"{pid}.json"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_SESSION_BYTES:
            return
        data = stream.read(MAX_SESSION_BYTES + 1)
    if len(data) != info.st_size:
        return
    record = json.loads(data, object_pairs_hook=unique_keys)
    if not isinstance(record, dict) or record.get("pid") != pid:
        return
    start = record.get("procStart")
    if not isinstance(start, str):
        return
    if sys.platform == "linux" and start.isdecimal():
        # Field 22 is the process start tick, after the command in parentheses.
        started = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    if start.split() != started.split():
        return
    session = record.get("sessionId")
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session):
        return
    # Require exactly one transcript filename. Never open the transcript.
    transcript, = (config / "projects").glob(f"*/{session}.jsonl")
    project = transcript.parent.name
    if (re.fullmatch(r"[A-Za-z0-9_-]+", project) and not transcript.parent.is_symlink()
            and not transcript.is_symlink() and transcript.is_file()):
        return project, session


def main():
    _, accounts = load_config()
    rows = {}
    for line in sys.stdin:
        if not line.strip():
            continue
        row = json.loads(line)
        if (row.get("cli") or "claude") == "claude":
            rows[row.get("id"), row.get("pane_id")] = row
    if not rows:
        return
    try:
        scan = dial_scan()
    except (OSError, ImportError):
        scan = None
    checking_accounts = any(row.get("account") in accounts for row in rows.values())
    if not scan and not checking_accounts:
        return
    if scan:
        # Count discovery against one roster deadline, but never cut an existing label check short.
        deadline = time.monotonic() + STATUS_SCAN_SECONDS
        signal.signal(signal.SIGALRM, lambda *_: sys.exit(0))
        if not checking_accounts:
            signal.setitimer(signal.ITIMER_REAL, STATUS_SCAN_SECONDS)
    panes = subprocess.check_output([
        "tmux", "list-panes", "-a", "-F",
        "#{pane_id}|#{pane_pid}|#{pane_dead}|#{@formation_identity_locked}|"
        "#{@formation_cli}|#{@formation_spawn_id}|#{pid}|#{socket_path}",
    ], text=True, timeout=2)
    roots = {}
    for line in panes.splitlines():
        pane, root, dead, owner, cli, spawn, server, socket = line.split("|", 7)
        row = rows.get((owner, pane))
        if not row or not owner or dead != "0" or cli != "claude":
            continue
        if row.get("session_id") and row["session_id"] != spawn:
            continue
        if "tmux_socket" in row or "tmux_server_pid" in row:
            if row.get("tmux_socket") != socket or str(row.get("tmux_server_pid")) != server:
                continue
        if root.isdecimal() and int(root) > 1:
            roots[int(root)] = row
    if not roots:
        return
    probes = []
    for root, process in claude_processes(roots).items():
        if not process:
            continue
        pid, started = process
        row = roots[root]
        worker, pane, label = row["id"], row["pane_id"], row.get("account")
        try:
            actual = config_dir(pid)
            if not actual or not actual.is_absolute():
                continue
            if label in accounts and actual.resolve() != accounts[label].resolve():
                print(f"|{worker}|{pane}|{label}|", flush=True)
            if scan:
                probes.append((worker, pane, actual, pid, started))
        except (OSError, ValueError, RuntimeError):
            continue
    if scan and checking_accounts:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        signal.setitimer(signal.ITIMER_REAL, remaining)
    for worker, pane, actual, pid, started in probes:
        try:
            binding = session_project(actual, pid, started)
            if not binding:
                continue
            failures, complete = scan.failed_servers(*binding)
            if failures is None or (not failures and not complete):
                continue
            mark = "failed:" + ",".join(sorted(failures)) if failures else "-"
            print(f"|{worker}|{pane}|mcp={mark}|", flush=True)
        except (OSError, ValueError, IndexError, RecursionError):
            continue


if __name__ == "__main__":
    # Bash can start background jobs with SIGINT ignored. Unwind check_output to reap tmux or ps.
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda number, _: sys.exit(128 + number))
    main()
