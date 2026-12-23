#!/usr/bin/env python3
"""Large Write/Edit inputs must still be checked by the file-write lint guards (#661).

Under `set -o pipefail`, `echo "$x" | grep -q PATTERN` turned a match into "no match"
once the content was larger than the pipe buffer: grep -q exits at the first match,
echo gets SIGPIPE, the pipeline fails and the guard allowed. check_zsh_reserved_vars
also cut its input at 128 KiB and allowed whatever the cut JSON could not show.

Synthetic inputs only. For each guard and size: an early match (the defect on the
first line, filler after it) must be blocked (exit 2), a late match too, and benign
content of the same size must pass. In-scope input over the guard's read cap is
blocked as too large to check; out-of-scope input over the cap passes.

    python3 test_pipefail_sigpipe_guards.py --report   # table of decisions and times, no asserts
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
SIZES = [1024, 45 * 1024, 64 * 1024, 128 * 1024]
CAP = 262144
# The defect lines are assembled so that this file does not trip the live guards.
ZSH_BAD = "sta" + "tus=1\n"
PY_BAD = "cur.execute(" + '"SET x = %' + 's", (n,))\n'
CASES = {
    "check_zsh_reserved_vars.sh": ("/tmp/t661/script.zsh", ZSH_BAD, "exit_code=1\n"),
    "check_psycopg_placeholders.sh": ("/tmp/t661/job.py", PY_BAD, "print(1)\n"),
}


def content(bad: str, filler: str, size: int, where: str) -> str:
    body = filler * max(1, (size - len(bad)) // len(filler))
    return {"early": bad + body, "late": body + bad, "benign": body}[where]


def run(hook: str, tool: str, file_path: str, text: str) -> tuple[str, float]:
    key = "content" if tool == "Write" else "new_string"
    tool_input = {"file_path": file_path, key: text}
    if tool == "Edit":
        tool_input["old_string"] = "x"
    payload = {"session_id": "t661", "hook_event_name": "PreToolUse", "tool_name": tool,
               "tool_input": tool_input, "cwd": "/tmp"}
    with tempfile.TemporaryDirectory() as home:
        env = {"HOME": home, "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8"}
        t0 = time.monotonic()
        p = subprocess.run(["bash", str(HOOKS / hook)], input=json.dumps(payload, ensure_ascii=False), text=True,
                           capture_output=True, env=env, timeout=60)
        el = time.monotonic() - t0
    return ("block" if p.returncode == 2 else "allow" if p.returncode == 0 else f"rc{p.returncode}"), el


def matrix():
    for hook, (fp, bad, filler) in CASES.items():
        for tool in ("Write", "Edit"):
            for size in SIZES:
                for where in ("early", "late", "benign"):
                    want = "allow" if where == "benign" else "block"
                    got, el = run(hook, tool, fp, content(bad, filler, size, where))
                    yield hook, tool, size, where, want, got, el


# Over the cap, benign but with work for the guard (psycopg only scans files that call execute).
OVERSIZE_FILLER = {"check_zsh_reserved_vars.sh": "exit_code=1\n",
                   "check_psycopg_placeholders.sh": 'cur.execute("SELECT 1")\n'}


def oversize():
    for hook, (fp, bad, _) in CASES.items():
        text = content(bad, OVERSIZE_FILLER[hook], CAP + 4096, "benign")
        yield hook, "in-scope", "block", *run(hook, "Write", fp, text)
        yield hook, "out-of-scope", "allow", *run(hook, "Write", "/tmp/t661/notes.md", text)


def test_cap_counts_bytes_not_characters():
    # The cap is in bytes: 140k x "é" is 280,000 bytes (over the 262,144 cap) but only
    # 140,000 characters. The payload is sent as raw UTF-8, as the CLIs do.
    hook, (fp, _, _) = "check_zsh_reserved_vars.sh", CASES["check_zsh_reserved_vars.sh"]
    assert run(hook, "Write", fp, "é" * 140_000)[0] == "block"
    # Under the cap in bytes (100k x "é" = 200,000 bytes) the content is checked: benign -> allow.
    assert run(hook, "Write", fp, "é" * 100_000)[0] == "allow"


def test_large_inputs_are_checked():
    misses = [r for r in matrix() if r[5] != r[4]]
    assert not misses, misses


def test_input_over_cap_is_not_allowed_unchecked():
    misses = [r for r in oversize() if r[3] != r[2]]
    assert not misses, misses


def report() -> int:
    ok = n = 0
    print("| hook | tool | bytes | match | expected | got | seconds |")
    print("|---|---|---|---|---|---|---|")
    for hook, tool, size, where, want, got, el in matrix():
        n += 1
        ok += got == want
        print(f"| {hook} | {tool} | {size} | {where} | {want} | {got} | {el:.3f} |")
    for hook, scope, want, got, el in oversize():
        n += 1
        ok += got == want
        print(f"| {hook} | Write | over cap ({CAP + 4096}) | {scope} | {want} | {got} | {el:.3f} |")
    print(f"\nexpected {ok}/{n}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--report"]:
        sys.exit(report())
    test_cap_counts_bytes_not_characters()
    test_large_inputs_are_checked()
    test_input_over_cap_is_not_allowed_unchecked()
    print("ok 3/3")
