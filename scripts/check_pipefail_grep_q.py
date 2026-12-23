#!/usr/bin/env python3
"""Reject `... | grep -q` in hooks that run under `set -o pipefail` (#661).

grep -q exits at its first match. When the producer still has output to write
(more than a pipe buffer), it gets SIGPIPE; under pipefail the pipeline then fails
and `if ... | grep -q` reads a match as "no match". Use a here-string instead:
`grep -q PATTERN <<<"$x"`.

Checked: every *.sh under plugins/*/hooks that turns pipefail on, and lib.sh
(sourced by such hooks, so its functions run under their pipefail). Exit 1 and
list file:line for every hit, 0 when clean.

The text is normalised before matching (#664): comments and quoted strings are
blanked, heredoc bodies dropped, and a line ending in `\\` or `|` is joined to the
next, so a pipe or an option on the following physical line is still seen. A grep
behind env assignments, `command`, `env` or a path (/usr/bin/grep) counts too.
This is a lint, not a shell parser: unusual quoting can still hide a hit.

Usage: check_pipefail_grep_q.py [PATH ...]   (default: plugins/*/hooks under the repo)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# `set` (or `shopt -o`) anywhere in a command naming pipefail: set -euo pipefail,
# set -e -u -o pipefail, `cd x; set -o pipefail`.
PIPEFAIL = re.compile(r"(?:^|[;&|({]|\bthen|\bdo|\belse)\s*(?:set|shopt)\b[^;&|\n]*\bpipefail\b")
GREP = (r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"          # LC_ALL=C ...
        r"(?:(?:command|env|builtin)\s+(?:-\S+\s+)*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*)?"
        r"(?:\S*/)?[ef]?grep\b")
# A single `|` (not `||`) into grep with -q / --quiet among its options.
PIPE_GREP_Q = re.compile(r"(?<!\|)\|(?!\|)\s*" + GREP +
                         r"[^|;&\n]*?(\s-[A-Za-z]*q[A-Za-z]*\b|\s--quiet\b)")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def normalise(text: str) -> list[str]:
    """Physical lines (same count as the input) with comments removed, quoted
    text blanked and heredoc bodies emptied. A double-quoted string that holds
    a command substitution is kept, since its pipes are real code."""
    out: list[str] = []
    pending: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            out.append("\n")
            i += 1
            for tag in pending:  # heredoc bodies: data, not commands
                while i < n:
                    j = text.find("\n", i)
                    j = n if j < 0 else j
                    line, i = text[i:j], j + 1
                    out.append("\n" if j < n else "")
                    if line.strip() == tag:
                        break
            pending = []
            continue
        if c == "\\" and i + 1 < n:
            out.append("\\\n" if text[i + 1] == "\n" else "  ")
            i += 2
            continue
        if c == "'":
            j = text.find("'", i + 1)
            j = n if j < 0 else j
            out.append("''" + "\n" * text.count("\n", i, j))
            i = j + 1
            continue
        if c == '"':
            j, depth = i + 1, 0
            while j < n and (text[j] != '"' or depth):
                if text.startswith("$(", j):
                    depth += 1
                elif text[j] == ")" and depth:
                    depth -= 1
                elif text[j] == "\\":
                    j += 1
                j += 1
            body = text[i + 1:j]
            out.append('"' + (body if "$(" in body else "\n" * body.count("\n")) + '"')
            i = j + 1
            continue
        if c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("<<<", i):  # a here-string, never a heredoc (its word is quoted text)
            out.append("<<<")
            i += 3
            continue
        m = HEREDOC.match(text, i)
        if m:
            pending.append(m.group(2))
            out.append(m.group(0))
            i = m.end()
            continue
        out.append(c)
        i += 1
    return "".join(out).split("\n")


def logical_lines(text: str) -> list[tuple[str, list[tuple[int, int]]]]:
    """(logical line, [(offset in it, physical line number)]): a line ending in
    a backslash or in a single `|` continues on the next one."""
    out: list[tuple[str, list[tuple[int, int]]]] = []
    cur, starts = "", []
    for num, line in enumerate(normalise(text), 1):
        if not cur.strip():
            cur, starts = "", []
        cont = line.endswith("\\")
        cur += " "
        starts.append((len(cur), num))
        cur += line[:-1] if cont else line
        tail = cur.rstrip()
        if cont or (tail.endswith("|") and not tail.endswith("||")):
            continue
        out.append((cur, starts))
        cur = ""
    if cur.strip():
        out.append((cur, starts))
    return out


def hits(path: Path) -> list[int]:
    """Physical line of the -q/--quiet option of every pipe into grep -q."""
    logical = logical_lines(path.read_text(errors="replace"))
    if path.name != "lib.sh" and not any(PIPEFAIL.search(l) for l, _ in logical):
        return []
    return sorted({max(n for off, n in starts if off <= m.start(1))
            for l, starts in logical for m in PIPE_GREP_Q.finditer(l)})


def files(paths: list[str]) -> list[Path]:
    if not paths:
        return sorted(ROOT.glob("plugins/*/hooks/**/*.sh"))
    out = []
    for p in map(Path, paths):
        out += sorted(p.rglob("*.sh")) if p.is_dir() else [p]
    return out


def main(argv: list[str]) -> int:
    bad = [(p, n) for p in files(argv) for n in hits(p)]
    for p, n in bad:
        try:
            shown = p.resolve().relative_to(ROOT)
        except ValueError:
            shown = p
        print(f"{shown}:{n}: pipe into grep -q under pipefail; use grep -q PATTERN <<<\"$x\" (#661)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
