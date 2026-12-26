#!/usr/bin/env python3
"""A fake Claude Code editor that is slow to draw a paste (#818).

Usage: fake_slow_paste_tui.py <submitted-log> <paste-delay-seconds> [ignored-enters]

Draws the empty editor. A bracketed paste is held out of sight for the delay,
with a screen that is neither the editor nor a dialog, then shown as a draft.
Enter submits a visible draft once and appends one line to the log; Enter with
no visible draft does nothing. With ignored-enters N, a start-up notice is shown
and the first N Enters on a visible draft are dropped, as Claude Code v2.1.352
did under its /letter notice (#920).
"""
import os
import select
import sys
import termios
import time
import tty

LOG, DELAY = sys.argv[1], float(sys.argv[2])
IGNORE = int(sys.argv[3]) if len(sys.argv) > 3 else 0
TOP = "You've got mail \u00b7 /letter to open" if IGNORE else "fake claude"
RULE = "\u2500" * 40
START, END = b"\x1b[200~", b"\x1b[201~"


def draw(*lines):
    sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(lines) + "\r\n")
    sys.stdout.flush()


def editor(text=""):
    draw(TOP, "", RULE, "\u276f\u00a0" + text, RULE)


fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
sys.stdout.write("\x1b[?2004h")
editor()
buf, draft, shown_at = b"", None, None
try:
    while True:
        ready, _, _ = select.select([fd], [], [], 0.05)
        if shown_at is not None and time.monotonic() >= shown_at:
            editor("[Pasted text #1 +2 lines]")
            shown_at = None
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        buf += chunk
        while buf:
            if buf.startswith(START):
                end = buf.find(END)
                if end < 0:
                    break
                draft = buf[len(START):end]
                buf = buf[end + len(END):]
                if DELAY > 0:
                    draw("fake claude", "", "  Receiving paste\u2026")
                    shown_at = time.monotonic() + DELAY
                else:
                    editor("[Pasted text #1 +2 lines]")
            elif buf[:1] == b"\r":
                buf = buf[1:]
                if draft is not None and shown_at is None and IGNORE > 0:
                    IGNORE -= 1
                elif draft is not None and shown_at is None:
                    with open(LOG, "a") as log:
                        log.write("submitted %d bytes\n" % len(draft))
                    draft = None
                    draw("fake claude", "\u276f Formation bootstrap.", "", "\u25cf working", RULE, "\u276f\u00a0", RULE)
            elif START.startswith(buf):
                break
            else:
                buf = buf[1:]
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
