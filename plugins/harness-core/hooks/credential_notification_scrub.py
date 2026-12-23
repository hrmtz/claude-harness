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
import subprocess
import sys

from credential_value_scrub import is_json, nodes, notification_texts

HERE = Path(__file__).resolve().parent
VALUE = "credential_value_scrub.sh"
HASH = "credential_scrub.sh"
FAILURE = "Task output credential scan failed. Check the transcript."
BACKGROUND = "Task output credential scan is still running in the background."
INTERRUPTED = "An earlier background task output credential scan stopped early. This scan rechecked it."
RECHECKED = "Task output credential recheck state was unreadable. This scan rechecked the whole transcript."
WAIT = 30  # under the 40-second Stop/SessionEnd hook timeout (#593)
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


def notifications(stream, offset):
    """A queued message can land as a user turn or as an in-turn attachment."""
    stream.seek(offset)
    texts = {}
    for line in stream:
        if not line.endswith(b"\n") and not is_json(line):
            # Keep the partial row pending without postponing complete events.
            return "\n".join(texts), stream.tell() - len(line)
        for text in notification_texts(line):
            texts[text] = None
    return "\n".join(texts), stream.tell()


def scrub(script, payload, *, sweep=False):
    env = dict(os.environ, HARNESS_NOTIFICATION_SWEEP=payload["transcript_path"]) if sweep else None
    return subprocess.run(["bash", HERE / script], input=json.dumps(payload).encode(),
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout


def unchecked_tail(stream, path):
    """The text of the rows a rewrite left unchecked, their markers (tail_marker) and
    the offset of the first row not read: a partial row is left for a later sweep."""
    try:
        cursor = state_file(path)
        markers = list(cursor.parent.glob(cursor.name + ".*.tail"))
        offsets = [marker.read_text() for marker in markers]
    except OSError:
        markers, offsets = [], [""]  # Unreadable state: recheck every row.
    if not offsets:
        return "", [], 0, False
    broken = not all(offset.isdigit() for offset in offsets)
    start = 0 if broken else min(map(int, offsets))
    if start > os.fstat(stream.fileno()).st_size:
        start = 0  # The transcript was replaced.
    while start:  # Start at the row that holds the offset.
        size = min(start, 1 << 20)
        head = os.pread(stream.fileno(), size, start - size)
        if b"\n" in head:
            start -= size - head.rfind(b"\n") - 1
            break
        start -= size
    stream.seek(start)
    texts = []
    for line in stream:
        if not line.endswith(b"\n") and not is_json(line):
            break  # The cursor revisits a partial row.
        start += len(line)
        try:
            texts += [node for node in nodes(json.loads(line)) if isinstance(node, str)]
        except ValueError:
            texts.append(line.decode(errors="replace"))  # still check a malformed row
    return "\n".join(texts), markers, start, broken


def scrub_notifications(stream, offset, path, session):
    tail, markers, checked, broken = unchecked_tail(stream, path)
    text, end = notifications(stream, offset)
    text = "\n".join(filter(None, (text, tail)))
    messages = [RECHECKED] if broken else []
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
    if not retry:
        for marker in markers:
            try:
                os.kill(int(marker.name.split(".")[1]), 0)
            except ProcessLookupError:
                # Its rewrite died. This sweep rechecked the rows up to `checked`.
                if checked < os.fstat(stream.fileno()).st_size:
                    flags = os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW
                    with os.fdopen(os.open(marker, flags), "w") as file:
                        file.write(str(checked))
                else:
                    marker.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass  # Its rewrite is still running and removes it.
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


def sweep(path, session):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream, cursor_file(path) as checkpoint:
        if checkpoint:
            fcntl.flock(checkpoint, fcntl.LOCK_EX)
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            return
        identity = f"{info.st_dev}:{info.st_ino}".encode()
        offset = 0
        if checkpoint:
            previous, _, saved = checkpoint.read(128).partition(b" ")
            if previous == identity and saved.isdigit() and int(saved) <= info.st_size:
                offset = int(saved)
        if offset and os.pread(stream.fileno(), 1, offset - 1) != b"\n":
            offset = 0
        earlier = late_messages(path, sys.argv[2]) if checkpoint else []
        end, messages = scrub_notifications(stream, offset, path, session)
        if checkpoint and end != offset:
            checkpoint.seek(0)
            checkpoint.write(identity + b" " + str(end).encode())
            checkpoint.truncate()
    return earlier + messages


def detach(payload):
    """Run the sweep in its own session so a slow rewrite outlives the hook timeout.

    The CLI kills a hook at its timeout and may exit at SessionEnd. The sweep then
    keeps its locks and finishes; an interrupted sweep is redone by the next one.
    """
    run = secrets.token_hex(8)
    worker = subprocess.Popen([sys.executable, __file__, "--sweep", run], start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        reply = worker.communicate(json.dumps(payload).encode(), timeout=WAIT)[0]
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
    elif event in ("Stop", "SessionEnd") and sys.argv[1:2] == ["--sweep"] and len(sys.argv) == 3:
        path = str(Path(path))  # Match the manifest writer's path spelling.
        messages = sweep(path, session) or []
        try:
            print(json.dumps({"systemMessage": "\n".join(messages)} if messages else {}), flush=True)
        except OSError:  # The hook stopped waiting: the next sweep reports this one.
            note_late(path, f"? {sys.argv[2]}\n{sys.argv[2]} {json.dumps(messages)}".encode())
    elif event in ("Stop", "SessionEnd"):
        sys.stdout.buffer.write(detach(payload))


if __name__ == "__main__":
    try:
        main()
    except FileNotFoundError:
        pass  # The session may end without a transcript.
    except ERRORS:
        print(json.dumps({"systemMessage": FAILURE}))
