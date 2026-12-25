#!/usr/bin/env python3
"""Show how each FORMATION-NUDGE landed in one Claude Code transcript (gh #809).

Usage: python3 -I nudge_shapes_809.py <transcript.jsonl> [since-iso] [until-iso]

Prints one line per transcript record that carries a nudge: timestamp, record
type, attachment kind and the nudge seq numbers. It never prints message text.
A nudge pasted into an idle pane is a record of type "user"; one pasted while a
turn is running becomes an "attachment" of kind "queued_command" that Claude
Code folds into that turn instead of starting a new one.
"""
import json
import re
import sys

NUDGE = re.compile(r"FORMATION-NUDGE from=[A-Za-z0-9._-]+ seq=(\d+)")


def main() -> None:
    path = sys.argv[1]
    since = sys.argv[2] if len(sys.argv) > 2 else ""
    until = sys.argv[3] if len(sys.argv) > 3 else "~"
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            seqs = sorted(set(NUDGE.findall(line)), key=int)
            if not seqs:
                continue
            stamp = row.get("timestamp")
            # Records without a timestamp (last-prompt, request blobs) repeat older ones.
            if not isinstance(stamp, str) or not since <= stamp <= until:
                continue
            attachment = row.get("attachment")
            kind = attachment.get("type") if isinstance(attachment, dict) else "-"
            print(stamp, row.get("type", "-"), kind, ",".join(seqs))


if __name__ == "__main__":
    main()
