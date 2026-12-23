"""Return only local registry keys with a confirmed Claude directory mismatch."""

import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from claude_accounts import PRIMARY, load_config
if sys.platform == "darwin":
    from darwin_process import process_args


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
    table = subprocess.check_output(["ps", "-eo", "pid=,ppid=,stat=,comm="], timeout=2)
    parents, candidates, workers = {}, set(), {}
    for row in table.splitlines():
        fields = row.split(None, 3)
        if len(fields) != 4 or not fields[0].isdigit() or not fields[1].isdigit():
            continue
        pid, parent, state, command = fields
        if state.startswith(b"Z"):
            continue
        parents[int(pid)] = int(parent)
        if os.path.basename(command.strip()) == b"claude":
            candidates.add(int(pid))
    for pid in candidates:
        ancestor = pid
        for _ in range(64):
            if ancestor in roots:
                # Multiple independent Claude sessions in one pane are ambiguous.
                workers[ancestor] = pid if ancestor not in workers else None
                break
            ancestor = parents.get(ancestor)
            if not ancestor or ancestor in candidates:
                break
    return workers


def main():
    _, accounts = load_config()
    if not accounts:
        return
    labels = {}
    for line in sys.stdin:
        if not line.strip():
            continue
        row = json.loads(line)
        if (row.get("cli") or "claude") == "claude" and row.get("account") in accounts:
            labels[row.get("id"), row.get("pane_id")] = row["account"]
    panes = subprocess.check_output([
        "tmux", "list-panes", "-a", "-F",
        "#{pane_id}|#{pane_pid}|#{pane_dead}|#{@formation_identity_locked}",
    ], text=True, timeout=2)
    roots = {}
    for line in panes.splitlines():
        pane, root, dead, owner = line.split("|", 3)
        label = labels.get((owner, pane))
        if owner and label and dead == "0" and root.isdecimal() and int(root) > 1:
            roots[int(root)] = (owner, pane, label)
    if not roots:
        return
    for root, pid in claude_processes(roots).items():
        if not pid:
            continue
        worker, pane, label = roots[root]
        try:
            actual = config_dir(pid)
            if actual and actual.is_absolute() and actual.resolve() != accounts[label].resolve():
                print(f"|{worker}|{pane}|{label}|")
        except (OSError, ValueError, RuntimeError):
            continue


if __name__ == "__main__":
    main()
