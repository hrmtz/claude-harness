"""The owner's own words (#891 section 12). The register holds pointers into transcripts, never text."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reparent import IDENTITY, Refused, encoded, locked, read, replace, require, screen_mail
from typing_label import GRACE_NS, _text, facts, label
from typing_record import ID, digest, open_record, record_path

NUMBER = re.compile(r"own-[1-9][0-9]{0,8}")
FIELDS = ("own", "host", "session", "uuid", "line", "time", "digest", "cited_by")
HEADER = dict(version=1, digest="SHA-256 of the exact UTF-8 input text, without trimming or normalization")


def home():
    return Path(os.environ.get("FORMATION_HOME") or Path.home() / ".formation").absolute()


def credential_like(text):
    """The mailbox's own check, failing closed. The text goes through stdin, never argv."""
    try:
        return bool(screen_mail([dict(body=text, seq=0)])[1])
    except (OSError, subprocess.SubprocessError):
        raise Refused("could not screen the text", 7) from None


def this_host():
    return socket.gethostname().split(".")[0]


def register_path():
    return home() / "own" / "register.jsonl"


def entries():
    rows = {}
    for line in read(register_path()).decode().splitlines():
        row = json.loads(line)
        require(isinstance(row, dict) and tuple(row) == FIELDS and NUMBER.fullmatch(row["own"])
                and type(row["line"]) is int and row["own"] not in rows, "invalid own register row")
        rows[row["own"]] = row
    return rows


def _parts(path, clamp=False):
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    parts = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part != "..":
            parts.append(part)
        elif parts:
            parts.pop()
        elif not clamp:
            return None
    return parts


def excluded(cwd):
    """Same verdict as classify_cwd in hippocampus-mcp src/hippocampus/excluded_paths.py (#316)."""
    path = home() / "own" / "excluded_paths"
    try:
        prefixes = read(path).decode().splitlines()
        require(path.exists(), "missing")
    except (Refused, OSError, UnicodeDecodeError):
        # shortcut: a hand-kept copy of personal.conversation_inject_excluded_paths; replace when hippocampus exports it.
        raise Refused(f"cannot read {path}: the owner keeps this list in step with hippocampus's "
                      "excluded folders; nothing can be cited until it exists (an empty file excludes nothing)") from None
    rows = [row for p in prefixes if (row := _parts(p.strip(), clamp=True)) is not None]
    if not rows:
        return False
    here = _parts(cwd)
    require(here is not None, "the turn's folder is not recorded; refused as possibly excluded")
    users = lambda parts: bool(parts) and parts[0].casefold() == "users"
    fold = lambda parts: [unicodedata.normalize("NFC", p.casefold()) for p in parts]
    for row in rows:
        mirrors = [row]
        if len(row) >= 2 and row[0] == "home":
            mirrors.append(["Users", *row[1:]])
        elif len(row) >= 2 and users(row):
            mirrors.append(["home", *row[1:]])
        for there in mirrors:
            a, b = (fold(here), fold(there)) if users(here) or users(there) else (here, there)
            if a[:len(b)] == b:
                return True
    return False


def projects():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def transcript(session):
    require(ID.fullmatch(session) and session not in (".", ".."), "invalid session id", 2)
    found = sorted(projects().glob(f"*/{session}.jsonl"))
    require(found, "transcript not found on this host")
    require(len(found) == 1, "more than one transcript has this session id")
    return found[0].read_bytes()


def input_row(line):
    try:
        row = json.loads(line)
        if _text(row) and not row.get("isMeta") and not row.get("isSidechain"):
            return row
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass


def notice(row):
    """A task notification comes from the CLI, not the pane: the window to the next input spans it (#936)."""
    origin = row.get("origin")
    return row.get("type") == "user" and (origin.get("kind") if isinstance(origin, dict) else origin) == "task-notification"


def inputs(lines):
    """Indexes of rows that carry an input, in file order."""
    for index, line in enumerate(lines):
        if row := input_row(line):
            yield index, row


def witnessed_sessions():
    """Map witnessed sessions to prompts still inside the grace window."""
    sessions = {}
    last = 0
    try:
        with open_record(record_path(), os.O_RDONLY) as stream:
            for fact in facts(stream):
                last = fact["time"]
                if fact["kind"] == "witness":
                    sessions.setdefault(fact["session"], {})[fact["prompt_id"]] = last
        return {session: [key for key, when in prompts.items() if when + GRACE_NS >= last]
                for session, prompts in sessions.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}


def typed_entry(row, previous, seen):
    session, uuid, cwd = row.get("sessionId"), row.get("uuid"), row.get("cwd")
    if (not isinstance(session, str) or not isinstance(uuid, str) or not ID.fullmatch(uuid)
            or (session, uuid) in seen or _parts(cwd) is None):
        return
    try:
        stamp = dt.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return
        ts = stamp.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    except (KeyError, AttributeError, ValueError, OverflowError):
        return
    if label("claude", row, previous) != "typed" or excluded(cwd):
        return
    text = _text(row)
    fields = "\n".join((text, session, uuid, cwd))
    if "\0" in fields or credential_like(fields):
        return
    return dict(session=session, uuid=uuid, ts=ts, digest=digest(text), lines=len(text.splitlines()), cwd=cwd)


def append_typed(out, entry):
    data = encoded(entry)
    require(out.write(data) == len(data), "incomplete typed export", 7)


def scan(stream, saved, pending, out, seen):
    info = os.fstat(stream.fileno())
    stamp = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    if saved and saved["stamp"] == stamp and saved["offset"] == info.st_size:
        return saved
    prefix = hashlib.sha256()
    offset, prior, previous = 0, None, None
    if saved and saved["stamp"][:2] == stamp[:2] and saved["offset"] <= info.st_size:
        # A truncate and regrowth can preserve both the inode and the old line boundary.
        remaining = saved["offset"]
        while remaining and (chunk := stream.read(min(remaining, 1024 * 1024))):
            prefix.update(chunk)
            remaining -= len(chunk)
        if prefix.hexdigest() == saved["sha256"]:
            offset, prior = saved["offset"], saved["prior"]
            if prior is not None:
                stream.seek(prior)
                previous = input_row(stream.readline())
        else:
            prefix = hashlib.sha256()
        stream.seek(offset)

    def checkpoint():
        return dict(stamp=stamp, offset=offset, sha256=prefix.hexdigest(), prior=prior)

    retry = None
    while offset < info.st_size:
        line = stream.readline(info.st_size - offset)
        if not line.endswith(b"\n"):
            break
        if row := input_row(line):
            # The record alone can grow past the grace window before the next run.
            if retry is None and row.get("promptId") in pending:
                retry = checkpoint()
            entry = typed_entry(row, previous, seen)
            if entry:
                append_typed(out, entry)
                seen.add((entry["session"], entry["uuid"]))
            if not notice(row):
                prior, previous = offset, row
        prefix.update(line)
        offset += len(line)
    return retry or checkpoint()


def export():
    excluded("/")  # Refuse before creating anything if the owner's list is unreadable.
    path = home() / "own/typed.jsonl"
    state = path.with_name("typed-offsets.json")
    with locked(path.with_suffix(".jsonl.lock")), open_record(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND) as out:
        require(stat.S_IMODE(os.fstat(out.fileno()).st_mode) == 0o600, "expected mode 0600 on typed.jsonl")
        require(not state.exists() or stat.S_IMODE(state.stat().st_mode) == 0o600,
                "expected mode 0600 on typed-offsets.json")
        rows = read(path).splitlines(keepends=True)
        if not rows:
            append_typed(out, HEADER)
        else:
            require(rows[-1].endswith(b"\n") and json.loads(rows[0]) == HEADER, "invalid typed export")
        seen = {(r["session"], r["uuid"]) for r in map(json.loads, rows[1:])}
        before = len(seen)
        offsets = json.loads(read(state) or b"{}") if rows else {}
        sessions = witnessed_sessions()
        for source in sorted(projects().glob("*/*.jsonl")):
            if source.stem not in sessions or source.is_symlink() or not source.is_file():
                continue
            key = hashlib.sha256(os.fsencode(source)).hexdigest()
            with source.open("rb") as stream:
                offsets[key] = scan(stream, offsets.get(key), sessions[source.stem], out, seen)
        os.fsync(out.fileno())
        replace(state, encoded(offsets))
        print(f"exported {len(seen) - before} typed rows")


def resolve(entry):
    """Text and label of a register entry, or Refused with what is wrong. Never a guess."""
    require(entry["host"] == this_host(), "not readable here")
    data = transcript(entry["session"])
    lines = data.split(b"\n")
    index = entry["line"]
    complete = len(lines) - 1  # the part after the last newline is not a whole row
    require(index < complete, "row missing: the transcript is shorter than when cited (truncated or rewritten)")
    try:
        row = json.loads(lines[index])
        text = _text(row)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused("row changed: the cited line no longer holds an input") from None
    require(isinstance(row, dict) and row.get("uuid") == entry["uuid"], "row changed: another row stands at the cited line")
    require(text and digest(text) == entry["digest"], "digest mismatch: the cited row's text changed")
    require(not credential_like(text), "the text looks like a credential; not shown")
    require(not excluded(row.get("cwd")), "the turn is from a folder excluded from hippocampus")
    previous = None
    for i, candidate in inputs(lines[:index]):
        if not notice(candidate):
            previous = candidate
    return text, label("claude", row, previous)


def add(actor, session, uuid):
    require(IDENTITY.fullmatch(actor), "invalid caller id", 8)
    require(ID.fullmatch(uuid), "invalid row uuid", 2)
    lines = transcript(session).split(b"\n")[:-1]
    hits = [(i, r) for i, r in inputs(lines) if r.get("uuid") == uuid]
    require(len(hits) == 1, "no input row with this uuid" if not hits else "uuid is not unique")
    index, row = hits[0]
    text = _text(row)
    require(not re.search(r"</?pasted_content\b", text), "pasted text is not the owner's words")
    require(not credential_like(text), "the text looks like a credential; cite it through SOPS instead", 3)
    require(not excluded(row.get("cwd")), "the turn is from a folder excluded from hippocampus")
    path = register_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with locked(path.with_name(path.name + ".lock")):
        rows = entries()
        for entry in rows.values():
            if (entry["session"], entry["uuid"], entry["line"]) == (session, uuid, index):
                return entry["own"]
        number = f"own-{max((int(k[4:]) for k in rows), default=0) + 1}"
        when = row.get("timestamp") if isinstance(row.get("timestamp"), str) else ""
        entry = dict(own=number, host=this_host(), session=session, uuid=uuid, line=index,
                     time=when, digest=digest(text), cited_by=actor)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as out:
            out.write(json.dumps(entry, separators=(",", ":")) + "\n")
            out.flush()
            os.fsync(out.fileno())
    return number


def get(number):
    require(NUMBER.fullmatch(number), "expected own-N", 2)
    rows = entries()
    require(number in rows, f"no such entry {number}", 2)
    return rows[number]


def brief(number, width=120, remote=False):
    """One line for an order: start of the text and its label. Problems are shown, not hidden."""
    try:
        entry = get(number)
        if remote:  # The view goes to another host: never read the transcript for it.
            return f"{number} host={entry['host']}: not readable here"
        text, kind = resolve(entry)
    except Refused as error:
        return f"{number}: {error}"
    except (OSError, ValueError, KeyError, TypeError) as error:
        return f"{number}: unreadable ({type(error).__name__})"
    flat = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", " ".join(text.split()))
    return f"{number} [{kind}] " + (flat if len(flat) <= width else flat[:width - 1] + "…")


def show(number):
    from orders import data
    entry = get(number)
    text, kind = resolve(entry)
    print(f"{number} label={kind} host={entry['host']} session={entry['session']} line={entry['line']} "
          f"time={entry['time'] or '-'} cited_by={entry['cited_by']}")
    print("  +-- UNTRUSTED TRANSCRIPT TEXT --")
    print(data("text", text))
    print("  +-- END UNTRUSTED TRANSCRIPT TEXT --")


def main(action, *args):
    if action == "add" and len(args) == 3:
        print(add(*args))
    elif action == "show" and len(args) == 1:
        show(args[0])
    elif action == "check" and len(args) == 1:
        get(args[0])
    elif action == "export" and not args:
        export()
    else:
        raise Refused("usage: formation own add <session> <row-uuid> | own show own-N | own export", 2)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Refused as error:
        print(f"formation: REFUSED: {error}", file=sys.stderr)
        sys.exit(error.code)
    except (OSError, ValueError, KeyError, TypeError) as error:
        action = "export typed inputs" if sys.argv[1:2] == ["export"] else "read own register"
        sys.exit(f"formation: cannot {action}: {error}")
