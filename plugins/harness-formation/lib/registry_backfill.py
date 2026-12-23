"""Bind legacy local workers and remote parents to their live tmux server (#677)."""
import argparse
from collections import defaultdict
from contextlib import ExitStack
import errno
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tmux_server
from reparent import IDENTITY, PANE, Refused, encoded, locked, read, registry, replace, require, sync_dir


def pane_read(path, *args):
    return subprocess.check_output(["tmux", "-S", str(path), *args], text=True, timeout=5,
                                   stderr=subprocess.DEVNULL)


def inventory(extra, local, remote):
    """Include named servers even when the caller already has a tmux context."""
    base = Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}"
    paths = set(extra)
    if base.is_dir():
        paths.update(p for p in base.iterdir() if p.is_socket())
    if os.environ.get("TMUX"):
        require(tmux_server.try_bind(()) is not None, "stale caller tmux server", 8)
        paths.add(Path(os.environ["TMUX"].rsplit(",", 2)[0]))
    wanted = set(local)
    for row in [*local.values(), *remote.values()]:
        recorded = row.get("tmux_socket")
        if isinstance(recorded, str) and recorded.startswith("/"):
            paths.add(Path(recorded))
        if row.get("state") == "active" and isinstance(row.get("parent_id"), str):
            wanted.add(row["parent_id"])

    live = defaultdict(set)
    seen = set()
    for path in sorted(paths):
        if not path.is_socket() or path.stat().st_uid != os.getuid():
            require(path not in extra, "expected an owned --socket path", 8)
            continue
        pid = tmux_server.live_pid(str(path))
        if pid is None:
            # Only a refused connection rules out a listener. A timeout cannot prove uniqueness.
            with socket.socket(socket.AF_UNIX) as probe:
                probe.setblocking(False)
                if probe.connect_ex(str(path)) == errno.ECONNREFUSED:
                    continue
            raise Refused(f"cannot verify tmux socket {str(path)!r}", 8)
        if pid in seen:
            continue
        seen.add(pid)
        address, *lines = pane_read(path, "display-message", "-p", "#{socket_path}", ";",
                                    "list-panes", "-a", "-F",
                                    "#{pid}|#{pane_id}|#{pane_dead}|#{@formation_identity_locked}").splitlines()
        require(lines and address.startswith("/") and path.samefile(address), "invalid tmux snapshot", 8)
        for line in lines:
            actual, pane, dead, name = line.split("|", 3)
            require(actual == pid and PANE.fullmatch(pane) and dead in ("0", "1"),
                    "changed server or incomplete pane snapshot", 8)
            # Formats can inherit a window or session option. Only a pane lock counts.
            if dead == "0" and name in wanted and pane_read(
                    path, "show-options", "-pqvt", pane, "@formation_identity_locked") == name + "\n":
                live[name].add((pane, address, int(pid)))
    return live


def match(row, remote, local, live):
    # The remote pane number is meaningful only on host 2.
    name = row.get("parent_id") if remote else row["id"]
    pane = row.get("parent_pane" if remote else "pane_id")
    if remote and row.get("state") != "active":
        return None, "inactive"
    if not isinstance(name, str) or not IDENTITY.fullmatch(name) or (remote and name == row["id"]):
        return None, "invalid-route"
    matches = live.get(name, ())
    if len(matches) != 1:
        return None, "ambiguous" if matches else "no-live-lock"
    (actual, socket, pid), = matches
    if pane != actual or (name in local and local[name]["pane_id"] != pane):
        return None, "pane-mismatch"
    routes = (row, local[name]) if remote and name in local else (row,)
    for route in routes:
        if "tmux_socket" not in route and "tmux_server_pid" not in route:
            continue
        recorded = route.get("tmux_server_pid")
        if type(recorded) is not int or recorded != pid or route.get("tmux_socket") != socket:
            return None, "stale-or-incomplete-binding"
    if "tmux_socket" in row:
        return None, "bound"
    return dict(tmux_socket=socket, tmux_server_pid=pid), None


def plan(data, extra):
    local, remote = registry(data[0]), registry(data[1], remote=True)
    live = inventory(extra, local, remote)
    outputs, skipped, counts = [], [], []
    inactive = 0
    for label, raw, rows in zip(("local", "remote"), data, (local, remote)):
        lines = raw.splitlines(keepends=True)
        # Remote registrations can be superseded or closed. Preserve all earlier lines.
        latest = {json.loads(line)["id"]: i for i, line in enumerate(lines)}
        changed = 0
        for name, row in rows.items():
            require(IDENTITY.fullmatch(name), "invalid registration id")
            binding, reason = match(row, label == "remote", local, live)
            if binding:
                lines[latest[name]] = encoded(dict(row, **binding))
                changed += 1
            elif reason != "bound":
                skipped.append(f"{label} id={name} reason={reason}")
                if reason == "inactive":
                    inactive += 1
        outputs.append(b"".join(lines))
        counts.append(f"{label}={changed}/{len(rows)}")
    counts.extend((f"unmatched={len(skipped) - inactive}", f"inactive={inactive}"))
    return outputs, skipped, counts


def apply(paths, before, after, extra):
    root = Path.home() / "sanada_backup_persistent"
    root.mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=root, prefix=time.strftime("formation_backfill_%Y%m%d_%H%M%S_")))
    sync_dir(root)
    for path, data in zip(paths, before):
        target = backup / (path.name if path.exists() else path.name + ".absent")
        replace(target, data)
        require(read(target) == data, "backup verification failed", 7)
    print(f"backup={backup}", flush=True)
    # registry.lock cannot keep a pane alive or prevent a socket from being reused.
    require(plan(before, extra)[0] == after, "tmux bindings changed before commit", 8)
    # Deliver pending interrupts only after both replacements or their rollback.
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM, signal.SIGHUP))
    try:
        for path, original, updated in zip(paths, before, after):
            if original != updated:
                replace(path, updated)
                require(read(path) == updated, "registry verification failed", 7)
    except Exception:
        for path, original in zip(paths, before):
            if read(path) != original:
                replace(path, original)
        raise
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def main(directory, args):
    parser = argparse.ArgumentParser(prog="formation registry-backfill", allow_abbrev=False)
    parser.add_argument("--socket", action="append", type=Path, default=[],
                        help="include a custom absolute tmux socket (repeat for all custom servers)")
    parser.add_argument("--apply", action="store_true", help="back up and write matches (default: dry run)")
    opts = parser.parse_args(args)
    if any(not p.is_absolute() for p in opts.socket):
        parser.error("--socket requires an absolute path")
    os.umask(0o077)
    paths = [directory / file for file in ("registry.jsonl", "remote_registry.jsonl")]
    lock = directory / "registry.lock"
    try:
        require(directory.is_dir() and not directory.is_symlink(), "missing or invalid registry directory", 2)
        with ExitStack() as stack:
            if opts.apply or lock.exists():
                stack.enter_context(locked(lock))
            require(not (directory / "reparent/pending").exists(), "resume interrupted reparent first", 75)
            before = [read(p) for p in paths]
            if not opts.apply:
                stack.close()  # Preview probes must not block registry heartbeats.
            after, skipped, counts = plan(before, opts.socket)
            for message in skipped:
                print("skip", message)
            if opts.apply and after != before:
                apply(paths, before, after, opts.socket)
            print("applied" if opts.apply else "dry-run", *counts)
    except Refused as error:
        print(f"formation: registry-backfill: {error}", file=sys.stderr)
        return error.code
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"formation: registry-backfill: failed ({type(error).__name__})", file=sys.stderr)
        return 7
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2:]))
