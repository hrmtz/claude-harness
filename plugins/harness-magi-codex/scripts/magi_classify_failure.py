#!/usr/bin/env python3
"""Build bounded Magi failure metadata without retaining provider content."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

import jsonschema

from magi_scrub import scrub_text
from magi_validate_findings import validate

MAX_LOG_BYTES = 65536


def file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def load_scrub_meta(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def schema_error_event(event: dict) -> bool:
    """Recognize Codex error envelopes without inspecting reviewer messages."""
    if event.get("type") not in ("error", "turn.failed"):
        return False
    error = event if event["type"] == "error" else event.get("error")
    if not isinstance(error, dict):
        return False
    if error.get("code") is not None:
        return error["code"] == "invalid_json_schema"
    message = error.get("message")
    if not isinstance(message, str):
        return False
    if re.match(r"(?:invalid_json_schema|Invalid schema for response_format)\b", message):
        return True
    # Codex --json can encode the provider's response body as a JSON string.
    try:
        body = json.loads(message)
    except (ValueError, RecursionError):
        return False
    nested = body.get("error") if isinstance(body, dict) else None
    return isinstance(nested, dict) and nested.get("code") == "invalid_json_schema"


def codex_log_observation(log: Path) -> tuple[bool, bool, bool]:
    """Return (startup signature, turn observed, diagnostic-only schema error)."""
    try:
        with log.open("rb") as stream:
            raw = stream.read(MAX_LOG_BYTES + 1)
    except OSError:
        return False, True, False
    if len(raw) > MAX_LOG_BYTES:
        return False, True, False
    text = raw.decode("utf-8", errors="replace")
    signatures = (
        r"(?m)^(?:error:\s*)?invalid_json_schema:.*"
        r"(?:not permitted|required|additionalProperties)",
        r"(?m)^Error:.*Invalid schema for response_format",
    )
    signature = any(
        re.search(pattern, text, re.IGNORECASE | re.DOTALL) for pattern in signatures
    )
    turn_observed = False
    schema_error = False
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        schema_error = schema_error or schema_error_event(event)
        event_type = str(event.get("type", ""))
        payload = event.get("payload")
        if event_type in {"thread.started", "session.started", "error"}:
            continue
        if (
            event_type == "event_msg"
            and isinstance(payload, dict)
            and payload.get("type") == "user_message"
        ):
            continue
        if (
            event_type == "response_item"
            and isinstance(payload, dict)
            and payload.get("type") == "message"
            and payload.get("role") == "user"
        ):
            continue
        item = event.get("item") if event_type.startswith("item.") else None
        if event_type in {"event_msg", "response_item"}:
            item = payload
        if event_type in {"turn.started", "turn.completed"}:
            turn_observed = True
        elif isinstance(item, dict) and item.get("type") in {
            "agent_message",
            "reasoning",
            "command_execution",
            "mcp_tool_call",
            "web_search",
            "custom_tool_call",
            "function_call",
        }:
            turn_observed = True
        elif (
            event_type == "response_item"
            and isinstance(item, dict)
            and item.get("type") == "message"
            and item.get("role") == "assistant"
        ):
            turn_observed = True
        else:
            # Unknown JSONL is not evidence that the provider stayed pre-turn.
            turn_observed = True
    return signature, turn_observed, schema_error


def classify(
    *,
    output: Path,
    log: Path,
    scrub_meta: Path,
    provider_exit: int,
    scrub_exit: int,
    status_valid: bool,
    schema_path: Path,
    doc: Path,
    reviewer: str,
    round_number: int,
    expected_artifact_id: str,
    expected_artifact_sha: str,
    validator_error: Path | None = None,
) -> dict[str, object]:
    meta = load_scrub_meta(scrub_meta)
    schema_refusal, turn_observed, schema_error = codex_log_observation(log)
    result: dict[str, object] = {
        "reviewer": reviewer,
        "round": round_number,
        "classification": "ok",
        "provider_exit_code": provider_exit,
        "scrubber_exit_code": scrub_exit,
        "output_bytes": file_size(output),
        "log_bytes": file_size(log),
        "input_bytes": meta.get("input_bytes", 0),
        "input_parsed_json": meta.get("parsed_json", False),
        "redactions": meta.get("redactions", 0),
        "turn_observed": turn_observed,
    }
    if not status_valid:
        result["classification"] = "status-missing-or-invalid"
        return result
    if scrub_exit != 0:
        result["classification"] = "scrubber-failure"
        return result
    if provider_exit in {124, 137}:
        result["classification"] = "provider-timeout"
        return result
    if (
        provider_exit != 0
        and result["output_bytes"] == 0
        and result["input_bytes"] == 0
        and meta.get("parsed_json") is False
        and schema_refusal
        and not turn_observed
    ):
        result["classification"] = "provider-schema-startup-rejection"
        return result
    if provider_exit != 0:
        # A JSONL error can follow turn.started. It never authorizes a replacement.
        result["classification"] = (
            "provider-invalid-json-schema" if schema_error else "provider-exit"
        )
        return result
    try:
        current_artifact_sha = hashlib.sha256(doc.read_bytes()).hexdigest()
    except OSError:
        result["classification"] = "live-doc-unavailable"
        return result
    if current_artifact_sha != expected_artifact_sha:
        result["classification"] = "live-doc-drift"
        return result
    if result["output_bytes"] == 0:
        result["classification"] = "empty-output"
        return result
    try:
        payload = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        result["classification"] = (
            "post-scrub-corruption"
            if meta.get("parsed_json") is True
            else "json-parse-rejection"
        )
        return result
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(instance=payload, schema=schema)
    except (OSError, json.JSONDecodeError, jsonschema.ValidationError):
        result["classification"] = "json-schema-rejection"
        return result
    expected_identity = {
        "reviewer": reviewer,
        "round": round_number,
        "artifact_id": expected_artifact_id,
        "artifact_sha": expected_artifact_sha,
    }
    for field, expected in expected_identity.items():
        if payload.get(field) != expected:
            result["classification"] = "artifact-identity-rejection"
            result["identity_field"] = field
            return result
    try:
        validate(payload, schema)
    except ValueError as exc:
        result["classification"] = "convergence-rule-rejection"
        diagnostic = str(exc)
        if validator_error is not None:
            try:
                raw = validator_error.read_bytes()
            except FileNotFoundError:
                result["diagnostic_unavailable"] = "missing"
            except OSError as error:
                result["diagnostic_unavailable"] = f"io-error:{type(error).__name__}"
            else:
                result["diagnostic_truncated"] = len(raw) > 65536
                diagnostic = raw[:65536].decode("utf-8", errors="replace")
        result["diagnostic"] = scrub_text(diagnostic)[:65536]
        return result
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--scrub-meta", required=True)
    parser.add_argument("--provider-exit", type=int, required=True)
    parser.add_argument("--scrub-exit", type=int, required=True)
    parser.add_argument("--status-valid", type=int, choices=(0, 1), required=True)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--doc", required=True)
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--round", type=int, required=True)
    parser.add_argument("--claim-id", required=True)
    parser.add_argument("--artifact-id", required=True)
    parser.add_argument("--artifact-sha", required=True)
    parser.add_argument("--validator-error")
    args = parser.parse_args()

    result = classify(
        output=Path(args.output),
        log=Path(args.log),
        scrub_meta=Path(args.scrub_meta),
        provider_exit=args.provider_exit,
        scrub_exit=args.scrub_exit,
        status_valid=bool(args.status_valid),
        schema_path=Path(args.schema),
        doc=Path(args.doc),
        reviewer=args.reviewer,
        round_number=args.round,
        expected_artifact_id=args.artifact_id,
        expected_artifact_sha=args.artifact_sha,
        validator_error=Path(args.validator_error) if args.validator_error else None,
    )
    result["claim_id"] = args.claim_id
    result["artifact_id"] = args.artifact_id
    result["artifact_sha"] = args.artifact_sha
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
