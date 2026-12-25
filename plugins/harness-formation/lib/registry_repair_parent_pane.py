"""Point remote rows at their parent's one live pane.

A lead handed over by reusing its id on a new pane leaves remote rows that
still name the old pane, and registry-backfill refuses them (pane-mismatch).
Rewrite parent_pane of exactly the named rows, in place, and nothing else.
A row whose recorded tmux server is provably gone (a restart, #821) also gets
the parent's new socket and server PID; a live recorded server is refused.
Run from a checkout: python3 -IB lib/registry_repair_parent_pane.py DIR [--apply] ID...
`formation rebind-remote` passes --parent and --pane for all active children of the caller.
The parent is checked live, then written after a final recheck; a parent that exits in
between is not caught (registry.lock cannot hold a pane). Run it from the parent's own pane.
"""
import argparse
from contextlib import ExitStack
import errno
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tmux_server
from registry_backfill import inventory, match
from reparent import IDENTITY, PANE, Refused, encoded, locked, read, registry, replace, require, sync_dir


BINDING = ("tmux_socket", "tmux_server_pid")


def dead(row):
    """True only with proof: the socket is gone or refuses, or its server is another PID."""
    path, pid = row.get("tmux_socket"), row.get("tmux_server_pid")
    if not isinstance(path, str) or not path.startswith("/") or type(pid) is not int:
        return False
    if not os.path.lexists(path):
        return True
    info = os.lstat(path)
    if not Path(path).is_socket() or info.st_uid != os.getuid():
        return False
    actual = tmux_server.live_pid(path)
    if actual is not None:
        return int(actual) != pid
    # A timeout proves nothing; only a refused connection rules out a listener.
    with socket.socket(socket.AF_UNIX) as probe:
        probe.setblocking(False)
        return probe.connect_ex(path) == errno.ECONNREFUSED


def check(name, row, local, live, directory, pane_wanted=None):
    """Return (updated row, None) or (None, refusal reason)."""
    if row is None:
        return None, "unknown-id"
    parent = row.get("parent_id")
    if row.get("state") != "active":
        return None, "inactive"
    if not isinstance(parent, str) or not IDENTITY.fullmatch(parent) or parent == name:
        return None, "invalid-route"
    if parent not in local:
        return None, "parent-not-registered"
    matches = live.get(parent, ())
    if len(matches) != 1:
        return None, "ambiguous" if matches else "no-live-lock"
    (pane, _, _), = matches
    if local[parent]["pane_id"] != pane:
        return None, "parent-row-mismatch"
    if pane_wanted is not None and pane != pane_wanted:
        return None, "not-caller-pane"
    # A binding to a server that no longer exists is dropped and rebuilt from the live one.
    rebind = any(k in row for k in BINDING) and dead(row)
    base = {k: v for k, v in row.items() if k not in BINDING} if rebind else row
    # A current row passes the same checks: it must already be, or then be, a valid binding.
    current = base.get("parent_pane") == pane
    if not current and any(k in base for k in BINDING):
        return None, "already-bound"
    session = row.get("session_id")
    # A held remote Codex gate compares its recorded parent_pane with the row.
    if isinstance(session, str) and any(os.path.lexists(directory / f"remote-codex-{session}{s}")
                                        for s in ("", ".sending")):
        return None, "codex-gate-pending"
    # The repaired row must be one registry-backfill will then bind.
    binding, reason = match(dict(base, parent_pane=pane), True, local, live)
    if not binding and not (current and reason == "bound"):
        return None, f"backfill-{reason}"
    return dict(base, parent_pane=pane, **(binding if rebind else {})), None


def children(data, parent):
    """Ids of the active remote rows whose latest line names this parent."""
    return sorted(name for name, row in registry(data, remote=True).items()
                  if row.get("state") == "active" and row.get("parent_id") == parent)


def plan(data, names, extra, directory, pane_wanted=None):
    local, remote = registry(data[0]), registry(data[1], remote=True)
    live = inventory(extra, local, remote)
    lines = data[1].splitlines(keepends=True)
    latest = {json.loads(line)["id"]: i for i, line in enumerate(lines)}
    report, refused, changed = [], [], 0
    for name in names:
        row = remote.get(name)
        updated, reason = check(name, row, local, live, directory, pane_wanted)
        if reason:
            refused.append(name)
            report.append(f"refuse id={name} reason={reason}")
            continue
        pane = updated["parent_pane"]
        if updated == row:
            report.append(f"current id={name} parent={row['parent_id']} pane={pane}")
            continue
        previous = row.get("parent_pane")
        previous = previous if isinstance(previous, str) and PANE.fullmatch(previous) else "<malformed>"
        diff = {k for k in row.keys() | updated.keys() if row.get(k) != updated.get(k)}
        require(diff <= {"parent_pane", *BINDING}, "only parent_pane and the tmux binding may change")
        old = lines[latest[name]]
        # Keep the line's own terminator, including none on a last line.
        lines[latest[name]] = encoded(updated)[:-1] + old[len(old.rstrip(b"\r\n")):]
        changed += 1
        rebound = " server=rebound" if diff & set(BINDING) else ""
        report.append(f"plan id={name} parent={row['parent_id']} pane={previous}->{pane}{rebound}")
    counts = f"planned={changed}/{len(names)} current={len(names) - changed - len(refused)} refused={len(refused)}"
    return [data[0], b"".join(lines)], report, refused, counts


def apply(paths, before, first, names, extra, directory, pane_wanted=None):
    root = Path.home() / "sanada_backup_persistent"
    root.mkdir(mode=0o700, exist_ok=True)
    prefix = "remote_registry_" if pane_wanted else "formation_parent_pane_repair_"
    backup = Path(tempfile.mkdtemp(dir=root, prefix=time.strftime(prefix + "%Y%m%d_%H%M%S_")))
    sync_dir(root)
    for path, data in zip(paths, before):
        target = backup / (path.name if path.exists() else path.name + ".absent")
        replace(target, data)
        require(read(target) == data, "backup verification failed", 7)
    print(f"backup={backup}", flush=True)
    # registry.lock cannot keep a pane alive. Recheck every verdict, not only the bytes, before the one write.
    second = plan(before, names, extra, directory, pane_wanted)
    if second != first:
        changed = sorted({line.split()[1] for line in set(first[1]) ^ set(second[1])})
        raise Refused(f"verdict changed before commit for {' '.join(changed) or 'the plan'}: nothing written")
    replace(paths[1], first[0][1])
    verify(paths, [before[0], first[0][1]])


def verify(paths, expected):
    """Reread both files; name every line that is not what the plan wrote."""
    bad = []
    for path, data in zip(paths, expected):
        got, want = read(path).splitlines(keepends=True), data.splitlines(keepends=True)
        bad += [f"{path.name}:{i + 1}" for i in range(max(len(got), len(want))) if got[i:i + 1] != want[i:i + 1]]
    require(not bad, f"written file differs from the plan at {' '.join(bad)}; restore from the backup", 7)


def main(directory, args):
    parser = argparse.ArgumentParser(prog="registry_repair_parent_pane", allow_abbrev=False)
    parser.add_argument("--socket", action="append", type=Path, default=[],
                        help="include a custom absolute tmux socket (as for registry-backfill)")
    parser.add_argument("--apply", action="store_true", help="back up and write (default: dry run)")
    parser.add_argument("--parent", help="select every active remote child of this parent id")
    parser.add_argument("--pane", help="with --parent: the caller's verified pane, which must hold its lock")
    parser.add_argument("ids", nargs="*", help="remote worker ids to repair, named explicitly")
    opts = parser.parse_args(args)
    if any(not p.is_absolute() for p in opts.socket):
        parser.error("--socket requires an absolute path")
    if opts.parent is None:
        if not opts.ids or opts.pane is not None:
            parser.error("name the ids, or give --parent and --pane")
    elif opts.ids or not IDENTITY.fullmatch(opts.parent) or not PANE.fullmatch(opts.pane or ""):
        parser.error("--parent needs a valid id and --pane a pane id, and no ids")
    if len(set(opts.ids)) != len(opts.ids) or not all(IDENTITY.fullmatch(n) for n in opts.ids):
        parser.error("ids must be distinct, valid worker ids")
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
            ids = opts.ids or children(before[1], opts.parent)
            first = plan(before, ids, opts.socket, directory, opts.pane)
            after, report, refused, counts = first
            for line in report:
                print(line)
            require(not refused, f"refused {len(refused)}/{len(ids)}: nothing written")
            if opts.apply and after != before:
                apply(paths, before, first, ids, opts.socket, directory, opts.pane)
            print("applied" if opts.apply else "dry-run", counts)
    except Refused as error:
        print(f"registry_repair_parent_pane: {error}", file=sys.stderr)
        return error.code
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"registry_repair_parent_pane: failed ({type(error).__name__})", file=sys.stderr)
        return 7
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2:]))
