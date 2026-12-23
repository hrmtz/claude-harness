"""Antigravity CLI hook fields shared by the Python guards."""
from __future__ import annotations

import json
import os


CHASSIS = ("claude", "codex", "kimi", "grok")  # scripts/lib/chassis_stamp.py


def host(payload: object) -> str:
    """The CLI that runs this hook: claude, codex, kimi, grok or agy (#693).

    An explicit HARNESS_CHASSIS stamp decides first. Then the payload: Kimi's
    client_type, Codex's turn_id (both measured), agy's toolCall or
    hookEventName+conversationId, Grok's camelCase toolName/toolInput without a
    snake_case tool_name, then the snake_case shape that Claude Code and Codex
    share (where the PLUGIN_ROOT that only a plugin host sets means Codex; the
    dispatcher never invents it). ANTIGRAVITY_CONVERSATION_ID and GROK_SESSION_ID /
    GROK_HOOK_EVENT are inherited by every shell those CLIs start, so they count
    only for a payload that matches no CLI at all.
    """
    chassis = os.environ.get("HARNESS_CHASSIS", "")
    if chassis in CHASSIS:
        return chassis
    if isinstance(payload, dict):
        if payload.get("client_type") == "kimi_code_cli":
            return "kimi"
        if "turn_id" in payload:
            return "codex"
        if "toolCall" in payload or ("hookEventName" in payload and "conversationId" in payload):
            return "agy"
        if ("toolName" in payload or "toolInput" in payload) and "tool_name" not in payload:
            return "grok"
        if "hook_event_name" in payload:
            return "codex" if os.environ.get("PLUGIN_ROOT") else "claude"
    if os.environ.get("GROK_SESSION_ID") or os.environ.get("GROK_HOOK_EVENT"):
        return "grok"
    if os.environ.get("ANTIGRAVITY_CONVERSATION_ID"):
        return "agy"
    return "codex" if os.environ.get("PLUGIN_ROOT") else "claude"


def is_agy(payload: object) -> bool:
    return host(payload) == "agy"


def normalize(payload: dict) -> dict:
    if not is_agy(payload) or not isinstance(payload, dict):
        return payload
    result = dict(payload)
    for field, alias in (("hookEventName", "hook_event_name"), ("conversationId", "session_id"),
                         ("transcriptPath", "transcript_path"), ("continuationActive", "stop_hook_active")):
        if field in payload:
            result[alias] = payload[field]
    if payload.get("terminationReason") not in (None, "NO_TOOL_CALL"):
        result["stop_hook_active"] = True  # never resume cancellation, errors or budget stops
    if "toolCall" in payload:
        call = payload["toolCall"]
        if not isinstance(call, dict) or not isinstance(call.get("args"), dict):
            raise ValueError("invalid toolCall")
        name = call.get("name")
        result["tool_use_id"] = call.get("id")
        result["tool_name"] = {"run_command": "Bash", "invoke_subagent": "Agent"}.get(name, name)
        if name == "run_command":
            command = call["args"].get("CommandLine")
            if not isinstance(command, str) or not command.strip():
                raise ValueError("invalid CommandLine")
            for key in ("tool_input", "toolInput"):
                holder = payload.get(key)
                if holder is not None:
                    if not isinstance(holder, dict):
                        raise ValueError("invalid command alias")
                    other = holder.get("command")
                    if other is not None and (not isinstance(other, str) or (other.strip() and other != command)):
                        raise ValueError("conflicting command aliases")
            result["tool_input"] = {"command": command}
    return result


NO_ASK = (" {host} cannot ask for approval, so this call is denied (#693). To proceed, "
          "ask the parent agent or the owner to run it.")
CODEX_ASK = NO_ASK.format(host="Codex")


def is_codex(payload: object) -> bool:
    return host(payload) == "codex"


# In #693, Codex 0.179.0, Kimi 2.10.2 and agy 1.6.2 could run the tool on "ask".
# Claude Code prompts. On "ask", Grok 1.0.116 shows the reason and prompts in the
# TUI, then awaits a choice. Non-interactive Grok cancels the call. Both modes
# block the call on "deny".
ASK_RUNS_TOOL = {"codex": "Codex", "kimi": "Kimi", "agy": "Antigravity"}


def ask_runs_tool(payload: object) -> str | None:
    """The name of the host that runs the tool on "ask" (#693), or None."""
    return ASK_RUNS_TOOL.get(host(payload))


def permission(payload: object, decision: str, reason: str) -> str:
    cli = host(payload)
    if decision == "ask" and cli in ASK_RUNS_TOOL:
        decision, reason = "deny", reason + NO_ASK.format(host=ASK_RUNS_TOOL[cli])
    if cli in ("agy", "grok"):  # both read a top-level decision (lib.sh emit_deny)
        return json.dumps({"decision": decision, "reason": reason}, ensure_ascii=False, separators=(",", ":"))
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": reason,
    }}, ensure_ascii=False)


def stop_decision(payload: dict, reason: str, message: str | None = None) -> dict:
    if is_agy(payload):
        return {"decision": "continue", "reason": reason}
    result = {"systemMessage": message} if message is not None else {}
    return {**result, "decision": "block", "reason": reason}


def agy_last_response(path: str) -> str | None:
    """Read only the current model response, never thinking, tool data or an earlier turn."""
    if not isinstance(path, str) or not os.path.isfile(path):
        return None
    text = None
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row.get("type") == "USER_INPUT":
                text = None
            elif row.get("type") == "PLANNER_RESPONSE" and row.get("source") == "MODEL":
                text = row.get("content") if row.get("status") == "DONE" else None
    return text if isinstance(text, str) else None
