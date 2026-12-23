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
import stat
import subprocess
import sys

from credential_value_scrub import is_json

HERE = Path(__file__).resolve().parent
VALUE = "credential_value_scrub.sh"
HASH = "credential_scrub.sh"
FAILURE = "Task output credential scan failed. Check the transcript."
BACKGROUND = "Task output credential scan is still running in the background."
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


def notification_parts(row):
    # A Read result or a discussion of the markup is not a delivered event.
    if not isinstance(row, dict):
        return
    kind = row.get("type")
    if kind == "queue-operation":
        yield row.get("content")
    elif kind == "attachment" and isinstance(row.get("attachment"), dict):
        yield row["attachment"].get("prompt")
    elif isinstance(row.get("message"), dict):
        content = row["message"].get("content")
        if kind == "user":
            yield content
        elif kind == "api-request-blob" and isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    yield part.get("text")


def notifications(stream, offset):
    """A queued message can land as a user turn or as an in-turn attachment."""
    stream.seek(offset)
    texts = {}
    for line in stream:
        if not line.endswith(b"\n") and not is_json(line):
            # Keep the partial row pending without postponing complete events.
            return "\n".join(texts), stream.tell() - len(line)
        if b"task-notification" not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        for text in notification_parts(row):
            if not isinstance(text, str):
                continue
            start = text.find("<task-notification>")
            if start < 0 or (start and not text.startswith("<system-reminder>")):
                continue
            if "<event>" in text[start:]:
                texts[text[start:].removesuffix("</system-reminder>").strip()] = None
    return "\n".join(texts), stream.tell()


def scrub(script, payload, *, sweep=False):
    env = dict(os.environ, HARNESS_NOTIFICATION_SWEEP=payload["transcript_path"]) if sweep else None
    return subprocess.run(["bash", HERE / script], input=json.dumps(payload).encode(),
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout


def scrub_notifications(stream, offset, path, session):
    text, end = notifications(stream, offset)
    messages = []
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
            text, _ = notifications(stream, offset)
    return (offset if retry else end), messages


def cursor_file(path):
    # Missing or unusable state costs a full scan, never a skipped scan.
    try:
        state = Path.home() / ".claude/state/credential_scrub/notifications"
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        cursor = state / hashlib.sha256(os.fsencode(path)).hexdigest()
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
        end, messages = scrub_notifications(stream, offset, path, session)
        if checkpoint and end != offset:
            checkpoint.seek(0)
            checkpoint.write(identity + b" " + str(end).encode())
            checkpoint.truncate()
    return messages


def detach(payload):
    """Run the sweep in its own session so a slow rewrite outlives the hook timeout.

    The CLI kills a hook at its timeout and may exit at SessionEnd. The sweep then
    keeps its locks and finishes; an interrupted sweep is redone by the next one.
    """
    worker = subprocess.Popen([sys.executable, __file__, "--sweep"], start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        return worker.communicate(json.dumps(payload).encode(), timeout=WAIT)[0]
    except subprocess.TimeoutExpired:
        return json.dumps({"systemMessage": BACKGROUND}).encode()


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
    elif event in ("Stop", "SessionEnd") and sys.argv[1:] == ["--sweep"]:
        if messages := sweep(str(Path(path)), session):  # Match the manifest writer's path spelling.
            try:
                print(json.dumps({"systemMessage": "\n".join(messages)}), flush=True)
            except OSError:
                pass  # The hook already returned.
    elif event in ("Stop", "SessionEnd"):
        sys.stdout.buffer.write(detach(payload))


if __name__ == "__main__":
    try:
        main()
    except FileNotFoundError:
        pass  # The session may end without a transcript.
    except ERRORS:
        print(json.dumps({"systemMessage": FAILURE}))
