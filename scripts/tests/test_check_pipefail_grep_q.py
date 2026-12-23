#!/usr/bin/env python3
"""Controls for scripts/check_pipefail_grep_q.py (#661)."""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "check_pipefail_grep_q.py"
IDIOM = 'if echo "$x" | grep -qE "pat"; then exit 2; fi\n'


def run(*paths: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(CHECK), *paths], capture_output=True, text=True)


def fixture(tmp: str, name: str, body: str) -> str:
    path = Path(tmp) / name
    path.write_text(body)
    return str(path)


def test_positive_idiom_under_pipefail_fails() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for setline in ("set -o pipefail\n", "set -uo pipefail\n", "set -euo pipefail\n"):
            p = run(fixture(tmp, "hook.sh", "#!/bin/bash\n" + setline + IDIOM))
            assert p.returncode == 1 and "hook.sh:3" in p.stdout, (setline, p.stdout)
        p = run(fixture(tmp, "chain.sh", "set -o pipefail\nprintf '%s\\n' \"$x\" | head -5 | grep -Eq '^#!'\n"))
        assert p.returncode == 1, p.stdout
        p = run(fixture(tmp, "quiet.sh", "set -o pipefail\necho \"$x\" | grep --quiet pat\n"))
        assert p.returncode == 1, p.stdout


PF = "set -o pipefail\n"
# Spellings the first checker missed (#664 r1 item 6): name -> (body, line of the -q).
MISSED = {
    "pipe_newline": (PF + 'echo "$x" |\n  grep -q pat\n', 3),
    "backslash": (PF + 'echo "$x" \\\n  | grep -q pat\n', 3),
    "option_newline": (PF + 'echo "$x" | grep -E \\\n  -q pat\n', 3),
    "heredoc_then_grep": (PF + "cat <<EOF |\nbody line\nEOF\ngrep -q pat\n", 5),
    "env_assignment": (PF + 'echo "$x" | LC_ALL=C grep -q pat\n', 2),
    "command_builtin": (PF + 'echo "$x" | command grep -q pat\n', 2),
    "absolute_path": (PF + 'echo "$x" | /usr/bin/grep -q pat\n', 2),
    "split_set_options": ('set -e -u -o pipefail\necho "$x" | grep -q pat\n', 2),
    "set_after_command": ('cd /tmp; set -o pipefail\necho "$x" | grep -q pat\n', 2),
    "dollar_paren_in_quotes": (PF + 'y="$(echo "$x" | grep -q pat && echo hit)"\n', 2),
    # #664 r2: a literal here-string was read as a heredoc and hid the next line.
    "after_literal_herestring_sq": (PF + "grep -q a <<< 'text'\necho \"$x\" | grep -q pat\n", 3),
    "after_literal_herestring_dq": (PF + 'grep -q a <<< "text"\necho "$x" | grep -q pat\n', 3),
    "after_bare_herestring": (PF + "grep -q a <<<text\necho \"$x\" | grep -q pat\n", 3),
}


def test_missed_spellings_are_caught() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for name, (body, line) in MISSED.items():
            path = fixture(tmp, f"{name}.sh", body)
            assert subprocess.run(["bash", "-n", path]).returncode == 0, name  # real shell
            p = run(path)
            assert p.returncode == 1 and f"{name}.sh:{line}:" in p.stdout, (name, p.stdout)


def test_strings_comments_and_heredoc_bodies_are_not_code() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in {
            "single_quoted": PF + "echo 'a | grep -q b'\n",
            "double_quoted": PF + 'msg="use: cmd | grep -q pat"\n',
            "trailing_comment": PF + "x=1  # was: echo | grep -q pat\n",
            "heredoc_body": PF + "cat <<'EOF'\necho \"$x\" | grep -q pat\nEOF\n",
            "multiline_quote": PF + "jq -r '\n  .a |\n  grep -q' f\n",
            "literal_herestrings": PF + "grep -q a <<< 'text'\ngrep -q b <<< \"t\"\ngrep -q c <<<text\n",
        }.items():
            p = run(fixture(tmp, f"{name}.sh", body))
            assert p.returncode == 0, (name, p.stdout)


def test_lib_sh_is_checked_without_its_own_pipefail() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = run(fixture(tmp, "lib.sh", "f() { printf '%s' \"$1\" | grep -qE '^-'; }\n"))
        assert p.returncode == 1, p.stdout


def test_negative_controls_pass() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        assert run(fixture(tmp, "nopf.sh", "#!/bin/bash\n" + IDIOM)).returncode == 0
        here = "set -o pipefail\nif grep -qE \"pat\" <<<\"$x\"; then exit 2; fi\n"
        assert run(fixture(tmp, "here.sh", here)).returncode == 0
        comment = "set -o pipefail\n# was: echo \"$x\" | grep -q pat\n"
        assert run(fixture(tmp, "comment.sh", comment)).returncode == 0
        nonq = "set -o pipefail\nm=$(echo \"$x\" | grep -E pat)\n"
        assert run(fixture(tmp, "nonq.sh", nonq)).returncode == 0
        orlist = "set -o pipefail\nif grep -q a <<<\"$x\" || grep -qi b <<<\"$x\"; then :; fi\n"
        assert run(fixture(tmp, "or.sh", orlist)).returncode == 0


def test_repository_hooks_are_clean() -> None:
    p = run()
    assert p.returncode == 0, p.stdout


if __name__ == "__main__":
    tests = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in tests:
        f()
    print(f"ok {len(tests)}/{len(tests)}")
