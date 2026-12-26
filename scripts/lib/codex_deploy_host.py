"""Read-only reconciliation of Codex, tmux and Formation. Never read pane text."""

from collections import defaultdict
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import darwin_process


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
UUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
ROLLOUT = re.compile(r"rollout-.*-(" + UUID + r")\.jsonl")
CODEX = re.compile(r"claude-harness-codex-real|codex(?:-real|-tui|-app-server|-(?:aarch64|x86_64)-[\w-]+)?")
PROC = Path("/proc")
PANE_FIELDS = ("pid", "pane_id", "pane_pid", "pane_dead", "@formation_identity_locked",
               "@formation_cli", "@formation_parent_id", "@formation_parent_pane", "@formation_gate")


def fingerprint(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def run(*args, stderr=subprocess.DEVNULL, **kwargs):
    return subprocess.check_output(args, stderr=stderr, timeout=15, **kwargs)


def start(pid):
    if sys.platform == "darwin":
        return darwin_process.process_start(pid)
    return int((PROC / str(pid) / "stat").read_bytes().rsplit(b") ", 1)[1].split()[19])


def executable(row):
    pid = row["pid"]
    if start(pid) != row["start"]:
        raise ValueError
    if sys.platform != "darwin":
        return PROC / str(pid) / "exe"
    # An argv path or a replaced symlink need not name the image still running.
    buf = ctypes.create_string_buffer(4096)
    if darwin_process.libc.proc_pidpath(pid, buf, len(buf)) <= 0:
        raise ValueError
    path = Path(os.fsdecode(buf.value))
    if not path.is_absolute() or f"p{pid}" not in run(
            "lsof", "-nP", "-a", "-p", str(pid), "-d", "txt", "-Fp", path, text=True).splitlines():
        raise ValueError
    return path


def process_details(pid):
    # Read only routing metadata into the inventory. Never persist the process buffer.
    if sys.platform == "darwin":
        argc, data = darwin_process.process_args(pid)
        parts = data.split(b"\0", argc)
        if not argc or len(parts) != argc + 1:
            raise ValueError
        args, environ = parts[:-1], parts[-1]
    else:
        root = PROC / str(pid)
        args = (root / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        environ = (root / "environ").read_bytes()
    keys = (b"HOME", b"CODEX_HOME", b"FORMATION_HOME", b"TMUX")
    fields = {}
    for item in environ.split(b"\0"):
        key, _, value = item.partition(b"=")
        if key in keys:
            if key in fields:
                raise ValueError
            fields[key] = os.fsdecode(value)
    if args[1:4] == [b"app-server", b"daemon", b"pid-update-loop"]:
        return None
    home = Path(fields[b"HOME"])
    codex = Path(fields.get(b"CODEX_HOME") or home / ".codex")
    fleet = Path(fields.get(b"FORMATION_HOME") or home / ".formation")
    if not codex.is_absolute() or not fleet.is_absolute():
        raise ValueError
    socket = fields.get(b"TMUX", "").rsplit(",", 2)[0]
    mode = "embedded" if b"--no-daemon" in args and b"app-server" not in args else "shared"
    return dict(home=str(codex.resolve()), fleet=str(fleet.resolve()), socket=socket, mode=mode)


def rollout_fds(pids):
    found = defaultdict(set)
    if sys.platform == "darwin" and pids:
        # lsof reports only paths. Keep just the open session files, never their data.
        listing = run("lsof", "-nP", "-u", str(os.getuid()), "-Fpn")
        for field in listing.splitlines():
            if field.startswith(b"p"):
                pid = int(field[1:])
            elif field.startswith(b"n/") and b"/sessions/" in field and b"/rollout-" in field:
                found[pid].add(os.fsdecode(field[1:]))
    else:
        for pid in pids:
            try:
                for fd in (PROC / str(pid) / "fd").iterdir():
                    try:
                        path = os.readlink(fd)
                    except FileNotFoundError:
                        continue
                    if "/sessions/" in path and "/rollout-" in path:
                        found[pid].add(path)
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                # An unreadable identified Codex process still gets an unknown row.
                continue
    return found


def processes():
    table = run("/bin/ps", "-axww", "-o", "pid=,ppid=,uid=,stat=,comm=")
    parents, jobs, owned = {}, {}, []
    for line in table.splitlines():
        pid, parent, uid, state, comm = line.split(None, 4)
        pid = int(pid)
        parents[pid] = int(parent)
        name = os.path.basename(os.fsdecode(comm).strip())
        if state.startswith(b"Z"):
            continue
        ours = int(uid) == os.getuid()
        if ours:
            owned.append(pid)
        # Linux comm is limited to 15 bytes even for ps -ww. Resolve every
        # truncated Codex candidate, including codex-app-serve on WSL.
        if (sys.platform == "linux" and len(os.fsencode(name)) == 15 and
                name.startswith(("codex", "claude-harness"))):
            try:
                if not ours:
                    raise PermissionError
                name = Path(os.readlink(PROC / str(pid) / "exe")).name.removesuffix(" (deleted)")
            except OSError:
                jobs[pid] = dict(pid=pid, error="unreadable-process")
                continue
        if not CODEX.fullmatch(name):
            continue
        job = dict(pid=pid, binary=name, error="unreadable-process")
        jobs[pid] = job
        if not ours:
            continue
        try:
            launched = start(pid)
            details = process_details(pid)
            if not launched or launched != start(pid):
                continue
            if details is None:  # The pid-update-loop is a supervisor, not an app-server.
                del jobs[pid]
                continue
            job.update(details, start=launched, error="")
        except (OSError, ValueError, KeyError, IndexError):
            continue
    # Also cover renamed binaries and helpers holding an actual rollout.
    opened = rollout_fds(owned)
    for pid, paths in opened.items():
        if pid not in jobs and any(ROLLOUT.fullmatch(Path(p).name) for p in paths):
            jobs[pid] = dict(pid=pid, error="unrecognized-rollout-owner")
    for pid, job in jobs.items():
        job["files"] = sorted(opened.get(pid, ()))
        if not job["error"] and start(pid) != job["start"]:
            job["error"] = "process-changed"
    return parents, list(jobs.values())


def read_panes(sockets):
    panes = {}
    for socket in sorted(sockets):
        fmt = "|".join("#{" + name + "}" for name in PANE_FIELDS)
        try:
            lines = run("tmux", "-S", socket, "list-panes", "-a", "-F", fmt,
                        text=True, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as exc:
            # A daemon can outlive its tmux server. Other connection errors still block inventory.
            if (exc.stderr or "").strip() in (
                "no server running", f"no server running on {socket}",
                "error connecting to", f"error connecting to {socket}",
                f"error connecting to {socket} (No such file or directory)",
                f"error connecting to {socket} (Connection refused)",
            ):
                continue
            raise
        for line in lines.splitlines():
            server, pane, pid, dead, worker, cli, parent, route, gate = line.split("|")
            if dead == "1":
                continue
            if not re.fullmatch(r"%\d+", pane) or not server.isdigit() or not pid.isdigit():
                raise ValueError
            entry = dict(server=int(server), root=int(pid), worker=worker, cli=cli,
                         parent=parent, route=route, gate=gate)
            key = socket, pane
            if panes.setdefault(key, entry) != entry:
                raise ValueError
    return panes


def registrations(fleets):
    rows = []
    for fleet in sorted(fleets):
        path = Path(fleet) / "formation/registry.jsonl"
        if (path.parent / "reparent/pending").exists():
            raise ValueError
        if not path.exists():
            continue
        with path.open() as stream:
            for line in stream:
                row = json.loads(line)
                if row["cli"] == "codex":
                    rows.append(dict(fleet=fleet, worker=row["id"], pane=row["pane_id"],
                                     spawn=row["session_id"], parent=row["parent_id"],
                                     route=row["parent_pane"], has_briefing=bool(row.get("briefing"))))
    return rows


def bind(job, parents, panes, registry):
    pid = job["pid"]
    seen = set()
    while pid > 1:
        if pid in seen:
            raise ValueError
        seen.add(pid)
        matches = [(socket, pane, data) for (socket, pane), data in panes.items()
                   if data["root"] == pid and data["server"] == parents.get(pid)]
        if matches:
            break
        pid = parents.get(pid, 0)
    else:
        return "unowned"
    if len(matches) != 1:
        return "ambiguous-pane"
    socket, pane, data = matches[0]
    job.update(mux=fingerprint(socket), pane=pane, root=pid, tmux=data["server"])
    if job["socket"] and job["socket"] != socket:
        return "socket-mismatch"
    hits = [row for row in registry if row["fleet"] == job["fleet"]
            and (row["pane"] == pane or row["worker"] == data["worker"])]
    if len(hits) != 1 or data["cli"] != "codex":
        return "unregistered"
    row = hits[0]
    if (row["pane"] != pane or not re.fullmatch(UUID, row["spawn"] or "")
            or any(not ID.fullmatch(row[k] or "") or row[k] != data[k] for k in ("worker", "parent"))
            or row["route"] != data["route"] or row["route"] == pane
            or panes.get((socket, row["route"]), {}).get("worker") != row["parent"]):
        return "owner-mismatch"
    job.update(row, parent_pid=panes[socket, row["route"]]["root"])
    if data["gate"]:
        return "startup-gate-held"
    if job["mode"] != "embedded":
        return "shared-server-unverified"
    return ""


def reconcile(parents, jobs, panes, registry):
    rows, seen, threads = [], set(), defaultdict(list)
    for original in jobs:
        job = original.copy()
        error = job["error"] or bind(job, parents, panes, registry)
        if "pane" in job:
            seen.add((job["mux"], job["pane"]))
        paths = job.pop("files")
        job.pop("socket", None)
        if not paths:
            rows.append(dict(job, error=error or "no-open-thread"))
        for raw in paths:
            path = Path(raw)
            match = ROLLOUT.fullmatch(path.name)
            if (not match or "home" not in job or path.resolve() != path
                    or Path(job["home"]) / "sessions" not in path.parents):
                rows.append(dict(job, error=error or "unknown-rollout"))
                continue
            row = dict(job, path=raw, thread=match[1], error=error)
            threads[match[1]].append(row)
            rows.append(row)
    for group in threads.values():
        if len(group) > 1:
            for row in group:
                row["error"] = "ambiguous-thread"
    for (socket, pane), data in panes.items():
        if data["cli"] == "codex" and (fingerprint(socket), pane) not in seen:
            rows.append(dict(mux=fingerprint(socket), pane=pane, pid=data["root"],
                             error="pane-without-process"))
    return sorted(rows, key=fingerprint)


def scan(fleets, sockets):
    parents, jobs = processes()
    fleets = set(fleets) | {j["fleet"] for j in jobs if "fleet" in j}
    sockets = set(sockets) | {j["socket"] for j in jobs if j.get("socket")}
    return reconcile(parents, jobs, read_panes(sockets), registrations(fleets))


def display(rows, generations):
    for row in rows:
        fields = {key: row[key] for key in ("worker", "parent", "parent_pid", "pane", "route", "pid", "start",
                  "mux", "tmux", "spawn", "binary", "mode", "thread") if key in row}
        for key in ("home", "fleet"):
            if key in row:
                fields[key] = fingerprint(row[key])
        fields["selectable_generation"] = generations.get(row.get("home"), {})
        fields["status"] = row["error"] or "listed"
        print(json.dumps(fields, sort_keys=True))
    unknown = sum(bool(row["error"]) for row in rows)
    print(f"inventory covered={len(rows) - unknown}/{len(rows)} unknown={unknown}")
