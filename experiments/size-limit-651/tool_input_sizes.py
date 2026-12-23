#!/usr/bin/env python3
"""Size distribution of real tool inputs, lengths only (#651 step 1).

Reads local Claude Code transcripts (~/.claude/projects/**/*.jsonl) and Codex
session logs (~/.codex/sessions/**/*.jsonl) and prints, per tool, the UTF-8
byte length of the field a PreToolUse guard would parse, plus the length of
the whole tool input serialized as JSON (what a shared size limit in front of
the guards would see).

Privacy: the output is tool names and numbers only. No content, file path,
session id or tool-use id is printed, logged or stored; tool-use ids are kept
in memory only (hashed) to count a call once when a transcript repeats it.
MCP tools are reported as one group ("mcp") so server names do not appear.
Unreadable lines are counted, never echoed.

Usage:
    tool_input_sizes.py [--claude DIR] [--codex DIR] [--json]
    tool_input_sizes.py --schema     # record/tool type counts only, to check the parser
    tool_input_sizes.py --self-check
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time

THRESHOLDS = [32 << 10, 64 << 10, 128 << 10, 256 << 10, 512 << 10, 1 << 20]
QUANTILES = [0.5, 0.9, 0.99, 0.999]


def blen(value) -> int:
    if value is None:
        return 0
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    return len(value.encode("utf-8", "surrogatepass"))


def jlen(obj) -> int:
    # Compact JSON, as a hook would receive the tool input inside its payload.
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass"))


def claude_field(name: str, inp: dict) -> tuple[str, int] | None:
    """(group, guard-field length) for a Claude Code tool_use, or None for tools out of scope."""
    if name in ("Bash", "Monitor", "PowerShell"):
        return name, blen(inp.get("command"))
    if name == "Write":
        return name, blen(inp.get("content"))
    if name == "Edit":
        return name, blen(inp.get("old_string")) + blen(inp.get("new_string"))
    if name == "MultiEdit":
        edits = inp.get("edits") if isinstance(inp.get("edits"), list) else []
        return name, sum(blen(e.get("old_string")) + blen(e.get("new_string"))
                         for e in edits if isinstance(e, dict))
    if name == "NotebookEdit":
        return name, blen(inp.get("new_source"))
    if name.startswith("mcp__"):
        return "mcp", jlen(inp)
    return None


def codex_field(name: str, raw) -> tuple[str, int] | None:
    """(group, length) for a Codex function/custom tool call. `raw` is the arguments/input string."""
    if name in ("shell", "exec_command", "local_shell", "unified_exec", "write_stdin"):
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            return "codex:" + name, blen(raw)
        cmd = args.get("cmd", args.get("command")) if isinstance(args, dict) else None
        if isinstance(cmd, list):
            cmd = " ".join(str(c) for c in cmd)
        if name == "write_stdin" and isinstance(args, dict):
            cmd = args.get("chars")
        return "codex:" + name, blen(cmd)
    if name == "apply_patch":
        return "codex:apply_patch", blen(raw)
    if name == "exec":
        # Code-mode: free-form input that calls the inner tools; the guards see the inner
        # commands, which are at most this long. Reported as an upper bound.
        return "codex:exec (code-mode input, upper bound)", blen(raw)
    if name.startswith("mcp__") or "." in name:
        return "codex:mcp", blen(raw)
    return None


class Stats:
    def __init__(self) -> None:
        self.field: dict[str, list[int]] = {}
        self.whole: dict[str, list[int]] = {}
        self.total_calls = {"claude": 0, "codex": 0}
        self.dupes = 0
        self.bad_lines = 0
        self.files = {"claude": 0, "codex": 0}
        self.seen: set[bytes] = set()

    def once(self, source: str, ident) -> bool:
        if not isinstance(ident, str) or not ident:
            return True
        h = hashlib.blake2b(f"{source}\0{ident}".encode(), digest_size=12).digest()
        if h in self.seen:
            self.dupes += 1
            return False
        self.seen.add(h)
        return True

    def add(self, group: str, field: int, whole: int) -> None:
        self.field.setdefault(group, []).append(field)
        self.whole.setdefault(group, []).append(whole)


def iter_lines(path: Path):
    try:
        with open(path, "rb") as f:
            for raw in f:
                yield raw
    except OSError:
        return


def scan_claude(root: Path, st: Stats, schema: dict | None) -> None:
    for path in sorted(root.rglob("*.jsonl")):
        st.files["claude"] += 1
        for raw in iter_lines(path):
            try:
                rec = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                st.bad_lines += 1
                continue
            if not isinstance(rec, dict):
                continue
            msg = rec.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict) or item.get("type") != "tool_use":
                    continue
                name = item.get("name") if isinstance(item.get("name"), str) else "?"
                if schema is not None:
                    key = "claude:" + ("mcp" if name.startswith("mcp__") else name)
                    schema[key] = schema.get(key, 0) + 1
                    continue
                if not st.once("claude", item.get("id")):
                    continue
                st.total_calls["claude"] += 1
                inp = item.get("input") if isinstance(item.get("input"), dict) else {}
                got = claude_field(name, inp)
                if got:
                    st.add(got[0], got[1], jlen(inp))


def scan_codex(root: Path, st: Stats, schema: dict | None) -> None:
    for path in sorted(root.rglob("*.jsonl")):
        st.files["codex"] += 1
        for raw in iter_lines(path):
            try:
                rec = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                st.bad_lines += 1
                continue
            if not isinstance(rec, dict):
                continue
            payload = rec.get("payload")
            if not isinstance(payload, dict):
                continue
            ptype = payload.get("type")
            if ptype not in ("function_call", "custom_tool_call", "local_shell_call"):
                continue
            name = payload.get("name") if isinstance(payload.get("name"), str) else ptype
            if schema is not None:
                key = "codex:" + ("mcp" if (name.startswith("mcp__") or "." in name) else name)
                schema[key] = schema.get(key, 0) + 1
                continue
            if not st.once("codex", payload.get("call_id")):
                continue
            st.total_calls["codex"] += 1
            raw_args = payload.get("arguments", payload.get("input", payload.get("action")))
            got = codex_field(name, raw_args)
            if got:
                st.add(got[0], got[1], blen(raw_args))


def quantile(sorted_vals: list[int], q: float) -> int:
    if not sorted_vals:
        return 0
    k = max(0, math.ceil(q * len(sorted_vals)) - 1)  # nearest-rank
    return sorted_vals[k]


def summary(vals: list[int]) -> dict:
    v = sorted(vals)
    out = {"count": len(v)}
    for q in QUANTILES:
        out[f"p{q * 100:g}"] = quantile(v, q)
    out["max"] = v[-1] if v else 0
    for t in THRESHOLDS:
        out[f"over_{t >> 10}KiB"] = sum(1 for x in v if x > t)
    return out


def self_check() -> int:
    checks = 0
    assert quantile([1, 2, 3, 4], 0.5) == 2; checks += 1
    assert quantile(list(range(1, 1001)), 0.999) == 999; checks += 1
    assert summary([10, 40000, 70000])["over_32KiB"] == 2; checks += 1
    assert claude_field("Edit", {"old_string": "ab", "new_string": "é"}) == ("Edit", 4); checks += 1
    assert claude_field("MultiEdit", {"edits": [{"old_string": "a", "new_string": "bc"}]}) == ("MultiEdit", 3); checks += 1
    assert claude_field("mcp__srv__tool", {"a": 1}) == ("mcp", len('{"a":1}')); checks += 1
    assert claude_field("Read", {"file_path": "x"}) is None; checks += 1
    assert codex_field("exec_command", json.dumps({"cmd": "echo hi"})) == ("codex:exec_command", 7); checks += 1
    assert codex_field("shell", json.dumps({"command": ["bash", "-lc", "ls"]})) == ("codex:shell", 11); checks += 1
    assert codex_field("apply_patch", "*** Begin Patch") == ("codex:apply_patch", 15); checks += 1
    assert codex_field("exec", "x" * 9)[1] == 9; checks += 1
    st = Stats()
    assert st.once("claude", "toolu_1") and not st.once("claude", "toolu_1") and st.dupes == 1; checks += 1
    print(f"self-check ok {checks}/{checks}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    home = Path.home()
    ap.add_argument("--claude", default=str(home / ".claude" / "projects"))
    ap.add_argument("--codex", default=str(home / ".codex" / "sessions"))
    ap.add_argument("--schema", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-load", type=float, default=20.0)
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args()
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
    for scan, root in ((scan_claude, Path(a.claude)), (scan_codex, Path(a.codex))):
        if root.is_dir():
            scan(root, st, schema)
    if schema is not None:
        print(json.dumps({"files": st.files, "bad_lines": st.bad_lines, "tool_calls": dict(sorted(schema.items()))},
                         indent=1))
        return 0
    report = {
        "files": st.files, "bad_lines": st.bad_lines, "duplicate_calls_skipped": st.dupes,
        "tool_calls_total": st.total_calls,
        "guard_field_bytes": {g: summary(v) for g, v in sorted(st.field.items())},
        "whole_input_json_bytes": {g: summary(v) for g, v in sorted(st.whole.items())},
    }
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
