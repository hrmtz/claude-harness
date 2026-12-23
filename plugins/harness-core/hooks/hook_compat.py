"""Antigravity CLI hook fields shared by the Python guards."""
from __future__ import annotations

import json
import os


def is_agy(payload: object) -> bool:
    return bool(os.environ.get("ANTIGRAVITY_CONVERSATION_ID")) or (
        isinstance(payload, dict)
        and ("toolCall" in payload or ("hookEventName" in payload and "conversationId" in payload))
    )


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
    """An explicit chassis, else the PLUGIN_ROOT that only the Codex plugin host sets
    (the dispatcher passes it through and never invents it). agy sets PLUGIN_ROOT too.
    ANTIGRAVITY_CONVERSATION_ID can be inherited by a Codex session started from an
    agy shell, so with it set only a Codex-shaped payload (turn_id, measured on
    0.179.0) counts as Codex; any other payload keeps agy's output form."""
    chassis = os.environ.get("HARNESS_CHASSIS", "")
    if chassis:
        return chassis == "codex"
    if not os.environ.get("PLUGIN_ROOT"):
        return False
    if isinstance(payload, dict) and (
            "toolCall" in payload or ("hookEventName" in payload and "conversationId" in payload)):
        return False  # agy's payload
    if os.environ.get("ANTIGRAVITY_CONVERSATION_ID"):
        return isinstance(payload, dict) and "turn_id" in payload
    return True


def ask_runs_tool(payload: object) -> str | None:
    """The host that runs the tool on "ask" (#693), or None where "ask" prompts.

    Measured: Codex 0.179.0 (exec and TUI), Kimi 2.10.2 and agy 1.6.2. Claude Code
    prompts; Grok refuses the call. Kimi is known by its stamped chassis, else by the
    client_type its PreToolUse payload carries (Kimi 2.10.2)."""
    if is_codex(payload):
        return "Codex"
    if is_agy(payload):
        return "Antigravity"
    chassis = os.environ.get("HARNESS_CHASSIS", "")
    if chassis == "kimi" or (not chassis and isinstance(payload, dict)
                             and payload.get("client_type") == "kimi_code_cli"):
        return "Kimi"
    return None


def permission(payload: object, decision: str, reason: str) -> str:
    codex = is_codex(payload)
    host = ask_runs_tool(payload) if decision == "ask" else None
    if host:
        decision, reason = "deny", reason + NO_ASK.format(host=host)
    if is_agy(payload) and not codex:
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
