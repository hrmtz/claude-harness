#!/usr/bin/env python3
"""Reject `... | grep -q` in hooks that run under `set -o pipefail` (#661).

grep -q exits at its first match. When the producer still has output to write
(more than a pipe buffer), it gets SIGPIPE; under pipefail the pipeline then fails
and `if ... | grep -q` reads a match as "no match". Use a here-string instead:
`grep -q PATTERN <<<"$x"`.

Checked: every *.sh under plugins/*/hooks that turns pipefail on, and lib.sh
(sourced by such hooks, so its functions run under their pipefail). Comment lines
are ignored. Exit 1 and list file:line for every hit, 0 when clean.

Usage: check_pipefail_grep_q.py [PATH ...]   (default: plugins/*/hooks under the repo)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPEFAIL = re.compile(r"^\s*set\s+(-[A-Za-z]*o\s+pipefail|-o\s+pipefail)\b|^\s*set\s+-[A-Za-z]+\s+-o\s+pipefail")
# A single `|` (not `||`) into grep with -q / --quiet.
PIPE_GREP_Q = re.compile(r"(?<!\|)\|(?!\|)\s*grep\b[^|;&\n]*?(\s-[A-Za-z]*q[A-Za-z]*\b|\s--quiet\b)")


def files(paths: list[str]) -> list[Path]:
    if not paths:
        return sorted(ROOT.glob("plugins/*/hooks/**/*.sh"))
    out = []
    for p in map(Path, paths):
        out += sorted(p.rglob("*.sh")) if p.is_dir() else [p]
    return out


def hits(path: Path) -> list[int]:
    lines = path.read_text(errors="replace").splitlines()
    if path.name != "lib.sh" and not any(PIPEFAIL.search(l) for l in lines):
        return []
    return [i + 1 for i, l in enumerate(lines)
            if not l.lstrip().startswith("#") and PIPE_GREP_Q.search(l)]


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
