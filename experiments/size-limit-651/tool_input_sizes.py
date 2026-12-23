#!/usr/bin/env python3
"""Size distribution of real tool inputs, lengths only (#651 step 1).

Reads local Claude Code transcripts (~/.claude/projects/**/*.jsonl) and Codex
session logs (~/.codex/sessions/**/*.jsonl). For every tool call whose
PreToolUse hook input can be rebuilt from the log it reports two UTF-8 byte
lengths:

  guard field  the field the deny-capable guards parse (lib.sh
               parse_tool_command / parse_tool_content): Bash, Monitor and
               PowerShell `command`; Write `content`; Edit `new_string`;
               Codex shell calls `command`; Codex apply_patch `command`.
  whole input  the hook's `tool_input` as compact JSON (what one shared size
               limit in the common hook path would see). Edit includes
               `old_string`; MultiEdit, NotebookEdit and MCP calls have a
               whole input but no guard field.

Calls that cannot be measured that way are only counted, by class:
Codex code-mode `exec` (its inner commands reach the hooks as separate Bash
events, 0..n per outer call, whose sizes are not in the log; the outer input
length is reported apart and is not evidence for the limit), other tools.

Privacy: output is fixed tool classes and numbers. Tool names are printed
only when they are on a fixed list; anything else becomes "mcp" or "other".
No content, path, session id or tool-use id is printed or stored; ids are
hashed in memory to count a repeated call once. A record that cannot be read
or measured is counted, never echoed. Any unexpected failure prints one
fixed line on stderr and exits 4.

Usage:
    tool_input_sizes.py [--claude DIR] [--codex DIR]
    tool_input_sizes.py --schema     # call counts per known tool class only
    tool_input_sizes.py --self-check
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

THRESHOLDS = [32 << 10, 64 << 10, 128 << 10, 256 << 10, 512 << 10, 1 << 20]
QUANTILES = [0.5, 0.9, 0.99, 0.999]
CLAUDE_KNOWN = {
    "Bash", "Monitor", "PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read", "Grep",
    "Glob", "Agent", "Task", "WebFetch", "WebSearch", "Skill", "SendMessage", "TaskStop",
    "TaskCreate", "TaskGet", "TaskList", "TaskUpdate", "ToolSearch", "TodoWrite", "AskUserQuestion",
    "EnterPlanMode", "ExitPlanMode", "ScheduleWakeup", "ListAgents", "Workflow", "BashOutput",
    "KillShell", "CronCreate", "CronDelete", "CronList",
}
CODEX_SHELL = {"shell", "exec_command", "local_shell", "unified_exec", "container.exec"}
CODEX_KNOWN = CODEX_SHELL | {
    "apply_patch", "exec", "write_stdin", "wait", "sleep", "update_plan", "view_image",
    "list_agent_models", "request_user_input_async", "send_message_to_user_async", "web_search",
}


def blen(value) -> int:
    return len(value.encode("utf-8", "surrogatepass")) if isinstance(value, str) else 0


def jlen(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass"))


def claude_class(name) -> str:
    if not isinstance(name, str):
        return "other"
    if name.startswith("mcp__"):
        return "mcp"
    return name if name in CLAUDE_KNOWN else "other"


def codex_class(name) -> str:
    if not isinstance(name, str):
        return "other"
    if name.startswith("mcp__"):
        return "mcp"
    return name if name in CODEX_KNOWN else "other"


def claude_measure(name: str, inp: dict):
    """(group, guard field or None, whole) for a measurable Claude call, else None."""
    if name in ("Bash", "Monitor", "PowerShell"):
        return name, blen(inp.get("command")), jlen(inp)
    if name == "Write":
        return name, blen(inp.get("content")), jlen(inp)
    if name == "Edit":
        return name, blen(inp.get("new_string")), jlen(inp)
    if name in ("MultiEdit", "NotebookEdit"):
        return name, None, jlen(inp)
    if name.startswith("mcp__"):
        return "mcp", None, jlen(inp)
    return None


def codex_measure(cls: str, raw):
    """(group, guard field, whole) in the hook-input shape {"command": ...}, else None.

    Shell calls reach PreToolUse as Bash with tool_input {"command": <string>}; a list
    command is joined with shlex.join (an approximation of Codex's own rendering).
    """
    if cls in CODEX_SHELL:
        args = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(args, dict):
            return None
        cmd = args.get("cmd", args.get("command"))
        if isinstance(cmd, list) and all(isinstance(c, str) for c in cmd):
            cmd = shlex.join(cmd)
        if not isinstance(cmd, str):
            return None
        return "codex:Bash", blen(cmd), jlen({"command": cmd})
    if cls == "apply_patch":
        if not isinstance(raw, str):
            return None
        return "codex:apply_patch", blen(raw), jlen({"command": raw})
    if cls == "mcp" and isinstance(raw, str):
        args = json.loads(raw)
        return "codex:mcp", None, jlen(args)
    return None


class Stats:
    def __init__(self) -> None:
        self.field: dict[str, list[int]] = {}
        self.whole: dict[str, list[int]] = {}
        self.unmeasured: dict[str, int] = {}
        self.exec_outer: list[int] = []
        self.calls = {"claude": 0, "codex": 0}
        self.files = {"claude": 0, "codex": 0}
        self.dupes = 0
        self.bad_records = 0
        self.seen: set[bytes] = set()

    def once(self, source: str, ident) -> bool:
        if not isinstance(ident, str) or not ident:
            return True
        h = hashlib.blake2b(source.encode() + b"\0" + ident.encode("utf-8", "surrogatepass"),
                            digest_size=12).digest()
        if h in self.seen:
            self.dupes += 1
            return False
        self.seen.add(h)
        return True

    def measured(self, group: str, field, whole: int) -> None:
        if field is not None:
            self.field.setdefault(group, []).append(field)
        self.whole.setdefault(group, []).append(whole)

    def skip(self, cls: str) -> None:
        self.unmeasured[cls] = self.unmeasured.get(cls, 0) + 1


def records(path: Path, st: Stats):
    try:
        f = open(path, "rb")
    except OSError:
        st.bad_records += 1
        return
    with f:
        for raw in f:
            try:
                rec = json.loads(raw)
            except Exception:  # JSON, UTF-8, oversized integers: counted, never echoed
                st.bad_records += 1
                continue
            if isinstance(rec, dict):
                yield rec


def claude_record(rec: dict, st: Stats, schema: dict | None) -> None:
    msg = rec.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "tool_use":
            continue
        name = item.get("name")
        cls = claude_class(name)
        if schema is not None:
            schema["claude:" + cls] = schema.get("claude:" + cls, 0) + 1
            continue
        if not st.once("claude", item.get("id")):
            continue
        st.calls["claude"] += 1
        inp = item.get("input")
        got = claude_measure(name, inp) if isinstance(name, str) and isinstance(inp, dict) else None
        if got:
            st.measured(*got)
        else:
            st.skip("claude:" + cls)


def codex_record(rec: dict, st: Stats, schema: dict | None) -> None:
    payload = rec.get("payload")
    if not isinstance(payload, dict):
        return
    ptype = payload.get("type")
    if ptype not in ("function_call", "custom_tool_call", "local_shell_call"):
        return
    name = "local_shell" if ptype == "local_shell_call" else payload.get("name")
    cls = codex_class(name)
    if schema is not None:
        schema["codex:" + cls] = schema.get("codex:" + cls, 0) + 1
        return
    if not st.once("codex", payload.get("call_id")):
        return
    st.calls["codex"] += 1
    if ptype == "local_shell_call":
        action = payload.get("action")
        raw = {"command": action.get("command")} if isinstance(action, dict) else None
    else:
        raw = payload.get("arguments", payload.get("input"))
    if cls == "exec":  # code-mode outer input: proxy only, never limit evidence
        st.exec_outer.append(blen(raw))
        st.skip("codex:exec (outer, inner Bash sizes not logged)")
        return
    try:
        got = codex_measure(cls, raw)
    except Exception:
        got = None
    if got:
        st.measured(*got)
    else:
        st.skip("codex:" + cls)


def scan(kind: str, root: Path, st: Stats, schema: dict | None) -> None:
    handler = claude_record if kind == "claude" else codex_record
    for path in sorted(root.rglob("*.jsonl")):
        st.files[kind] += 1
        for rec in records(path, st):
            try:
                handler(rec, st, schema)
            except Exception:
                st.bad_records += 1


def quantile(sorted_vals: list[int], q: float) -> int:
    if not sorted_vals:
        return 0
    return sorted_vals[max(0, math.ceil(q * len(sorted_vals)) - 1)]  # nearest rank


def summary(vals: list[int]) -> dict:
    v = sorted(vals)
    out = {"count": len(v)}
    for q in QUANTILES:
        out[f"p{q * 100:g}"] = quantile(v, q)
    out["max"] = v[-1] if v else 0
    for t in THRESHOLDS:
        out[f"over_{t >> 10}KiB"] = sum(1 for x in v if x > t)
    return out


def report(st: Stats) -> dict:
    return {
        "files": st.files, "unreadable_records": st.bad_records, "duplicate_calls_skipped": st.dupes,
        "unique_calls": st.calls,
        "measured_calls": {g: len(v) for g, v in sorted(st.whole.items())},
        "unmeasured_calls": dict(sorted(st.unmeasured.items())),
        "guard_field_bytes": {g: summary(v) for g, v in sorted(st.field.items())},
        "whole_input_json_bytes": {g: summary(v) for g, v in sorted(st.whole.items())},
        "proxy_codex_exec_outer_input_bytes (not limit evidence)": summary(st.exec_outer),
    }


def run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    home = Path.home()
    ap.add_argument("--claude", default=str(home / ".claude" / "projects"))
    ap.add_argument("--codex", default=str(home / ".codex" / "sessions"))
    ap.add_argument("--schema", action="store_true")
    ap.add_argument("--max-load", type=float, default=20.0)
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return self_check()
    while os.getloadavg()[0] > a.max_load:
        time.sleep(15)
    try:
        os.nice(10)
    except OSError:
        pass
    st = Stats()
    schema: dict | None = {} if a.schema else None
    for kind, root in (("claude", Path(a.claude)), ("codex", Path(a.codex))):
        if root.is_dir():
            scan(kind, root, st, schema)
    if schema is not None:
        out = {"files": st.files, "unreadable_records": st.bad_records, "tool_calls": dict(sorted(schema.items()))}
    else:
        out = report(st)
    print(json.dumps(out, indent=1))
    return 0


def self_check() -> int:
    n = 0
    assert quantile([1, 2, 3, 4], 0.5) == 2; n += 1
    assert quantile(list(range(1, 1001)), 0.999) == 999; n += 1
    s = summary([32768, 32769, 65537]); assert s["over_32KiB"] == 2 and s["over_64KiB"] == 1; n += 1
    assert claude_measure("Edit", {"old_string": "x" * 40, "new_string": "y" * 5})[1] == 5; n += 1
    assert claude_measure("Edit", {"old_string": "x" * 40, "new_string": "y" * 5})[2] > 45; n += 1
    assert claude_measure("MultiEdit", {"edits": []})[1] is None; n += 1
    assert claude_measure("Read", {"file_path": "x"}) is None; n += 1
    assert codex_measure("exec_command", json.dumps({"cmd": "echo1"})) == ("codex:Bash", 5, 19); n += 1
    assert codex_measure("shell", json.dumps({"command": ["bash", "-lc", "ls"]}))[1] == len("bash -lc ls"); n += 1
    assert codex_measure("local_shell", {"command": ["ls"]})[0] == "codex:Bash"; n += 1
    assert codex_measure("apply_patch", "*** Begin Patch")[1] == 15; n += 1
    assert claude_class("/canary/path") == "other" and codex_class("mcp__x__y") == "mcp"; n += 1
    st = Stats()
    assert st.once("c", "a") and not st.once("c", "a") and st.dupes == 1 and st.once("c", "\ud800"); n += 1
    n += canary_check()
    print(f"self-check ok {n}/{n}")
    return 0


def canary_check() -> int:
    """Synthetic logs carrying a canary in names, ids, paths and content, plus records that
    used to abort the scan; the canary must not reach stdout or stderr in either mode."""
    canary = "CANARY651zq"
    with tempfile.TemporaryDirectory() as tmp:
        cdir = Path(tmp) / "claude" / canary
        xdir = Path(tmp) / "codex" / canary
        cdir.mkdir(parents=True)
        xdir.mkdir(parents=True)
        lines = [
            {"message": {"content": [{"type": "tool_use", "id": canary + "1", "name": "Bash",
                                      "input": {"command": canary}}]}},
            {"message": {"content": [{"type": "tool_use", "id": canary + "2", "name": "/" + canary,
                                      "input": {"x": canary}}]}},
            {"message": {"content": [{"type": "tool_use", "id": canary + "3", "name": "mcp__" + canary + "__t",
                                      "input": {"x": canary}}]}},
        ]
        body = "\n".join(json.dumps(x) for x in lines) + "\n"
        body += '{"message":{"content":[{"type":"tool_use","id":"' + canary + '\\ud800","name":"Bash","input":{"command":"x"}}]}}\n'
        body += '{"big": ' + "9" * 5000 + ', "id": "' + canary + '"}\n'
        body += "{not json " + canary + "\n"
        (cdir / (canary + ".jsonl")).write_text(body)
        xbody = "\n".join(json.dumps(x) for x in [
            {"payload": {"type": "function_call", "name": canary, "call_id": canary, "arguments": canary}},
            {"payload": {"type": "function_call", "name": "exec_command", "call_id": canary + "e",
                         "arguments": json.dumps({"cmd": canary})}},
            {"payload": {"type": "custom_tool_call", "name": "exec", "call_id": canary + "x", "input": canary}},
            {"payload": {"type": "local_shell_call", "call_id": canary + "l", "action": {"command": [canary]}}},
        ]) + "\n"
        (xdir / (canary + ".jsonl")).write_text(xbody)
        rows = 0
        for extra in ([], ["--schema"]):
            p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--claude", str(Path(tmp) / "claude"),
                                "--codex", str(Path(tmp) / "codex"), *extra],
                               capture_output=True, text=True, errors="replace")
            assert p.returncode == 0, ("rc", p.returncode)
            assert canary not in p.stdout and canary not in p.stderr, "canary leaked"
            out = json.loads(p.stdout)
            assert out["unreadable_records"] == 2, out["unreadable_records"]
            rows += 1
        assert out["tool_calls"].get("claude:other") == 1 and out["tool_calls"].get("codex:other") == 1
        rows += 1
    return rows


def main() -> int:
    try:
        return run(sys.argv[1:])
    except (SystemExit, KeyboardInterrupt):
        raise
    except AssertionError:
        print("tool_input_sizes: self-check failed", file=sys.stderr)
        return 4
    except BaseException:
        print("tool_input_sizes: unexpected failure (details suppressed)", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
