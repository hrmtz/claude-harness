#!/usr/bin/env python3
"""Report the last recorded Claude MCP dial failure, without starting a server."""
import hashlib
import heapq
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys

MAX_LOG_BYTES = 1024 * 1024
MAX_INPUT_BYTES = 8 * 1024 * 1024


def last_dial_failed(directory, session):
    # Claude names each file with its UTC start time. A successful retry logs
    # dial_start but no success event, so never search past a newer attempt.
    with os.scandir(directory) as files:
        # shortcut: read 16 recent files, increase if older sessions often fall outside this window.
        newest = heapq.nlargest(16, (f.path for f in files if f.name.endswith(".jsonl")))
    for path in newest:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_LOG_BYTES:
                return False
            data = stream.read(MAX_LOG_BYTES + 1)
        if len(data) != info.st_size or not data.endswith(b"\n"):
            return False
        matched = False
        latest = None
        for line in data.splitlines():
            row = json.loads(line)
            if row["sessionId"] != session:
                continue
            matched = True
            if "event" in row:
                latest = row["event"]
                if latest not in ("dial_start", "dial_failed"):
                    return False
        if matched:
            return latest == "dial_failed"
    return False


def main():
    from hook_compat import host
    from mcp_fallbacks import FALLBACKS

    data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        return
    payload = json.loads(data)
    if host(payload) != "claude":
        return
    event = payload["hook_event_name"]
    session = payload["session_id"]
    project = Path(payload["transcript_path"]).parent.name
    if not isinstance(session, str) or not session or not re.fullmatch(r"[A-Za-z0-9_-]+", project):
        return
    home = Path.home()
    if event == "UserPromptSubmit":
        state = home / ".claude/state"
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        marker = state / ("mcp-first-" + hashlib.sha256(session.encode()).hexdigest())
        # Exclusive creation admits just one prompt, even when two arrive together.
        marker.touch(mode=0o600, exist_ok=False)
    elif event != "SessionStart" or payload.get("source") not in ("compact", "resume"):
        return

    cache = home / ("Library/Caches" if sys.platform == "darwin" else ".cache")
    root = cache / "claude-cli-nodejs" / project
    if root.is_symlink():
        return
    notices = []
    with os.scandir(root) as entries:
        for entry in entries:
            match = re.fullmatch(r"mcp-logs-([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})", entry.name)
            if not match or not entry.is_dir(follow_symlinks=False):
                continue
            try:
                if not last_dial_failed(entry.path, session):
                    continue
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                continue
            name = match[1]
            line = (f"MCP `{name}` failed to connect earlier in this session. "
                    "Tell the owner once to check `/mcp` at this pane and reconnect if needed.")
            if name in FALLBACKS:
                line += f" If unavailable, use `{FALLBACKS[name]}`."
            notices.append(line)
    if notices:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": event, "additionalContext": "\n".join(sorted(notices))}}))


if __name__ == "__main__":
    signal.signal(signal.SIGALRM, lambda *_: sys.exit(0))
    signal.setitimer(signal.ITIMER_REAL, 0.15)
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, RecursionError, ImportError):
        pass  # The cache is optional and a notice must never block the prompt.
