"""One-off: point named remote rows at their parent's one live pane.

A lead handed over by reusing its id on a new pane leaves remote rows that
still name the old pane, and registry-backfill refuses them (pane-mismatch).
Rewrite parent_pane of exactly the named rows, in place, and nothing else.
Run from a checkout: python3 -IB lib/registry_repair_parent_pane.py DIR [--apply] ID...
The parent is checked live, then written after a final recheck; a parent that exits in
between is not caught (registry.lock cannot hold a pane). Run it from the parent's own pane.
"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from registry_backfill import inventory, match
from reparent import IDENTITY, PANE, Refused, encoded, locked, read, registry, replace, require, sync_dir


def check(name, row, local, live, directory):
    """Return (new parent pane, None) or (None, refusal reason)."""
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
    # A current row passes the same checks: it must already be, or then be, a valid binding.
    current = row.get("parent_pane") == pane
    if not current and ("tmux_socket" in row or "tmux_server_pid" in row):
        return None, "already-bound"
    session = row.get("session_id")
    # A held remote Codex gate compares its recorded parent_pane with the row.
    if isinstance(session, str) and any(os.path.lexists(directory / f"remote-codex-{session}{s}")
                                        for s in ("", ".sending")):
        return None, "codex-gate-pending"
    # The repaired row must be one registry-backfill will then bind.
    binding, reason = match(dict(row, parent_pane=pane), True, local, live)
    if not binding and not (current and reason == "bound"):
        return None, f"backfill-{reason}"
    return pane, None


def plan(data, names, extra, directory):
    local, remote = registry(data[0]), registry(data[1], remote=True)
    live = inventory(extra, local, remote)
    lines = data[1].splitlines(keepends=True)
    latest = {json.loads(line)["id"]: i for i, line in enumerate(lines)}
    report, refused, changed = [], [], 0
    for name in names:
        row = remote.get(name)
        pane, reason = check(name, row, local, live, directory)
        if reason:
            refused.append(name)
            report.append(f"refuse id={name} reason={reason}")
            continue
        if row.get("parent_pane") == pane:
            report.append(f"current id={name} parent={row['parent_id']} pane={pane}")
            continue
        previous = row.get("parent_pane")
        previous = previous if isinstance(previous, str) and PANE.fullmatch(previous) else "<malformed>"
        updated = dict(row, parent_pane=pane)
        require({k for k in row.keys() | updated.keys() if row.get(k) != updated.get(k)} == {"parent_pane"},
                "only parent_pane may change")
        old = lines[latest[name]]
        # Keep the line's own terminator, including none on a last line.
        lines[latest[name]] = encoded(updated)[:-1] + old[len(old.rstrip(b"\r\n")):]
        changed += 1
        report.append(f"plan id={name} parent={row['parent_id']} pane={previous}->{pane}")
    counts = f"planned={changed}/{len(names)} current={len(names) - changed - len(refused)} refused={len(refused)}"
    return [data[0], b"".join(lines)], report, refused, counts


def apply(paths, before, first, names, extra, directory):
    root = Path.home() / "sanada_backup_persistent"
    root.mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=root, prefix=time.strftime("formation_parent_pane_repair_%Y%m%d_%H%M%S_")))
    sync_dir(root)
    for path, data in zip(paths, before):
        target = backup / (path.name if path.exists() else path.name + ".absent")
        replace(target, data)
        require(read(target) == data, "backup verification failed", 7)
    print(f"backup={backup}", flush=True)
    # registry.lock cannot keep a pane alive. Recheck every verdict, not only the bytes, before the one write.
    second = plan(before, names, extra, directory)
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
    parser.add_argument("ids", nargs="+", help="remote worker ids to repair, named explicitly")
    opts = parser.parse_args(args)
    if any(not p.is_absolute() for p in opts.socket):
        parser.error("--socket requires an absolute path")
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
            first = plan(before, opts.ids, opts.socket, directory)
            after, report, refused, counts = first
            for line in report:
                print(line)
            require(not refused, f"refused {len(refused)}/{len(opts.ids)}: nothing written")
            if opts.apply and after != before:
                apply(paths, before, first, opts.ids, opts.socket, directory)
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
