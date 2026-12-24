#!/usr/bin/env python3
"""Route Claude's delayed task output to the existing credential scrubbers (#539)."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from contextlib import nullcontext
from pathlib import Path
import re
import secrets
import stat
import time
import subprocess
import sys

from credential_value_scrub import is_json, marked_offset, nodes, notification_texts, tail_marker, write_mark

HERE = Path(__file__).resolve().parent
VALUE = "credential_value_scrub.sh"
HASH = "credential_scrub.sh"
FAILURE = "Task output credential scan failed. Check the transcript."
BACKGROUND = "Task output credential scan is still running in the background."
INTERRUPTED = "An earlier background task output credential scan stopped early. This scan rechecked it."
RECHECKED = ("Task output credential recheck state was unreadable or did not match the transcript. "
             "This scan rechecked the whole transcript.")
WAIT = 30  # under the 40-second Stop/SessionEnd hook timeout (#593)
# SessionStart: earlier transcripts of this project, e.g. from a killed session (#583).
START_WAIT = 3  # the session waits this long at most; the rest runs in the background
EARLIER_FILES = 8  # newest first
EARLIER_BYTES = 256 << 20  # not yet swept, across those files
READ_LIMIT = EARLIER_BYTES  # the most one reader pass reads, whatever a cursor says
SESSION_FILE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.jsonl")
SKIPPED = ("Task output credential scan left {count} earlier transcript(s) of this project unchecked "
           "(over its limit). Each session start checks the newest ones first.")
NOT_CHECKED = "Task output credential scan did not check earlier transcript(s) {names}: {why}."
UNRECORDED = ("Task output credential scan could not record this session's process, so a later "
              "session start cannot tell whether this transcript is still being written.")
UNDECIDED = ("Task output credential scan did not touch earlier transcript(s) {names} with unchecked "
             "rows: it cannot tell whether their sessions are still running.")
REGISTER_WAIT = 5  # seconds a session start waits for a sweep of its transcript
TAIL_READ = 64 << 10  # the most read from the end to judge the last row
LONG_ROW = "long"  # partial_tail: an unfinished last row longer than TAIL_READ
STRAY = ("Task output credential scan removed {count} private copy file(s) left by an interrupted rewrite "
         "of an earlier transcript; that transcript is checked again.")
OVERLONG = ("Task output credential scan cannot check a row of {name} longer than 256 MiB: it was not "
            "read. Check that file before sharing it.")
UNFINISHED = ("Task output credential scan cannot check the unfinished last row of earlier transcript(s) "
              "{names}: the session stopped while writing it. Check the end of those files before sharing them.")
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError)


def task_read(payload, session):
    # Ordinary Read results include source examples and fixtures (#374).
    response = payload.get("tool_response")
    if payload.get("tool_name") != "Read" or not isinstance(response, dict):
        return False
    file = response.get("file")
    if not isinstance(file, dict) or not isinstance(file.get("filePath"), str):
        return False
    path = Path(file["filePath"])
    return (path.is_absolute() and ".." not in path.parts
            and path.parts[-3:-1] == (session, "tasks")
            and re.fullmatch(r"[A-Za-z0-9_-]+\.output", path.name) is not None)


def read_row(stream, remaining):
    """The next row, reading at most `remaining` bytes (b"" at the end or when none are
    left), or None for a row that does not end within them: such a row is never held
    in memory, only scanned for its end in 1 MiB pieces (#583, rev-706 r3)."""
    if remaining <= 0:
        return b""  # the rest waits for the next sweep
    first = stream.readline(min(remaining, 1 << 20))
    if first.endswith(b"\n") or len(first) < min(remaining, 1 << 20):
        return first  # a whole row, or the last one cut by the end of the file
    start = stream.tell() - len(first)
    offset, limit = stream.tell(), start + remaining
    while offset < limit:
        chunk = os.pread(stream.fileno(), min(1 << 20, limit - offset), offset)
        if not chunk:
            break  # the end of the file: an unfinished last row
        if (newline := chunk.find(b"\n")) >= 0:
            offset += newline + 1
            break
        offset += len(chunk)
    else:
        stream.seek(start)
        return None
    stream.seek(start)
    return stream.read(offset - start)


def notifications(stream, offset):
    """A queued message can land as a user turn or as an in-turn attachment. Returns
    the texts, the offset of the first row not read and whether that row is longer
    than READ_LIMIT (it is never read)."""
    stream.seek(offset)
    texts, remaining = {}, READ_LIMIT
    while True:
        line = read_row(stream, remaining)
        if line is None:
            return "\n".join(texts), stream.tell(), True
        if not line:
            break
        remaining -= len(line)
        if not line.endswith(b"\n") and not is_json(line):
            # Keep the partial row pending without postponing complete events.
            return "\n".join(texts), stream.tell() - len(line), False
        for text in notification_texts(line):
            texts[text] = None
    return "\n".join(texts), stream.tell(), False


def scrub(script, payload, *, sweep=False):
    env = dict(os.environ, HARNESS_NOTIFICATION_SWEEP=payload["transcript_path"]) if sweep else None
    return subprocess.run(["bash", HERE / script], input=json.dumps(payload).encode(),
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout


def unchecked_tail(stream, path):
    """The text of the rows after the tail marker, the marker as read, the offset of
    the first row not read (a partial row waits for a later sweep), whether the
    marker was damaged and whether that row is longer than READ_LIMIT. No marker: no trigger was ever redacted here."""
    try:
        with os.fdopen(os.open(tail_marker(path), os.O_RDONLY | os.O_NOFOLLOW), "r") as file:
            mark = file.read()
    except FileNotFoundError:
        return "", None, 0, False, False
    except (OSError, ValueError):
        mark = ""  # Unreadable: recheck every row.
    start = marked_offset(mark, os.fstat(stream.fileno()))
    broken = start is None  # damaged, or from a replaced transcript
    start = start or 0
    while start:  # Start at the row that holds the offset.
        size = min(start, 1 << 20)
        head = os.pread(stream.fileno(), size, start - size)
        if b"\n" in head:
            start -= size - head.rfind(b"\n") - 1
            break
        start -= size
    stream.seek(start)
    texts, remaining = [], READ_LIMIT
    while line := read_row(stream, remaining):  # None: a row over READ_LIMIT stops it too
        remaining -= len(line)
        if not line.endswith(b"\n") and not is_json(line):
            break  # The cursor revisits a partial row.
        start += len(line)
        try:
            texts += [node for node in nodes(json.loads(line)) if isinstance(node, str)]
        except ValueError:
            texts.append(line.decode(errors="replace"))  # still check a malformed row
    return "\n".join(texts), mark, start, broken, line is None


def scrub_notifications(stream, offset, path, session):
    tail, mark, checked, broken, tail_overlong = unchecked_tail(stream, path)
    text, end, overlong = notifications(stream, offset)
    text = "\n".join(filter(None, (text, tail)))
    messages = [RECHECKED] if broken else []
    if overlong or tail_overlong:
        if note_once(path, os.fstat(stream.fileno()), ".overlong"):
            messages.append(OVERLONG.format(name=Path(path).name))
    retry = False
    for script in (VALUE, HASH):
        if not text:
            break
        # These rows are already on disk. Their launch tool_use_id refers
        # to another result and must not be used for confirmation (#450).
        try:
            out = scrub(script, dict(session_id=session, transcript_path=path,
                                     hook_event_name="PostToolUse", tool_name="Monitor",
                                     tool_response={"stdout": text}), sweep=True)
            if not out:
                continue
            result = json.loads(out)
            if message := result["hookSpecificOutput"]["additionalContext"]:
                messages.append(message)
            retry |= result.get("scanSkipped") is not True
        except ERRORS:
            messages.append(FAILURE)  # still run the other detector
            retry = True
        if script == VALUE:
            # A pattern rewrite may already have removed a known value.
            text = "\n".join(filter(None, (notifications(stream, offset)[0], unchecked_tail(stream, path)[0])))
    if mark is not None and not retry:
        # Both detectors checked the rows up to `checked`. A rewrite that lowered
        # the marker meanwhile keeps its offset until a later sweep reads the rows.
        marker = tail_marker(path)
        try:
            with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW), "r") as file:
                current = file.read()
        except (OSError, ValueError):
            current = None  # removed or damaged: the next sweep rechecks every row
        if current == mark:
            write_mark(marker, checked, os.fstat(stream.fileno()))
    return (offset if retry else end), messages


def state_file(path, suffix=""):
    state = Path.home() / ".claude/state/credential_scrub/notifications"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    return state / (hashlib.sha256(os.fsencode(path)).hexdigest() + suffix)


def note_late(path, record):
    """Append to the record of sweeps whose hook stopped waiting (#593).

    The hook appends "? <run>" when it stops waiting. A sweep that cannot deliver
    its reply appends "? <run>" and "<run> <messages>": counts and key names,
    never a value.
    """
    try:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
        with os.fdopen(os.open(state_file(path, ".late"), flags, 0o600), "ab") as file:
            file.write(record + b"\n")
    except OSError:
        pass


def late_messages(path, run):
    # Report what other sweeps found after their hook stopped waiting, or that they died.
    late = state_file(path, ".late")
    taken = late.with_suffix(".taken")
    try:
        late.rename(taken)  # A later append starts a new record.
        with os.fdopen(os.open(taken, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
            records = [record.decode().partition(" ") for record in file.read().splitlines()]
        taken.unlink()
    except FileNotFoundError:
        return []
    own = [record for record in records if run in (record[0], record[2])]
    if own:  # This run's outcome is not known yet.
        note_late(path, "\n".join(map("".join, own)).encode())
    waited = dict.fromkeys(rest for key, _, rest in records if key == "?" and rest != run)
    found = {key: json.loads(rest) for key, _, rest in records if key not in ("?", run)}
    # shortcut: a reply written just as the hook stopped waiting is lost and reads
    # as INTERRUPTED; this sweep has already rechecked from the saved cursor.
    return [message for key in waited for message in found.get(key, [INTERRUPTED])]


def cursor_file(path):
    # Missing or unusable state costs a full scan, never a skipped scan.
    try:
        cursor = state_file(path)
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        file = os.fdopen(os.open(cursor, flags, 0o600), "r+b")
        info = os.fstat(file.fileno())
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1:
            return file
        file.close()
    except OSError:
        pass
    return nullcontext()


def cursor_offset(path, info):
    """The notification cursor of `path`, or 0 without a usable one."""
    try:
        with open(state_file(path), "rb") as file:
            previous, _, saved = file.read(128).partition(b" ")
    except OSError:
        return 0
    if previous == f"{info.st_dev}:{info.st_ino}".encode() and saved.isdigit() and int(saved) <= info.st_size:
        return int(saved) if aligned(path, int(saved)) else 0  # the offset the reader will use
    return 0


def aligned(path, offset):
    """A cursor is usable only right after a newline; the reader starts at 0 otherwise."""
    if not offset:
        return True
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        return os.pread(fd, 1, offset - 1) == b"\n"
    finally:
        os.close(fd)


def process_start(pid):
    """The start time of a process, read in UTC with the C locale so the text does
    not depend on the reader's timezone (#583); None if it cannot be read."""
    try:
        result = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=5,
                                env=dict(os.environ, LC_ALL="C", TZ="UTC"))
    except (OSError, subprocess.SubprocessError):
        return None
    return " ".join(result.stdout.decode(errors="replace").split()) or None


def register_live(path):
    """Record which process writes this transcript: the Claude CLI that runs this hook
    (#583), with its start time (empty if unreadable). A later session start leaves
    the file alone while that process runs. The record is written under the cursor
    lock that a sweep of this transcript holds (waiting at most REGISTER_WAIT s), by
    rename, so a sweep never reads half a record. If it cannot be written, the old
    record is removed so it is never taken for an ended session; returns a warning."""
    pid = os.getppid()
    record = state_file(path, ".live")
    with cursor_file(path) as checkpoint:
        if checkpoint:
            deadline = time.monotonic() + REGISTER_WAIT
            while True:
                try:
                    fcntl.flock(checkpoint, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        break  # the sweep re-reads the record right before it renames
                    time.sleep(0.05)
        try:
            temporary = record.with_name(f"{record.name}.{os.getpid()}")
            temporary.write_text(f"{pid} {process_start(pid) or ''}")
            os.replace(temporary, record)
        except OSError:
            try:
                record.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass  # the sweep treats a record it cannot rewrite as undecided
            return UNRECORDED
    return None


def owner_record(path):
    try:
        return state_file(path, ".live").read_text()
    except OSError:
        return None


START_FORMAT = "%a %b %d %H:%M:%S %Y"  # ps -o lstart= in the C locale


def parsed_start(text):
    """The start time as ps prints it, if the whole value parses; else None."""
    text = " ".join(text.split())
    try:
        time.strptime(text, START_FORMAT)
    except ValueError:
        return None
    return text


def liveness(record, path=None):
    """For a session-start record: "ended" only when its process is provably gone (the
    pid is dead, or alive with a different, fully parsed start time) and the record is
    one this hook could have rewritten; "running" when the process is alive with the
    same start time; "unknown" for anything else (no record, an empty or damaged one,
    a start time missing, unreadable or partial, a record this user cannot rewrite)."""
    if record is None:
        return "unknown"
    pid, _, started = record.partition(" ")
    if not pid.isdigit() or int(pid) <= 1:
        return "unknown"
    record_file = state_file(path, ".live") if path is not None else None
    if record_file is not None and not (os.access(record_file, os.W_OK)
                                        and os.access(record_file.parent, os.W_OK | os.X_OK)):
        # A resumed session may have failed to replace or remove it: either the record
        # or its folder cannot be written, whatever the reason (rev-706 r3 hole A).
        return "unknown"
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return "ended"
    except OSError:
        pass  # exists, owned by someone else
    recorded, now = parsed_start(started), process_start(int(pid))
    now = parsed_start(now) if now else None
    if recorded is None or now is None:
        return "unknown"
    return "running" if now == recorded else "ended"


def seen(path):
    """Whether this hook has seen the file: a session start, a cursor or a tail marker.
    Older files are never rescanned (owner decision, #583)."""
    return any(Path(file).exists() for file in (state_file(path, ".live"), state_file(path),
                                                tail_marker(path)))


def unswept_bytes(path, info):
    """Bytes some sweep still owes this file: after the notification cursor, after a
    tail marker (a damaged one means the whole file), or all of it while a late
    record waits to be reported."""
    pending = info.st_size - cursor_offset(path, info)
    try:
        with open(tail_marker(path), "r") as file:
            marked = marked_offset(file.read(), info)
        pending = max(pending, info.st_size - (marked if marked is not None else 0))
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        pending = info.st_size
    if state_file(path, ".late").exists():
        return info.st_size  # a late sweep's outcome is still to be reported
    return pending


def partial_tail(path, info):
    """The start of an unfinished last row, None when the file ends in a newline or
    its last row is complete JSON, or LONG_ROW when the last row is unterminated and
    longer than TAIL_READ (its start is unknown; this never reads a whole long row)."""
    if not info.st_size:
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if os.pread(fd, 1, info.st_size - 1) == b"\n":
            return None
        size = min(info.st_size, TAIL_READ)
        head = os.pread(fd, size, info.st_size - size)
        if b"\n" in head:
            start = info.st_size - size + head.rfind(b"\n") + 1
        elif size == info.st_size:
            start = 0
        else:
            return LONG_ROW
        if is_json(os.pread(fd, info.st_size - start, start)):
            return None
        return start
    finally:
        os.close(fd)


def owes_only_last_row(path, info, start):
    """True when `start` begins the unterminated last row and the sweep owes nothing
    before it: no late record, and the cursor and tail marker are both there."""
    if state_file(path, ".late").exists() or info.st_size - unswept_bytes(path, info) < start:
        return False
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if start and os.pread(fd, 1, start - 1) != b"\n":
            return False
        offset = start
        while offset < info.st_size:  # the sweep has just read this row too
            chunk = os.pread(fd, min(1 << 20, info.st_size - offset), offset)
            if not chunk or b"\n" in chunk:
                return False
            offset += len(chunk)
        return True
    finally:
        os.close(fd)


def note_long_row(path, info, start):
    try:
        state_file(path, ".long").write_text(f"{info.st_dev}:{info.st_ino}:{info.st_size} {start}")
    except OSError:
        pass  # swept again next time


def long_row_start(path, info):
    """The start of a long unfinished last row a clean sweep verified in this file
    state, or None."""
    if state_file(path, ".late").exists():
        return None
    try:
        mark, _, start = state_file(path, ".long").read_text().partition(" ")
    except OSError:
        return None
    return int(start) if mark == f"{info.st_dev}:{info.st_ino}:{info.st_size}" and start.isdigit() else None


def note_once(path, info, kind):
    """True once per file state, so a notice is not repeated at every start (#583)."""
    record = state_file(path, kind)
    mark = f"{info.st_dev}:{info.st_ino}:{info.st_size}"
    try:
        if record.read_text() == mark:
            return False
    except OSError:
        pass
    try:
        record.write_text(mark)
    except OSError:
        pass  # reported again next time
    return True


def earlier_transcripts(current):
    """Earlier session transcripts in the folder of this one (same configuration and
    project), never this one, newest first, within the file and byte limits (#583).

    Only files this hook has seen are considered, silently skipping the rest; a file
    whose session may still run is never rewritten (#609, #623). Returns the chosen
    (path, owner record) pairs, the number left over the limits, and the names to
    report once per file state, by reason."""
    folder = current.parent
    report = {"partial": [], "undecided": [], "linked": [], "unreadable": [], "oversize": []}
    if folder.parent.name != "projects":
        return [], 0, report

    def once(entry, info, kind):
        if note_once(entry.path, info, "." + kind):
            report[kind].append(entry.name)

    candidates = []
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name == current.name or not SESSION_FILE.fullmatch(entry.name):
                continue
            info = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not seen(entry.path):
                continue
            pending = unswept_bytes(entry.path, info)
            if not pending:
                continue
            record = owner_record(entry.path)
            state = liveness(record, entry.path)
            if state == "running":
                continue  # its own Stop and SessionEnd sweep it
            if state == "unknown":
                once(entry, info, "undecided")  # not rewritten, never silent
                continue
            if info.st_nlink != 1:
                once(entry, info, "linked")  # it is also another file, maybe another project's
                continue
            if pending > EARLIER_BYTES:
                once(entry, info, "oversize")  # never read past the budget in one start
                continue
            try:
                os.close(os.open(entry.path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK))
                tail = partial_tail(entry.path, info)  # reads at most TAIL_READ bytes
            except FileNotFoundError:
                continue
            except OSError:
                once(entry, info, "unreadable")  # and leave the slot to readable files
                continue
            if tail == LONG_ROW:
                start = long_row_start(entry.path, info)
                if start is not None and info.st_size - pending >= start:
                    continue  # only that row is owed, already reported: wait for a change
            elif tail is not None and info.st_size - pending >= tail:
                # Only a row the stopped session never finished is left: say so once
                # instead of taking a place on every start.
                once(entry, info, "partial")
                continue
            candidates.append((info.st_mtime_ns, pending, entry.path, record))
    candidates.sort(reverse=True)
    chosen, total = [], 0
    for _, pending, path, record in candidates:
        if len(chosen) == EARLIER_FILES:
            break
        if total + pending > EARLIER_BYTES:
            continue  # a smaller, older file may still fit
        chosen.append((path, record))
        total += pending
    return chosen, len(candidates) - len(chosen), report


REASONS = {
    "linked": "they have more than one link, so another file shares them",
    "unreadable": "they cannot be opened for reading and writing",
    "oversize": "each has more unchecked bytes than one session start may read",
}


def remove_stray_copies(folder):
    """A rewrite killed between copy and rename leaves its private copy behind. A
    writer holds a lock on its copy until the rename, so an unlocked copy is an
    orphan: remove it now. Returns the number removed."""
    removed = 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not (entry.name.startswith(".scrub-") and entry.name.endswith(".tmp")):
                    continue
                try:
                    fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                except OSError:
                    continue
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                        continue
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # held: a rewrite is running
                    if os.path.samestat(info, os.lstat(entry.path)):
                        os.unlink(entry.path)
                        removed += 1
                except OSError:
                    pass
                finally:
                    os.close(fd)
    except OSError:
        pass
    return removed


def sweep_earlier(current):
    strays = remove_stray_copies(current.parent)
    chosen, skipped, report = earlier_transcripts(current)
    messages = [STRAY.format(count=strays)] if strays else []
    for path, record in chosen:
        session = Path(path).name.removesuffix(".jsonl")
        # The detectors' writer checks the record again under the transcript lock,
        # right before it renames its rewritten copy over the file.
        os.environ.update(HARNESS_SWEEP_OWNER=str(state_file(path, ".live")), HARNESS_SWEEP_RECORD=record)
        try:
            skip = {}
            if found := sweep(path, session, owner=record, skip=skip) or []:
                messages += found
                # A match keeps the cursor for a confirming pass; run it now so this
                # file does not take a place under the limits again.
                messages += sweep(path, session, owner=record, skip=skip) or []
            if kind := skip.get("kind"):
                info = os.stat(path, follow_symlinks=False)
                if note_once(path, info, "." + kind):
                    report[kind].append(Path(path).name)  # on this start, not the next
            info = os.stat(path, follow_symlinks=False)
            tail, cursor = partial_tail(path, info), cursor_offset(path, info)
            if tail == LONG_ROW:
                # Its start is unknown: a clean sweep leaves the cursor there.
                stuck = not skip.get("kind") and owes_only_last_row(path, info, cursor)
                if stuck:
                    note_long_row(path, info, cursor)
            else:
                stuck = tail is not None and cursor >= tail
            if stuck and note_once(path, info, ".partial"):
                report["partial"].append(Path(path).name)  # reported on this start, not the next
        except FileNotFoundError:
            continue  # removed meanwhile
        except ERRORS:
            messages.append(FAILURE)  # never silent; the next session start retries
        finally:
            os.environ.pop("HARNESS_SWEEP_OWNER", None)
            os.environ.pop("HARNESS_SWEEP_RECORD", None)
    if skipped:
        messages.append(SKIPPED.format(count=skipped))
    if report["partial"]:
        messages.append(UNFINISHED.format(names=", ".join(sorted(report["partial"]))))
    if report["undecided"]:
        messages.append(UNDECIDED.format(names=", ".join(sorted(report["undecided"]))))
    for kind, why in REASONS.items():
        if report[kind]:
            messages.append(NOT_CHECKED.format(names=", ".join(sorted(report[kind])), why=why))
    return messages


def sweep(path, session, owner=None, skip=None):
    """Sweep one transcript. With `owner` (an earlier session's start record), stop
    unless that session is still provably gone and the file has one link, both
    checked again after the cursor lock is taken (#583); the reason goes to `skip`."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream, cursor_file(path) as checkpoint:
        if checkpoint:
            fcntl.flock(checkpoint, fcntl.LOCK_EX)
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            return
        if owner is not None:
            record = owner_record(path)
            if info.st_nlink != 1:
                if skip is not None:
                    skip["kind"] = "linked"
                return
            if record != owner or liveness(record, path) != "ended":
                if skip is not None and liveness(record, path) == "unknown":
                    skip["kind"] = "undecided"
                return  # resumed, or no longer provably ended: leave it
        identity = f"{info.st_dev}:{info.st_ino}".encode()
        offset = 0
        if checkpoint:
            previous, _, saved = checkpoint.read(128).partition(b" ")
            if previous == identity and saved.isdigit() and int(saved) <= info.st_size:
                offset = int(saved)
        earlier = late_messages(path, sys.argv[2]) if checkpoint else []
        if offset and os.pread(stream.fileno(), 1, offset - 1) != b"\n":
            offset = 0  # the budget at selection counted from 0 too
            if note_once(path, info, ".cursor"):
                earlier.append(RECHECKED)
        end, messages = scrub_notifications(stream, offset, path, session)
        if checkpoint and end != offset:
            checkpoint.seek(0)
            checkpoint.write(identity + b" " + str(end).encode())
            checkpoint.truncate()
    return earlier + messages


def detach(payload, wait=WAIT):
    """Run the sweep in its own session so a slow rewrite outlives the hook timeout.

    The CLI kills a hook at its timeout and may exit at SessionEnd. The sweep then
    keeps its locks and finishes; an interrupted sweep is redone by the next one.
    """
    run = secrets.token_hex(8)
    worker = subprocess.Popen([sys.executable, __file__, "--sweep", run], start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        reply = worker.communicate(json.dumps(payload).encode(), timeout=wait)[0]
    except subprocess.TimeoutExpired:
        note_late(str(Path(payload["transcript_path"])), f"? {run}".encode())  # reported by a later sweep
        return json.dumps({"systemMessage": BACKGROUND}).encode()
    # A sweep killed before it saved the cursor is redone by the next one.
    if worker.returncode:
        return json.dumps({"systemMessage": FAILURE}).encode()
    return b"" if reply == b"{}\n" else reply  # {} only proves the sweep replied


def main():
    chassis = os.environ.get("HARNESS_CHASSIS")
    if (chassis and chassis != "claude") or (not chassis and os.environ.get("PLUGIN_ROOT")):
        return
    payload = json.load(sys.stdin)
    event = payload.get("hook_event_name")
    session, path = payload.get("session_id"), payload.get("transcript_path")
    if not isinstance(session, str) or not session or not isinstance(path, str) or not path:
        return
    if event == "PostToolUse" and task_read(payload, session):
        # Preserve the real Read call ID for the shared deferred rewrite.
        sys.stdout.buffer.write(scrub(VALUE, payload))
    elif event in ("Stop", "SessionEnd", "SessionStart") and sys.argv[1:2] == ["--sweep"] and len(sys.argv) == 3:
        path = str(Path(path))  # Match the manifest writer's path spelling.
        if event == "SessionStart":
            messages = sweep_earlier(Path(path))
        else:
            messages = sweep(path, session) or []
        try:
            print(json.dumps({"systemMessage": "\n".join(messages)} if messages else {}), flush=True)
        except OSError:  # The hook stopped waiting: the next sweep reports this one.
            note_late(path, f"? {sys.argv[2]}\n{sys.argv[2]} {json.dumps(messages)}".encode())
    elif event in ("Stop", "SessionEnd"):
        sys.stdout.buffer.write(detach(payload))
    elif event == "SessionStart":
        warning = register_live(str(Path(path)))
        reply = detach(payload, START_WAIT)
        if warning:
            found = json.loads(reply).get("systemMessage") if reply.strip() else None
            reply = json.dumps({"systemMessage": "\n".join(filter(None, (warning, found)))}).encode()
        sys.stdout.buffer.write(reply)


if __name__ == "__main__":
    try:
        main()
    except FileNotFoundError:
        pass  # The session may end without a transcript.
    except ERRORS:
        print(json.dumps({"systemMessage": FAILURE}))
