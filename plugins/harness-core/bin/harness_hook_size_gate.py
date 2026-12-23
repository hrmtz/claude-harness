#!/usr/bin/env python3
"""Size limit in front of the deny-capable PreToolUse guards (#651).

The dispatcher (bin/harness-hook) buffers the hook input of every gated guard in
an unlinked temporary file and starts this gate only when the input is over
64 KiB. Over the limit for its tool, a PreToolUse call is decided here, before
any guard parses it: "ask" on hosts that prompt, "deny" on hosts that run the
tool on "ask" (hook_compat.permission, #693). Anything else runs the guard on
the same input, unchanged.

    harness_hook_size_gate.py --run <script> [args...]   stdin: the buffered input
    harness_hook_size_gate.py --list                      the gated guards, from hooks.json

Limits (lead, #651): 64 KiB of compact JSON tool input for command tools and any
other tool, 128 KiB for file-writing tools. Bytes, not characters.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import sys

COMMAND_LIMIT = 64 * 1024
FILE_LIMIT = 128 * 1024
FILE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch"})
# PreToolUse hooks that cannot deny run on any input, as before (allow-list).
EXEMPT = frozenset({
    "harness-core/hooks/sanada_autobackup.sh",  # its backup must not be skipped after approval
    "harness-core/hooks/fat_output_advisor.sh",
    "harness-core/hooks/negative_claim_advisor.sh",
})
PLUGINS = ("harness-core", "harness-formation", "harness-magi-codex", "harness-rails")
BIN = Path(__file__).resolve().parent
LIST = BIN / "harness-hook-gated"


def gated(plugins_root: Path = BIN.parent.parent) -> list[str]:
    """Every dispatcher target registered under PreToolUse, minus EXEMPT."""
    found = set()
    for plugin in PLUGINS:
        manifest = plugins_root / plugin / "hooks" / "hooks.json"
        if not manifest.exists():
            continue
        for block in json.loads(manifest.read_text(encoding="utf-8"))["hooks"].get("PreToolUse", []):
            for hook in block.get("hooks", []):
                tokens = shlex.split(hook["command"].rsplit(";", 1)[-1])
                if "harness-hook" in " ".join(tokens) and len(tokens) >= 3:
                    index = next(i for i, token in enumerate(tokens) if token.endswith("harness-hook"))
                    found.add(f"{tokens[index + 1]}/{tokens[index + 2]}")
    return sorted(found - EXEMPT)


# Events that are positively not a tool permission decision. Any other event,
# including a missing or unknown one, gets the limit.
OTHER_EVENTS = frozenset({"PostToolUse", "PostToolUseFailure", "Stop", "StopFailure", "SubagentStop",
                          "SessionStart", "SessionEnd", "UserPromptSubmit", "PreCompact", "PostCompact",
                          "Notification", "SubagentStart"})


def tool_limit(tool: object) -> int:
    return FILE_LIMIT if tool in FILE_TOOLS else COMMAND_LIMIT


UNREADABLE = "The hook input is over 64 KiB and could not be read, so no guard checked it (#651)."


def decide(raw: bytes) -> str | None:
    """The decision to print for an input over 64 KiB, or None to run the guard.

    Fails closed: any error while reading or measuring the input is decided too."""
    sys.path.insert(0, str(BIN.parent / "hooks"))
    import hook_compat

    payload = {}
    try:
        payload = hook_compat.normalize(json.loads(raw))
        if not isinstance(payload, dict):
            payload = {}
            return hook_compat.permission(payload, "ask", UNREADABLE)
        event = (payload.get("hook_event_name") or payload.get("hookEventName")
                 or os.environ.get("GROK_HOOK_EVENT"))
        if event in OTHER_EVENTS:
            return None
        tool = payload.get("tool_name", payload.get("toolName"))
        tool_input = payload.get("tool_input", payload.get("toolInput"))
        size = len(json.dumps(tool_input, ensure_ascii=False, separators=(",", ":"))
                   .encode("utf-8", "surrogatepass"))
        limit = tool_limit(tool)
        if size <= limit:
            return None
        reason = (f"The {tool if isinstance(tool, str) else 'tool'} input is {size} bytes, over the "
                  f"{limit // 1024} KiB limit, so no guard checked it (#651). Split the command or "
                  "write the content in smaller parts.")
    except Exception:  # noqa: BLE001 - e.g. RecursionError on deep nesting: decide, never skip
        reason = UNREADABLE
        if not isinstance(payload, dict):
            payload = {}
    return hook_compat.permission(payload, "ask", reason)


def run(script: str, args: list[str]) -> None:
    decision = decide(sys.stdin.buffer.read())
    if decision is not None:
        print(decision)
        sys.exit(0)
    os.lseek(0, 0, os.SEEK_SET)  # the guard reads the same input from the start
    if script.endswith(".sh"):
        os.execvp("bash", ["bash", script, *args])
    if script.endswith(".py"):
        os.execvp("python3", ["python3", script, *args])
    os.execv(script, [script, *args])


def main(argv: list[str]) -> None:
    if argv == ["--list"]:
        print("\n".join(gated()))
    elif len(argv) >= 2 and argv[0] == "--run":
        run(argv[1], argv[2:])
    else:
        sys.exit("usage: harness_hook_size_gate.py --run <script> [args...] | --list")


if __name__ == "__main__":
    main(sys.argv[1:])
