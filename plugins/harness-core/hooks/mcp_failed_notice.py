#!/usr/bin/env python3
"""Report the last recorded Claude MCP dial failure, without starting a server."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time

MAX_LOG_BYTES = 1024 * 1024
MAX_INPUT_BYTES = 8 * 1024 * 1024
SCAN_SECONDS = 0.15
NEXT_INCOMPLETE = {b"": b"1\n", b"1\n": b"2\n", b"2\n": b"closed\n"}


def last_dial(directory, session):
    """An empty string means no attempt was found. None means the scan was incomplete."""
    # Claude names each file with its UTC start time. A successful retry logs
    # dial_start but no success event, so never search past a newer attempt.
    with os.scandir(directory) as files:
        newest = sorted((f.path for f in files if f.name.endswith(".jsonl")), reverse=True)
    for path in newest:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_LOG_BYTES:
                return None
            data = stream.read(MAX_LOG_BYTES + 1)
        if len(data) != info.st_size or not data.endswith(b"\n"):
            return None
        latest = None
        for line in data.splitlines():
            row = json.loads(line)
            if not isinstance(row, dict):
                return None
            # server_stderr and plain error rows can occur during any attempt.
            event = row.get("event")
            if not isinstance(event, str) or not event.startswith("dial_"):
                continue
            if row["sessionId"] != session:
                continue
            if event not in ("dial_start", "dial_failed"):
                return None
            latest = event
        if latest:
            return latest
    return ""


def failed_servers(project, session):
    """Return safe names and scan completeness. No matching dial means unknown."""
    cache = Path.home() / ("Library/Caches" if sys.platform == "darwin" else ".cache")
    root = cache / "claude-cli-nodejs" / project
    try:
        if not stat.S_ISDIR(root.lstat().st_mode):
            return None, False
    except FileNotFoundError:
        return None, True
    failures = []
    seen = False
    complete = True
    with os.scandir(root) as entries:
        for entry in entries:
            match = re.fullmatch(r"mcp-logs-([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})", entry.name)
            if not match or not entry.is_dir(follow_symlinks=False):
                continue
            try:
                event = last_dial(entry.path, session)
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                event = None
            if event is None:
                complete = False
            elif event:
                seen = True
                if event == "dial_failed":
                    failures.append(match[1])
    return (failures if seen else None), complete


def connection_notices(project, session):
    from mcp_fallbacks import FALLBACKS

    failures, complete = failed_servers(project, session)
    notices = []
    for name in failures or ():
        line = (f"MCP `{name}` failed to connect earlier in this session. "
                "Tell the owner once to check `/mcp` at this pane and reconnect if needed.")
        if name in FALLBACKS:
            line += f" If unavailable, use `{FALLBACKS[name]}`."
        notices.append(line)
    return notices, complete


def main():
    from hook_compat import host

    data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        return
    payload = json.loads(data)
    if host(payload) != "claude":
        return
    event = payload["hook_event_name"]
    prompt = event == "UserPromptSubmit"
    if not prompt and not (event == "SessionStart" and payload.get("source") in ("compact", "resume")):
        return
    session = payload["session_id"]
    project = Path(payload["transcript_path"]).parent.name
    if not isinstance(session, str) or not session or not re.fullmatch(r"[A-Za-z0-9_-]+", project):
        return

    state = Path.home() / ".claude/state"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = state / ("mcp-first-" + hashlib.sha256(session.encode()).hexdigest())
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(marker, flags, 0o600), "r+b", buffering=0) as out:
        fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(out.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return
        previous = out.read(10)
        if prompt and previous not in NEXT_INCOMPLETE:
            return
        # Recording a retry changes mtime. A counter means the ten minutes already elapsed.
        final = prompt and (bool(previous) or time.time() - info.st_mtime >= 600)
        notices, complete = [], False
        try:
            notices, complete = connection_notices(project, session)
        finally:
            # SIGALRM exits through here with an incomplete scan and no partial notice.
            signal.setitimer(signal.ITIMER_REAL, 0)
            out.seek(0)
            if notices and previous in NEXT_INCOMPLETE:
                out.write(b"notified\n")
            elif final:
                out.write(b"closed\n" if complete else NEXT_INCOMPLETE[previous])
    if notices:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": event, "additionalContext": "\n".join(sorted(notices))}}))


if __name__ == "__main__":
    signal.signal(signal.SIGALRM, lambda *_: sys.exit(0))
    signal.setitimer(signal.ITIMER_REAL, SCAN_SECONDS)
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, RecursionError, ImportError):
        pass  # The cache is optional and a notice must never block the prompt.
