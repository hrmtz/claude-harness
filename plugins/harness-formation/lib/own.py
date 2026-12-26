"""The owner's own words (#891 section 12). The register holds pointers into transcripts, never text."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reparent import IDENTITY, Refused, locked, read, require, screen_mail
from typing_label import _text, label
from typing_record import ID, digest

NUMBER = re.compile(r"own-[1-9][0-9]{0,8}")
FIELDS = ("own", "host", "session", "uuid", "line", "time", "digest", "cited_by")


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


def transcript(session):
    require(ID.fullmatch(session) and session not in (".", ".."), "invalid session id", 2)
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    found = sorted(root.glob(f"*/{session}.jsonl"))
    require(found, "transcript not found on this host")
    require(len(found) == 1, "more than one transcript has this session id")
    return found[0].read_bytes()


def inputs(lines):
    """Indexes of rows that carry an input, in file order."""
    for index, line in enumerate(lines):
        try:
            row = json.loads(line)
            if _text(row) and not row.get("isMeta") and not row.get("isSidechain"):
                yield index, row
        except (ValueError, KeyError, TypeError, AttributeError):
            continue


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
    else:
        raise Refused("usage: formation own add <session> <row-uuid> | own show own-N", 2)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Refused as error:
        print(f"formation: REFUSED: {error}", file=sys.stderr)
        sys.exit(error.code)
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"formation: cannot read own register: {error}")
