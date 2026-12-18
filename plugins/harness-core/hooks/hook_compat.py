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


def permission(payload: object, decision: str, reason: str) -> str:
    if is_agy(payload):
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
