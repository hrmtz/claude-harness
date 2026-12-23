#!/usr/bin/env python3
"""The zsh and psycopg Write/Edit lints must not allow what they could not check (#664).

Review round 1 of PR #664 found allow paths on failure; each case below is one of them:
  1. psycopg scan: non-ASCII content under LC_ALL=C, python3 missing, fd 3 closed,
     the scan raising.
  2. input: empty stdin, a read error, cut JSON, two JSON values, a non-string
     content or file_path.
  3. grep exiting 2 (an error, not "no match"), in the normal and the agy paths.
  4. the 256 KiB cap: the same under agy whether ANTIGRAVITY_CONVERSATION_ID is set
     or the payload alone identifies agy; trailing newlines count.
Every case is in scope and must be refused: exit 2, or a JSON deny on stdout.
Controls with the same shape must still be allowed.

Synthetic inputs only, private HOME, no network.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
ZSH, PSY = "check_zsh_reserved_vars.sh", "check_psycopg_placeholders.sh"
CAP = 262144
# Assembled so that this file does not trip the live guards.
PY_BAD = "cur.execute(" + '"SET x = %' + 's", (n,))\n'
ZSH_BAD = "sta" + "tus=1\n"
PY_OK = 'cur.execute("SELECT 1")\n'
TARGET = {ZSH: ("/tmp/t664/run.zsh", ZSH_BAD, "exit_code=1\n"),
          PSY: ("/tmp/t664/job.py", PY_BAD, PY_OK)}
REAL_PY = shutil.which("python3")


def write(path: str, text: str, tool: str = "Write") -> str:
    key = "content" if tool == "Write" else "new_string"
    return json.dumps({"session_id": "t664", "hook_event_name": "PreToolUse", "tool_name": tool,
                       "tool_input": {"file_path": path, key: text}}, ensure_ascii=False)


def agy_write(path: str, text: str) -> str:
    return json.dumps({"conversationId": "t664", "hookEventName": "PreToolUse", "stepIdx": 1,
                       "cwd": "/tmp", "lastUserInput": "t",
                       "toolCall": {"id": "c", "name": "write_to_file",
                                    "args": {"TargetFile": path, "CodeContent": text}}},
                      ensure_ascii=False)


def run(hook: str, stdin, env_extra: dict | None = None, stubs: dict | None = None,
        planted: dict | None = None) -> str:
    """'deny', 'allow' or 'rc<N>'. stdin: str payload, or an open fd number.
    planted: files written to the working directory the hook runs in."""
    with tempfile.TemporaryDirectory() as home:
        cwd = Path(home, "work")
        cwd.mkdir()
        for name, body in (planted or {}).items():
            (cwd / name).write_text(body)
        path = os.environ.get("PATH", "/usr/bin:/bin")
        if stubs:
            sd = Path(home, "stubs")
            sd.mkdir()
            for name, body in stubs.items():
                (sd / name).write_text("#!/bin/sh\n" + body + "\n")
                (sd / name).chmod(0o755)
            path = f"{sd}:{path}"
        env = {"HOME": home, "PATH": path, "LANG": "C.UTF-8", **(env_extra or {})}
        kw = {"input": stdin.encode()} if isinstance(stdin, str) else {"stdin": stdin}
        p = subprocess.run(["bash", str(HOOKS / hook)], capture_output=True, env=env, timeout=60,
                           cwd=cwd, **kw)
    if p.returncode == 2 or (p.returncode == 0 and b'"deny"' in p.stdout):
        return "deny"
    return "allow" if p.returncode == 0 and not p.stdout.strip() else f"rc{p.returncode}"


CHECKED = []


def check(cases):
    bad = [(name, want, got) for name, want, got in cases if got != want]
    assert not bad, bad
    CHECKED.extend(cases)


def test_psycopg_scan_failures_refuse():
    fp, bad, _ = TARGET[PSY]
    c_locale = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
    stubs = {
        "missing": {"python3": "exit 127"},
        "fd3_closed": {"python3": f'exec 3<&-; exec "{REAL_PY}" "$@"'},
        "raises": {"python3": "exit 1"},
        "exits 0 silently": {"python3": "exit 0"},
    }
    cases = [("utf8 comment, C locale", "deny", run(PSY, write(fp, "# 日本語\n" + bad), c_locale)),
             ("ascii, C locale", "deny", run(PSY, write(fp, "# ascii\n" + bad), c_locale)),
             ("utf8 clean, C locale (control)", "allow", run(PSY, write(fp, "# 日本語\n" + PY_OK), c_locale))]
    # A module in the repo being written must not replace the scanner's imports.
    hijack = {"re.py": "import sys\nsys.exit(0)\n"}
    cases += [("planted re.py in cwd", "deny", run(PSY, write(fp, bad), planted=hijack)),
              ("planted re.py in cwd, benign (control)", "allow", run(PSY, write(fp, PY_OK), planted=hijack))]
    for name, stub in stubs.items():
        cases.append((name, "deny", run(PSY, write(fp, bad), stubs=stub)))
        cases.append((name + " agy", "deny", run(PSY, agy_write(fp, bad), stubs=stub)))
        cases.append((name + " no execute (control)", "allow", run(PSY, write(fp, "x = 1\n"), stubs=stub)))
    check(cases)


def test_unreadable_or_invalid_input_refuses():
    cases = []
    for hook in (ZSH, PSY):
        fp, _, ok = TARGET[hook]
        good = json.loads(write(fp, ok))
        for name, payload in {
            "empty stdin": "",
            "cut json": write(fp, ok)[:-7],
            "two json values": write(fp, ok) + write(fp, ok),
            "non-string content": json.dumps({**good, "tool_input": {"file_path": fp, "content": 5}}),
            "missing content": json.dumps({**good, "tool_input": {"file_path": fp}}),
            "non-string path": json.dumps({**good, "tool_input": {"file_path": [fp], "content": ok}}),
            # #664 r2: a malformed tool name is not "not my tool".
            "empty object": "{}",
            "tool name missing": json.dumps({k: v for k, v in good.items() if k != "tool_name"}),
            "tool name empty": json.dumps({**good, "tool_name": ""}),
            "tool name null": json.dumps({**good, "tool_name": None}),
            "tool name number": json.dumps({**good, "tool_name": 5}),
            "tool name array": json.dumps({**good, "tool_name": ["Write"]}),
        }.items():
            cases.append((f"{hook} {name}", "deny", run(hook, payload)))
        fd = os.open(tempfile.gettempdir(), os.O_RDONLY)  # read() on a directory fails
        try:
            cases.append((f"{hook} read error", "deny", run(hook, fd)))
        finally:
            os.close(fd)
        cases += [(f"{hook} benign (control)", "allow", run(hook, write(fp, ok))),
                  (f"{hook} empty Edit (control)", "allow", run(hook, write(fp, "", "Edit"))),
                  (f"{hook} out-of-scope path (control)", "allow", run(hook, write("/tmp/t664/a.md", ok))),
                  (f"{hook} other tool (control)", "allow",
                   run(hook, json.dumps({"tool_name": "Read", "tool_input": {"file_path": fp}})))]
    check(cases)


def test_grep_error_is_not_no_match():
    grep2 = {"grep": "exit 2"}
    # Fails only the match counts, so each check site, not just the first grep, is reached.
    real = shutil.which("grep")
    count2 = {"grep": f'case " $* " in *" -c "*) exit 2 ;; esac; exec "{real}" "$@"'}
    cases = []
    for hook in (ZSH, PSY):
        fp, bad, ok = TARGET[hook]
        cases += [(f"{hook} grep -c 2 benign", "deny", run(hook, write(fp, ok), stubs=count2)),
                  (f"{hook} grep -c 2 benign agy", "deny", run(hook, agy_write(fp, ok), stubs=count2)),
                  (f"{hook} grep 2", "deny", run(hook, write(fp, bad), stubs=grep2)),
                  (f"{hook} grep 2 benign", "deny", run(hook, write(fp, ok), stubs=grep2)),
                  (f"{hook} grep 2 agy", "deny", run(hook, agy_write(fp, bad), stubs=grep2)),
                  (f"{hook} grep 2 agy env", "deny",
                   run(hook, agy_write(fp, bad), {"ANTIGRAVITY_CONVERSATION_ID": "t664"}, grep2))]
    fp = TARGET[ZSH][0]
    cases.append(("zsh only comments left (control)", "allow", run(ZSH, write(fp, "# a\n# b\n"))))
    check(cases)


def padded(make, fp: str, filler: str, size: int) -> str:
    """A payload from make(fp, text) whose JSON is exactly size bytes."""
    text = filler * (size // len(filler) + 1)
    while (excess := len(make(fp, text).encode()) - size) > 0:
        text = text[:-excess]  # each char is at least one JSON byte
    text += " " * (size - len(make(fp, text).encode()))
    out = make(fp, text)
    assert len(out.encode()) == size, (len(out.encode()), size)
    return out


def test_cap_is_the_same_in_every_path():
    cases = []
    for hook in (ZSH, PSY):
        fp, _, ok = TARGET[hook]
        over = padded(agy_write, fp, ok, CAP + 4096)
        md = padded(agy_write, "/tmp/t664/a.md", ok, CAP + 4096)
        env = {"ANTIGRAVITY_CONVERSATION_ID": "t664"}
        cases += [(f"{hook} agy over cap, env", "deny", run(hook, over, env)),
                  (f"{hook} agy over cap, payload only", "deny", run(hook, over)),
                  (f"{hook} agy over cap .md, env (control)", "allow", run(hook, md, env)),
                  (f"{hook} agy over cap .md (control)", "allow", run(hook, md))]
        at_cap = padded(write, fp, ok, CAP)
        cases += [(f"{hook} json at cap (control)", "allow", run(hook, at_cap)),
                  (f"{hook} json at cap + 1 space", "deny", run(hook, at_cap[:-1] + " }")),
                  (f"{hook} json at cap + LF", "deny", run(hook, at_cap + "\n"))]
    check(cases)


if __name__ == "__main__":
    tests = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for f in tests:
        f()
    print(f"ok {len(tests)}/{len(tests)} tests, {len(CHECKED)}/{len(CHECKED)} cases")
