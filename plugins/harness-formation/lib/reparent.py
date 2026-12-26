"""Host-1 handoff transaction. bin/formation proves the caller before entry."""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tmux_server

USAGE = "formation reparent [--approve] OLD NEW WORKER... | --apply ID | --cancel ID"
IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
PANE = re.compile(r"%[0-9]+")
RESERVED = re.compile(r"pane-[0-9]+|unknown|formation-relay|mail-nudge")


class Refused(Exception):
    def __init__(self, reason, code=5):
        super().__init__(reason)
        self.code = code


def require(ok, reason, code=5):
    if not ok:
        raise Refused(reason, code)


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def read(path):
    require(not path.is_symlink() and (not path.exists() or path.is_file()),
            f"expected a regular file at {path}")
    return path.read_bytes() if path.exists() else b""


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".reparent-")
    try:
        with os.fdopen(fd, "wb") as out:
            if path.exists():
                os.fchmod(out.fileno(), stat.S_IMODE(path.stat().st_mode))
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        sync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


@contextlib.contextmanager
def locked(path, directory=False):
    # All descriptors are private to this process. A relay must never own one.
    flags = os.O_RDONLY if directory else os.O_CREAT | os.O_RDWR
    fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                require(time.monotonic() < deadline, f"busy: {path.name}", 75)
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def tmux(*args):
    result = subprocess.run(tmux_server.command(*args), capture_output=True, close_fds=True,
                            timeout=5, text=True)
    require(result.returncode == 0, "tmux command failed", 7)
    return result.stdout


def live_panes():
    # Keep any extra pipes in the last field. Older tmux escapes control separators.
    fields = ("pid", "pane_id", "pane_pid", "pane_dead", "@formation_identity_locked",
              "@formation_parent_pane", "@formation_parent_id")
    panes = {}
    for line in tmux("list-panes", "-a", "-F", "|".join("#{" + f + "}" for f in fields)).splitlines():
        server, pane, pid, dead, name, route, parent = line.split("|", 6)
        if dead == "0":
            panes[pane] = (name, server, pid, parent, route)
    return panes


def endpoint(name, local, live, missing=False):
    matches = [p for p, info in live.items() if info[0] == name]
    if missing and not matches:
        return None
    require(len(matches) == 1, f"need one live locked pane for {name}")
    pane = matches[0]
    row = local.get(name)
    require(PANE.fullmatch(pane) and "|" not in live[pane][3] and (row is None or row["pane_id"] == pane)
            and not any(r["id"] != name and r["pane_id"] == pane for r in local.values()),
            f"pane mismatch for {name}")
    require(row is not None or not live[pane][3], f"missing worker registration for {name}")
    return [pane, *live[pane][1:3], (row or {}).get("session_id")]


def registry(data, remote=False):
    rows = {}
    for line in data.splitlines():
        row = json.loads(line)
        require(isinstance(row, dict) and isinstance(row.get("id"), str), "invalid registry row")
        if not remote:
            require(isinstance(row.get("pane_id"), str) and row["id"] not in rows,
                    "invalid or duplicate local registration")
        rows[row["id"]] = row  # last remote row wins, including a close
    return rows


def number(path):
    if not path.exists() and not path.is_symlink():
        return 0
    value = read(path)
    require(re.fullmatch(rb"[0-9]{1,18}\n?", value), f"invalid counter {path.name}")
    return int(value)


def mail_rows(data):
    for line in data.splitlines(keepends=True):
        try:
            obj = json.loads(line)
        except ValueError:
            obj = None  # Preserve historical torn lines, as mailbox_read does.
        yield line, obj if isinstance(obj, dict) else {}


def append_rows(data, rows):
    if not rows:
        return data
    return data + (b"\n" if data and not data.endswith(b"\n") else b"") + b"".join(map(encoded, rows))


def request_snapshot(home):
    # Keep the schema gate and compaction semantics in lib/requests.sh.
    result = subprocess.run(
        ["/bin/bash", "-c", 'source "$1" && _request_snapshot_unlocked',
         "_", str(Path(__file__).with_name("requests.sh"))],
        env=dict(os.environ, FORMATION_HOME=str(home)), capture_output=True,
        close_fds=True, timeout=10)
    require(result.returncode == 0, "cannot read requests", 7)
    return {row["request_id"]: row for row in json.loads(result.stdout)}


def bindings(local, remote, live, old, new, workers):
    require(old not in remote and new not in remote, "a lead id is reserved remotely")
    target = endpoint(new, local, live)
    source = endpoint(old, local, live, missing=True)
    seen = set(workers)
    parent = new
    while parent:
        require(parent not in seen, "parent cycle")
        seen.add(parent)
        parent = local.get(parent, {}).get("parent_id")

    children = {}
    for name in workers:
        require(name in local or name in remote, f"unknown worker {name}", 2)
        require(name not in local or name not in remote, f"ambiguous worker {name}")
        if name in local:
            identity = endpoint(name, local, live)
        else:
            row = remote[name]
            require(row.get("state") == "active" and row.get("host") and row.get("session_id")
                    and PANE.fullmatch(row.get("pane_id", "")), f"inactive or invalid worker {name}")
            identity = [row["pane_id"], row["host"], row["session_id"]]
        children[name] = identity
    return source, target, children


def check_routes(plan, before, local, remote, live, resume):
    new_route = [plan["new"], plan["target"][0]]
    for name in plan["children"]:
        row = local.get(name) or remote[name]
        route = [row.get("parent_id"), row.get("parent_pane")]
        original = before[name]
        old_route = [original.get("parent_id"), original.get("parent_pane")]
        require(old_route[0] == plan["old"] and
                (plan["source"] is None or old_route[1] == plan["source"][0]),
                f"wrong source route for {name}")
        require(route == old_route or (resume and route == new_route), f"route changed for {name}")
        if name in local:
            require(PANE.fullmatch(old_route[1] or ""), f"incomplete route for {name}")
            options = live[row["pane_id"]][3:]
            require(all(opt == old or (resume and opt == new)
                        for opt, old, new in zip(options, old_route, new_route)),
                    f"pane options disagree for {name}")


def change_pane(name, binding, route):
    pane = binding[0]
    live = live_panes().get(pane)
    require(live and live[:3] == (name, *binding[1:3]), f"recycled pane for {name}")
    if live[3:] != tuple(route):
        tmux("set-option", "-pt", pane, "@formation_parent_id", route[0], ";",
             "set-option", "-pt", pane, "@formation_parent_pane", route[1])
        require(live_panes().get(pane) == (*live[:3], *route), f"cannot verify pane for {name}", 7)


def select_mail(data, old, workers, cursor):
    selected = []
    for _, row in mail_rows(data):
        if row.get("kind") == "order":
            continue  # Both directions of a doorbell stay with the ledger's original parties.
        name = row.get("from")
        if row.get("to") != old or not isinstance(name, str) or name not in workers:
            continue
        session = workers[name].get("session_id")
        if session and row.get("session_id") and row["session_id"] != session:
            continue
        require(type(row.get("seq")) is int and row["seq"] > 0, "invalid source sequence")
        if row["seq"] > cursor:
            require(isinstance(row.get("body"), str) and "\0" not in row["body"], "invalid unread message")
            selected.append(row)
    return sorted(selected, key=lambda row: row["seq"])


def screen_mail(rows):
    """Apply the normal mailbox check before journaling. Bodies stay off argv."""
    if not rows:
        return [], []
    check = r"""
        source "$1" && declare -F is_credential_like >/dev/null && command -v grep >/dev/null || exit 1
        while IFS= read -r -d '' body; do
            if is_credential_like "$body"; then printf 1; else printf 0; fi
        done
    """
    result = subprocess.run(
        ["/bin/bash", "-c", check, "_", str(Path(__file__).with_name("redact.sh"))],
        env={"PATH": os.environ["PATH"], "LC_ALL": "C"}, close_fds=True, timeout=10,
        input="".join(row["body"] + "\0" for row in rows), encoding="utf-8", capture_output=True)
    flags = result.stdout
    require(result.returncode == 0 and len(flags) == len(rows) and re.fullmatch("[01]+", flags),
            "could not screen unread mail", 7)
    return ([r for r, flag in zip(rows, flags) if flag == "0"],
            [r["seq"] for r, flag in zip(rows, flags) if flag == "1"])


def transferred(row, plan, seq):
    previous = row.get("reparented_from") or {}
    origin = dict(handoff=plan["id"], seq=row["seq"], to=plan["old"],
                  original_seq=previous.get("original_seq", row["seq"]),
                  original_to=previous.get("original_to", plan["old"]))
    return dict(row, seq=seq, to=plan["new"], reparented_from=origin)


def move_mail(data, selected, plan, high):
    """Keep one live row per message id. Replay recognizes a whole log replacement."""
    originals = {row["seq"]: row for row in selected}
    require(len(originals) == len(selected), "duplicate source sequence")
    kept, moved, found = [], {}, set()
    for line, row in mail_rows(data):
        seq = row.get("seq")
        if type(seq) is int:
            high = max(high, seq)
            if seq in originals:
                require(seq not in found and row == originals[seq], "source message changed")
                found.add(seq)
                continue
        origin = row.get("reparented_from")
        if isinstance(origin, dict) and origin.get("handoff") == plan["id"]:
            prior = origin["seq"]
            require(prior in originals and prior not in moved and type(seq) is int
                    and seq > prior and row == transferred(originals[prior], plan, seq),
                    "inconsistent handoff provenance")
            moved[prior] = seq
        kept.append(line)
    if moved:
        require(not found and moved.keys() == originals.keys(), "incomplete mailbox handoff")
        return data, moved, high
    require(found == originals.keys(), "missing source message")
    transfers = []
    for seq, row in originals.items():
        high += 1
        require(high < 10**18, "mailbox sequence overflow")
        moved[seq] = high
        transfers.append(transferred(row, plan, high))
    return append_rows(b"".join(kept), transfers), moved, high


def select_requests(current, old, workers, mail):
    done = {r["seq"] for r in mail if r.get("kind") == "done"}
    return [r for r in current.values()
            if not r["closed"] and r["worker_id"] in workers and r["parent_id"] == old
            and (r["state"] == "WAITING_PARENT" or
                 (r["state"] == "DONE_UNACKED" and r.get("mailbox_seq") in done))]


def move_requests(current, selected, new, moved, stamp):
    changes = []
    for row in selected:
        after = dict(row, parent_id=new, event="reparent", updated_at=stamp)
        if row["state"] == "DONE_UNACKED":
            after["mailbox_seq"] = moved[row["mailbox_seq"]]
        latest = current.get(row["request_id"])
        if latest == after:
            continue
        require(latest == row, "request changed during recovery")
        changes.append(after)
    return changes


def route_updates(data, names, parent, pane, remote=False):
    if remote:
        latest = registry(data, True)
        return append_rows(data, [dict(latest[name], parent_id=parent, parent_pane=pane)
                                  for name in names if latest[name].get("parent_id") != parent])
    output = []
    for line in data.splitlines(keepends=True):
        row = json.loads(line)
        if row["id"] in names:
            row.update(parent_id=parent, parent_pane=pane,
                       parent_route_state="ROUTABLE", parent_route_reason=None)
            line = encoded(row)
        output.append(line)
    return b"".join(output)


def clear_pending(path):
    path.unlink()
    sync_dir(path.parent)


def apply(home, plan, local, remote, live, resume):
    directory = home / "formation"
    pending = directory / "reparent/pending"
    saved = pending.parent / plan["id"]
    old, new = plan["old"], plan["new"]
    workers = plan["children"]
    target = plan["target"][0]
    log = home / "mailbox/log.jsonl"
    seq = home / "mailbox/log.jsonl.seq"
    cursors = home / "mailbox/cursor"
    events = home / "requests/events.jsonl"
    local_file, remote_file = directory / "registry.jsonl", directory / "remote_registry.jsonl"
    mail = read(log)
    current = request_snapshot(home) if read(events) else {}
    old_cursor, new_cursor = number(cursors / f"{old}.txt"), number(cursors / f"{new}.txt")
    high = number(seq)

    if resume:
        before = json.loads(read(saved / "before.json"))
        require(old_cursor == before["cursor"] and new_cursor == before["new_cursor"],
                "cursor changed during recovery")
        require(not screen_mail(before["mail"])[1], "mail policy changed during recovery")
    else:
        rows = {name: local.get(name) or remote[name] for name in workers}
        unread, skipped = screen_mail(select_mail(mail, old, rows, old_cursor))
        decisions = select_requests(current, old, workers, unread)
        before = dict(rows=rows, mail=unread, skipped_credential_seqs=skipped,
                      requests=decisions, cursor=old_cursor,
                      new_cursor=new_cursor, counter=high, stamp=now())

    check_routes(plan, before["rows"], local, remote, live, resume)
    updated, moved, maximum = move_mail(mail, before["mail"], plan, max(high, new_cursor))
    require(all(n > max(new_cursor, before["counter"]) for n in moved.values()),
            "transferred message below the original sequence floor")
    changes = move_requests(current, before["requests"], new, moved, before["stamp"])
    locals_ = [w for w in workers if w in local]
    remotes = [w for w in workers if w in remote]
    updates = {}
    if locals_:
        updates[local_file] = route_updates(read(local_file), locals_, new, target)
    if remotes:
        updates[remote_file] = route_updates(read(remote_file), remotes, new, target, True)
    if moved:
        updates[log] = updated
    if maximum > high:
        updates[seq] = f"{maximum}\n".encode()
    if changes:
        updates[events] = append_rows(read(events), changes)

    if not resume:
        replace(saved / "before.json", encoded(before))
        replace(pending, encoded(dict(id=plan["id"], participants=[old, new, *workers])))

    undo, changed = {}, []
    try:
        for name in locals_:
            changed.append(name)
            change_pane(name, workers[name], (new, target))
        for path, data in updates.items():
            previous = read(path)
            if data != previous:
                undo[path] = previous if path.exists() else None
                replace(path, data)
            require(read(path) == data, f"could not verify {path.name}", 7)
        latest = live_panes()
        require(endpoint(new, local, latest) == plan["target"], "successor changed during commit")
        for name in locals_:
            require(latest.get(workers[name][0]) == (name, *workers[name][1:3], new, target),
                    f"pane changed during commit for {name}")
        receipt = dict(plan, phase="complete", moved=len(moved),
                       skipped_credential_seqs=before.get("skipped_credential_seqs", []),
                       requests=[r["request_id"] for r in before["requests"]])
        replace(saved / "plan.json", encoded(receipt))
    except Exception:
        if not resume:
            # Nothing can consume these rows while the directory lock is exclusive.
            for path, original in reversed(list(undo.items())):
                if original is None:
                    path.unlink(missing_ok=True)
                elif read(path) != original:
                    replace(path, original)
            for name in reversed(changed):
                change_pane(name, workers[name], (old, before["rows"][name]["parent_pane"]))
            replace(saved / "plan.json", encoded(plan))
            clear_pending(pending)
        raise
    clear_pending(pending)
    return receipt


def read_plan(root, handoff):
    require(re.fullmatch("[0-9a-f]{32}", handoff), USAGE, 2)
    path = root / handoff / "plan.json"
    require(not path.parent.is_symlink() and path.is_file(), "unknown handoff", 8)
    plan = json.loads(read(path))
    require(plan["id"] == handoff, "wrong handoff id", 8)
    return plan


def verify_actor(actor, pane, plan, live, local, approve=False):
    if not actor:
        return
    role = "source" if actor == plan["old"] else "target"
    require(not plan["operator"] and (actor == plan["old"] or
            (not approve and actor == plan["new"])), "not authorized for this handoff", 8)
    actual = endpoint(actor, local, live)
    require(actual[0] == pane and actual == plan[role], "caller binding changed", 8)


def command(home, actor, pane, args):
    directory = home / "formation"
    root = directory / "reparent"
    pending = root / "pending"
    action = args.pop(0) if args and args[0].startswith("--") else ""
    if action in ("--apply", "--cancel"):
        require(len(args) == 1, USAGE, 2)
        plan = read_plan(root, args[0])
        require(plan["phase"] != "cancelled", "revoked consent", 8)
        old, new, names = plan["old"], plan["new"], list(plan["children"])
    else:
        require(action in ("", "--approve") and len(args) >= 3 and
                len(set(args)) == len(args) and
                all(IDENTITY.fullmatch(n) and not RESERVED.fullmatch(n) for n in args), USAGE, 2)
        old, new, *names = args
        require(actor == old or (not actor and not action), "only the old parent can approve", 8)
        plan = None

    local = registry(read(directory / "registry.jsonl"))
    remote = registry(read(directory / "remote_registry.jsonl"), True)
    routes = (local.get(name) or remote.get(name, {}) for name in (old, new, *names))
    tmux_server.bind(routes, same_server=bool(pane))
    live = live_panes()
    interrupted = json.loads(read(pending))["id"] if pending.exists() else None
    if plan:
        verify_actor(actor, pane, plan, live, local, action == "--cancel")
        if plan["phase"] == "complete":
            require(action != "--cancel", "handoff already completed")
            if interrupted == plan["id"]:
                clear_pending(pending)
            return plan
        require(plan["phase"] == "approved", "invalid handoff phase")
        if action == "--cancel":
            require(interrupted != plan["id"], "resume the interrupted handoff first")
            plan["phase"] = "cancelled"
            replace(root / plan["id"] / "plan.json", encoded(plan))
            return plan

    source, target, children = bindings(local, remote, live, old, new, names)
    if plan is None:
        proposed = dict(old=old, new=new, source=source, target=target, children=children,
                        operator=not actor)
        verify_actor(actor, pane, proposed, live, local, approve=True)
        for path in sorted(root.glob("*/plan.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True):
            existing = read_plan(root, path.parent.name)
            same = all(existing[k] == v for k, v in proposed.items())
            if not action and same and existing["phase"] == "complete" and all(
                (local.get(w) or remote[w]).get("parent_id") == new
                and (local.get(w) or remote[w]).get("parent_pane") == target[0]
                and (w in remote or live[children[w][0]][3:] == (new, target[0])) for w in names
            ):
                if interrupted == existing["id"]:
                    clear_pending(pending)
                return existing
            if existing["phase"] != "approved" or not children.keys() & existing["children"].keys():
                continue
            require(same, "cancel the conflicting approval first")
            plan = existing
            break
        if plan is None:
            require(not interrupted, f"resume handoff {interrupted} first", 75)
            before = {name: local.get(name) or remote[name] for name in names}
            check_routes(proposed, before, local, remote, live, False)
            plan = dict(proposed, id=uuid.uuid4().hex, phase="approved", created_at=now())
            (root / plan["id"]).mkdir(mode=0o700)
            sync_dir(root)
            replace(root / plan["id"] / "plan.json", encoded(plan))
        if action == "--approve":
            return plan
    else:
        require(children == plan["children"] and target == plan["target"],
                "successor or child binding changed")
        prior = plan["source"]
        require(source == prior or
                (source is None and prior and prior[0] not in live and
                 (old not in local or (local[old]["pane_id"] == prior[0]
                                       and local[old].get("session_id") == prior[3]))),
                "source identity was reassigned")

    require(not interrupted or interrupted == plan["id"], f"resume handoff {interrupted} first", 75)
    print(f"handoff={plan['id']} workers={','.join(names)} preimages={root / plan['id']}",
          file=sys.stderr, flush=True)
    return apply(home, plan, local, remote, live, bool(interrupted))


def main():
    home, actor, pane, *args = sys.argv[1:]
    home = Path(home)
    os.umask(0o077)
    directory = home / "formation"
    try:
        with contextlib.ExitStack() as locks:
            require(directory.is_dir(), "missing registry directory", 2)
            locks.enter_context(locked(directory, directory=True))
            for path in (directory / "reparent", home / "requests", home / "mailbox"):
                require(not path.is_symlink(), "invalid store directory")
                if not path.exists():
                    path.mkdir(mode=0o700)
                    sync_dir(path.parent)
            require(not (home / "mailbox/cursor").is_symlink(), "invalid cursor directory")
            for lock in (directory / "registry.lock", home / "requests/events.jsonl.lock",
                         home / "mailbox/log.jsonl.lock"):
                locks.enter_context(locked(lock))
            plan = command(home, actor, pane, args)
        skipped = ",".join(map(str, plan.get("skipped_credential_seqs", [])))
        print(f"handoff={plan['id']} status={plan['phase']} old={plan['old']} new={plan['new']} "
              f"workers={len(plan['children'])} moved={plan.get('moved', 0)} "
              f"requests={len(plan.get('requests', []))} skipped_credential_seqs={skipped or '-'}")
    except Refused as error:
        print(f"formation: reparent: {error}", file=sys.stderr)
        return error.code
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        print("formation: reparent: invalid store or pane data", file=sys.stderr)
        return 5
    except (OSError, subprocess.SubprocessError) as error:
        print(f"formation: reparent: transaction failed ({type(error).__name__})", file=sys.stderr)
        return 7
    return 0


if __name__ == "__main__":
    sys.exit(main())
