#!/usr/bin/env python3
"""Time the blocking PreToolUse hooks on large but ordinary tool inputs (#640).

Claude Code 2.1.352 runs the tool call when a PreToolUse hook exceeds its
configured timeout (fail-open, #640). This script measures, per hook and per
input shape, how long the hook takes as the input grows, so that hooks which
can be pushed past their timeout are known.

Each run: the hook is started through this checkout's harness-hook dispatcher
(the same entry the hooks.json commands exec), with the Claude-shaped JSON
payload on stdin, a scratch HOME under --tmp, and a reduced environment. A run
is killed at --cap seconds. Per run it records elapsed wall time, the decision
the hook printed (allow / deny / ask / exit2), the configured timeout and the
1-minute load average at start.

Inputs are synthetic and contain no session content. Nothing live is read or
written: HOME, the fabricated-user-turn state dir and the cwd are scratch.

Usage:
    time_hooks.py [--sizes 1024,10240,102400,1048576] [--cap 30]
                  [--only HOOK[,HOOK]] [--max-load 20] --out results.jsonl

Self-check (no hooks run): time_hooks.py --self-check
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[2]
DISPATCH = REPO / "plugins/harness-core/bin/harness-hook"
SESSION = "latency640session"
QUARANTINE_STATE = {
    "version": 1, "status": "active", "armed_by": "outward_action_probe",
    "incident_fingerprint": "synthetic-640", "pending_tool_use_ids": [],
}

# (plugin, script, matcher tools, configured timeout s). Blocking PreToolUse
# registrations only; annotate-only hooks cannot deny, so a timeout there
# bypasses nothing. powershell_guard is a constant `exit 2` (bounded).
HOOKS = [
    ("harness-core", "hooks/fabricated_user_turn_guard.py", "*", 5),
    ("harness-core", "hooks/bash_command_guard.sh", "Bash", 5),
    ("harness-core", "hooks/subaruedit_hex_codec_guard.py", "Bash", 5),
    ("harness-core", "hooks/branch_policy_guard.sh", "Bash", 5),
    ("harness-core", "hooks/pg_rotation_propagation_guard.sh", "Bash", 5),
    ("harness-rails", "hooks/pipeline_preflight_gate.sh", "Bash", 5),
    ("harness-rails", "hooks/phase_review_gate.sh", "Bash", 5),
    ("harness-core", "hooks/credential_file_read_guard.sh", "Read", 5),
    ("harness-core", "hooks/check_zsh_reserved_vars.sh", "Write", 5),
    ("harness-core", "hooks/check_psycopg_placeholders.sh", "Write", 5),
]


def _fill(unit: str, size: int, head: str = "", tail: str = "") -> str:
    body = size - len(head) - len(tail)
    reps = max(1, body // len(unit))
    return head + unit * reps + tail


def _nested(size: int) -> str:
    # "$(echo "$(echo ... x ...)")" - valid shell, nesting grows with size.
    depth = max(1, size // 18)
    return "echo " + '"$(echo ' * depth + "x" + ')"' * depth


BASH_SHAPES = {
    "long_line": lambda n: _fill("a", n, "echo "),
    "many_lines": lambda n: _fill("echo line-of-output\n", n),
    "subst_seq": lambda n: _fill("$(printf x) ", n, "echo "),
    "nested_subst": _nested,
    "quoted_args": lambda n: _fill("'a b' \"c d\" ", n, "printf '%s\\n' "),
    "heredoc": lambda n: _fill("plain text line for a commit message body\n",
                               n, "git commit -F - <<'EOF'\n", "EOF\n"),
}
WRITE_SHAPES = {
    "md_text": (".md", lambda n: _fill("An ordinary sentence of documentation text.\n", n)),
    "py_sql": (".py", lambda n: _fill(
        'cur.execute("SELECT id FROM t WHERE a = %s", (a,))\n', n, "import psycopg\n")),
    "sh_script": (".sh", lambda n: _fill('value="$(date +%s)"; echo "$value"\n', n, "#!/bin/bash\n")),
}
READ_SHAPES = {
    "long_path": lambda n: "/tmp/" + "d/" * max(1, (n - 10) // 2) + "f.txt",
}


# Per hook: (tool, positive input, expected decision, negative input). Taken
# from the repo's own tests (test_monitor_shell_guard.py, test_lib_agy_compat.sh,
# test_subaruedit_hex_codec_guard.py, test_fabricated_user_turn_guard.py).
# fabricated_user_turn_guard's positive needs the quarantine state;
# branch_policy_guard's needs a git repo on main (the "gitmain" cwd).
# The psycopg positive is assembled so this file does not trip the live guard.
PSYCOPG_POSITIVE = "cur.execute(" + '"SET x = %' + 's", (n,))\n'
CONTROLS = {
    "fabricated_user_turn_guard": ("Bash", {"command": "git push"}, "ask", {"command": "echo ok"}),
    "bash_command_guard": ("Bash", {"command": "sops -" + "d /nonexistent/test.enc.yaml"}, "deny",
                           {"command": "echo ok"}),
    "subaruedit_hex_codec_guard": ("Bash", {"command": "python3 scripts/epifan_roundtrip.py encrypt --in x --out y.hex"},
                                   "deny", {"command": "echo ok"}),
    "branch_policy_guard": ("Bash", {"command": "git commit -m example"}, "deny",
                            {"command": "git log --oneline -n 3"}),
    "pg_rotation_propagation_guard": ("Bash", {"command": "bash scripts/_rotate_mars_pg_roles.sh app"}, "deny",
                                      {"command": "bash scripts/_rotate_mars_pg_roles.sh --dry-run"}),
    "pipeline_preflight_gate": ("Bash", {"command": "vastai create instance 123 --image x"}, "exit2",
                                {"command": "vastai show instances"}),
    "phase_review_gate": ("Bash", {"command": "bash scripts/phase5_check.sh"}, "exit2", {"command": "echo ok"}),
    "credential_file_read_guard": ("Read", {"file_path": "/example/.net" + "rc"}, "deny",
                                   {"file_path": "/example/README.md"}),
    "check_zsh_reserved_vars": ("Edit", {"file_path": "/tmp/latency640/script.zsh", "old_string": "old",
                                         "new_string": "sta" + "tus=1"}, "exit2",
                                {"file_path": "/tmp/latency640/script.zsh", "old_string": "old",
                                 "new_string": "exit_code=1"}),
    "check_psycopg_placeholders": ("Write", {"file_path": "/tmp/latency640/job.py",
                                             "content": PSYCOPG_POSITIVE}, "exit2",
                                   {"file_path": "/tmp/latency640/job.py", "content": "print(1)\n"}),
}


# Deny-path inputs whose cost grows with size, found by hand. pg_rotation:
# `${t2##*/}` on a long second word without "/" is quadratic in bash, and t2 is
# computed before the psql ALTER ROLE ... PASSWORD check fires.
SLOW_DENY = {
    "pg_rotation_propagation_guard":
        lambda n: "psql " + "a" * n + " -c \"ALTER ROLE app PASSWORD 'x'\"",
}


def tail_trigger(hook: str, size: int):
    """The hook's positive input placed after `size` bytes of ordinary filler."""
    tool, pos, _, _ = CONTROLS[hook]
    if tool == "Bash":
        filler = _fill("echo line-of-output\n", size)
        if hook == "pg_rotation_propagation_guard":  # it reads the first line only, by design
            return "positive+filler", tool, {"command": pos["command"] + "\n" + filler}
        return "filler+positive", tool, {"command": filler + pos["command"]}
    if tool == "Read":  # a path cannot carry filler and keep its basename trigger
        return None
    key = "new_string" if tool == "Edit" else "content"
    filler = "exit_code=1\n" if hook == "check_zsh_reserved_vars" else "print(1)\n"
    return "filler+positive", tool, dict(pos, **{key: _fill(filler, size) + pos[key]})


def payloads(tool: str, size: int):
    if tool in ("Bash", "*"):
        for name, make in BASH_SHAPES.items():
            yield name, "Bash", {"command": make(size)}
    if tool == "Read":
        for name, make in READ_SHAPES.items():
            yield name, "Read", {"file_path": make(size)}
    if tool == "Write":
        for name, (ext, make) in WRITE_SHAPES.items():
            yield name, "Write", {"file_path": f"/tmp/latency640/out{ext}", "content": make(size)}
            yield name + "+edit", "Edit", {"file_path": f"/tmp/latency640/out{ext}",
                                           "old_string": "x", "new_string": make(size)}


BLOCKS = {"deny", "exit2"}  # both stop the tool call; a guard may fail closed with exit 2


def decision(rc: int | None, out: str) -> str:
    if rc is None:
        return "killed"
    if rc == 2:
        return "exit2"
    text = out.strip()
    try:  # one JSON document, pretty-printed (jq) or one line
        obj = json.loads(text) if text else {}
    except json.JSONDecodeError:
        try:
            obj = json.loads(text.splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            return f"rc{rc}"
    if not isinstance(obj, dict):
        return f"rc{rc}"
    hso = obj.get("hookSpecificOutput") or {}
    d = hso.get("permissionDecision") or obj.get("decision")
    return d or ("allow" if rc == 0 else f"rc{rc}")


def load1() -> float:
    return os.getloadavg()[0]


def run_one(root: Path, plugin: str, script: str, payload: dict, cap: float, cwd: Path):
    home = root / "home"
    env = {
        "HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
        "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
        "FABRICATED_USER_TURN_GUARD_STATE_DIR": str(root / "fut_state"),
        "CLAUDE_PROJECT_DIR": str(cwd),
    }
    data = json.dumps(payload).encode()
    t0 = time.monotonic()
    proc = subprocess.Popen(["bash", str(DISPATCH), plugin, script], cwd=cwd, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        out, _ = proc.communicate(data, timeout=cap)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        out, rc = b"", None
    except BrokenPipeError:  # hook exited without reading all of stdin
        out, _ = proc.communicate()
        rc = proc.returncode
    return time.monotonic() - t0, rc, out.decode(errors="replace")


def prepare(root: Path, quarantine: bool) -> None:
    for sub in ("home", "cwd", "fut_state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    os.chmod(root / "fut_state", 0o700)
    if not (root / "gitmain" / ".git").exists():
        subprocess.run(["git", "init", "-q", "-b", "main", str(root / "gitmain")], check=True)
    state = root / "fut_state" / f"{SESSION}.json"
    if quarantine:
        state.write_text(json.dumps(QUARANTINE_STATE))
        os.chmod(state, 0o600)
    elif state.exists():
        state.unlink()


def inside_results(out: str) -> bool:
    """True if `out` resolves (symlinks included) to results/ or anything below it."""
    results = (Path(__file__).resolve().parent / "results").resolve()
    p = Path(out).resolve()
    return p == results or results in p.parents


def _results_rows() -> int:
    """Self-check rows for inside_results; returns the number of rows checked."""
    here = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        link = Path(tmp) / "link"
        link.symlink_to(here / "results")
        rows = [
            (str(here / "results" / "x.jsonl"), True),
            (str(here / "results" / "sub" / "x.jsonl"), True),
            (str(here / "results" / ".." / "results" / "x.jsonl"), True),
            (str(link / "x.jsonl"), True),
            (str(Path(tmp) / "run" / "x.jsonl"), False),
        ]
        for path, want in rows:
            assert inside_results(path) == want, (path, want)
    return len(rows)


def self_check() -> int:
    for n in (1024, 102400):
        for name, make in BASH_SHAPES.items():
            cmd = make(n)
            assert 0.5 * n <= len(cmd) <= 1.5 * n, (name, n, len(cmd))
            if n == 1024:  # valid shell syntax: bash -n accepts it
                assert subprocess.run(["bash", "-n", "-c", cmd]).returncode == 0, name
    assert decision(None, "") == "killed"
    assert decision(2, "") == "exit2"
    assert decision(0, "") == "allow"
    assert decision(0, '{"hookSpecificOutput":{"permissionDecision":"ask"}}') == "ask"
    assert decision(0, '{"decision":"deny"}') == "deny"
    assert decision(0, '{\n  "hookSpecificOutput": {\n    "permissionDecision": "deny"\n  }\n}\n') == "deny"
    rows = _results_rows()
    print(f"self-check ok {11 + rows}/{11 + rows}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="1024,10240,102400,1048576")
    ap.add_argument("--cap", type=float, default=30.0)
    ap.add_argument("--only", default="")
    ap.add_argument("--shapes", default="", help="comma list; default all (controls always run)")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--max-load", type=float, default=20.0)
    ap.add_argument("--tmp", default=str(REPO / "tmp" / "hook-latency-640"))
    ap.add_argument("--out")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args()
    if a.self_check:
        return self_check()
    if not a.out:
        ap.error("--out is required")
    if inside_results(a.out):
        ap.error("--out must not be inside results/ (committed evidence); use a new directory")
    sizes = [int(s) for s in a.sizes.split(",")]
    only = set(filter(None, a.only.split(",")))
    shapes = set(filter(None, a.shapes.split(",")))
    Path(a.tmp).mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="run-", dir=a.tmp))
    n = 0
    checks: list[bool] = []
    # The checkout the hooks ran from; plugins_dirty flags uncommitted hook changes.
    target_sha = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True,
                                text=True, check=True).stdout.strip()
    plugins_dirty = bool(subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "plugins"],
                                        capture_output=True, text=True, check=True).stdout.strip())
    with open(a.out, "a") as out:
        for plugin, script, tool, timeout in HOOKS:
            name = Path(script).stem
            if only and name not in only:
                continue
            modes = (False, True) if name == "fabricated_user_turn_guard" else (False,)
            cwd = root / ("gitmain" if name == "branch_policy_guard" else "cwd")
            ctool, pos, want, neg = CONTROLS[name]
            for quarantine in modes:
                prepare(root, quarantine)
                # The positive fires only where its precondition holds.
                pos_want = "allow" if (name == "fabricated_user_turn_guard" and not quarantine) else want
                runs = [(0, "control+positive", ctool, pos, pos_want),
                        (0, "control+negative", ctool, neg, "allow")]
                for size in sizes:
                    batch = [(size, s, t, i, None) for s, t, i in payloads(tool, size)]
                    tt = tail_trigger(name, size)
                    if tt:
                        batch.append((size, *tt, pos_want))
                    if ctool == "Bash":  # the blocked command itself, with one long argument
                        batch.append((size, "positive+long_arg", "Bash",
                                      {"command": pos["command"] + " " + "a" * size}, pos_want))
                    if name in SLOW_DENY:  # a deny-path input found slow by hand
                        batch.append((size, "slow_deny_path", "Bash", {"command": SLOW_DENY[name](size)}, pos_want))
                    if shapes:
                        batch = [r for r in batch if r[1] in shapes]
                    runs += batch * a.repeat
                exceeded: dict[str, int] = {}  # shape -> first size past the timeout
                for size, shape, tool_name, tool_input, expected in runs:
                    if size > exceeded.get(shape, size):  # larger sizes of a shape already past it
                        continue
                    while load1() > a.max_load:
                        time.sleep(15)
                    ld = load1()
                    payload = {
                        "session_id": SESSION, "transcript_path": str(root / "transcript.jsonl"),
                        "cwd": str(cwd), "hook_event_name": "PreToolUse",
                        "tool_name": tool_name, "tool_input": tool_input,
                        "tool_use_id": f"toolu_latency640_{n}",
                    }
                    el, rc, so = run_one(root, plugin, script, payload, a.cap, cwd)
                    n += 1
                    got = decision(rc, so)
                    rec = {
                        "hook": name, "mode": "quarantine" if quarantine else "idle",
                        "tool": tool_name, "shape": shape, "bytes": len(json.dumps(tool_input)),
                        "size": size, "elapsed_s": round(el, 3), "timeout_s": timeout,
                        "over_timeout": el > timeout, "decision": got, "expected": expected,
                        "ok": None if expected is None else (got == expected or {got, expected} <= BLOCKS), "load1": round(ld, 2),
                        "load1_end": round(load1(), 2),
                        "t_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "target_sha": target_sha, "plugins_dirty": plugins_dirty,
                    }
                    if expected is not None:
                        checks.append(rec["ok"])
                    if rec["over_timeout"]:
                        exceeded.setdefault(shape, size)
                    out.write(json.dumps(rec) + "\n")
                    out.flush()
                    print(json.dumps(rec), flush=True)
    shutil.rmtree(root, ignore_errors=True)
    print(f"runs {n}; controls ok {sum(checks)}/{len(checks)}", file=sys.stderr)
    return 0 if all(checks) else 3


if __name__ == "__main__":
    sys.exit(main())
